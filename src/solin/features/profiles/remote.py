"""Remote address reservations and atomic access settings for the profile repository."""

import secrets
import sqlite3

from solin.core.remote_control.security import CredentialRecord
from solin.core.remote_control.settings import (
    REMOTE_PROFILE_CODE_ALPHABET,
    REMOTE_PROFILE_CODE_LENGTH,
    NetworkInterfaceSelection,
    RemoteControlSettingsSnapshot,
    validate_remote_profile_code,
)

_DEFAULTS = RemoteControlSettingsSnapshot()
_FIELDS = (
    "enabled",
    "media_enabled",
    "timer_enabled",
    "onboarding_seen",
    "location_name",
    "network_selection",
    "media_credentials",
    "timer_credentials",
    "internet",
)
_COLUMNS = ", ".join(_FIELDS)
_UPSERT = (
    f"INSERT INTO remote_preferences(profile_id, {_COLUMNS}) VALUES (?, {', '.join('?' for _ in _FIELDS)}) "
    "ON CONFLICT(profile_id) DO UPDATE SET " + ", ".join(f"{name} = excluded.{name}" for name in _FIELDS)
)


def upgrade(db: sqlite3.Connection) -> None:
    # A deleted address stays reserved without retaining any profile data.
    db.execute(f"""
        CREATE TABLE IF NOT EXISTS remote_codes (
            code TEXT PRIMARY KEY CHECK (length(code) = {REMOTE_PROFILE_CODE_LENGTH}
                AND code NOT GLOB '*[^{REMOTE_PROFILE_CODE_ALPHABET}]*'),
            profile_id TEXT UNIQUE REFERENCES profiles(id) ON DELETE SET NULL
        ) STRICT
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS remote_preferences (
            profile_id TEXT PRIMARY KEY REFERENCES profiles(id) ON DELETE CASCADE,
            enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
            media_enabled INTEGER NOT NULL CHECK (media_enabled IN (0, 1)),
            timer_enabled INTEGER NOT NULL CHECK (timer_enabled IN (0, 1)),
            onboarding_seen INTEGER NOT NULL CHECK (onboarding_seen IN (0, 1)),
            location_name TEXT NOT NULL,
            network_selection TEXT,
            media_credentials TEXT,
            timer_credentials TEXT
        ) STRICT
    """)
    allocate_missing(db)


def allocate_missing(db: sqlite3.Connection) -> None:
    missing = db.execute(
        "SELECT id FROM profiles WHERE NOT EXISTS (SELECT 1 FROM remote_codes WHERE profile_id = profiles.id)"
    ).fetchall()
    for (key,) in missing:
        allocate(db, key)


def upgrade_to_v44(db: sqlite3.Connection) -> None:
    if "internet" not in {row[1] for row in db.execute("PRAGMA table_info(remote_preferences)")}:
        db.execute(
            "ALTER TABLE remote_preferences ADD COLUMN internet INTEGER NOT NULL DEFAULT 0 CHECK(internet IN (0,1))"
        )
    db.execute("""
        CREATE TABLE IF NOT EXISTS remote_links (
            profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
            hub TEXT NOT NULL,
            code TEXT NOT NULL CHECK (length(code)=32 AND code NOT GLOB '*[^a-f0-9]*'),
            secret TEXT NOT NULL CHECK (length(secret)=64 AND secret NOT GLOB '*[^a-f0-9]*'),
            retiring INTEGER NOT NULL DEFAULT 0 CHECK (retiring IN (0,1)),
            PRIMARY KEY(profile_id, hub), UNIQUE(hub, code)
        ) STRICT
    """)


def validate(db: sqlite3.Connection) -> None:
    db.execute("SELECT profile_id, hub, code, secret, retiring FROM remote_links LIMIT 0")
    db.execute(f"SELECT {_COLUMNS} FROM remote_preferences LIMIT 0")


def allocate(db: sqlite3.Connection, key: str) -> None:
    alphabet = REMOTE_PROFILE_CODE_ALPHABET
    capacity = len(alphabet) ** REMOTE_PROFILE_CODE_LENGTH
    # A random starting point with a bounded probe also handles a full namespace.
    start = secrets.randbelow(capacity)
    for offset in range(capacity):
        value = (start + offset) % capacity
        code = ""
        for _ in range(REMOTE_PROFILE_CODE_LENGTH):
            value, digit = divmod(value, len(alphabet))
            code += alphabet[digit]
        if db.execute(
            "INSERT INTO remote_codes(code, profile_id) VALUES (?, ?) ON CONFLICT(code) DO NOTHING",
            (code, key),
        ).rowcount:
            return
    raise ValueError("No remote profile codes are available")


def reserve(db: sqlite3.Connection, codes: set[str] | frozenset[str]) -> None:
    db.executemany(
        "INSERT INTO remote_codes(code) VALUES (?) ON CONFLICT(code) DO NOTHING",
        ((code,) for code in codes),
    )


def import_settings(
    db: sqlite3.Connection, key: str, code: str | None, settings: RemoteControlSettingsSnapshot
) -> None:
    # A local configuration, even one reset to defaults, wins as a unit. Never combine
    # imported credentials with an independently selected local interface or access policy.
    if db.execute("SELECT 1 FROM remote_preferences WHERE profile_id = ?", (key,)).fetchone():
        return
    if code is not None:
        validate_remote_profile_code(code)
        if not db.execute("SELECT 1 FROM remote_codes WHERE code = ?", (code,)).fetchone():
            db.execute("UPDATE remote_codes SET profile_id = NULL WHERE profile_id = ?", (key,))
            db.execute("INSERT INTO remote_codes(code, profile_id) VALUES (?, ?)", (code, key))
    if settings != _DEFAULTS:
        _store(db, key, settings)


def load(db: sqlite3.Connection, key: str) -> tuple[str, RemoteControlSettingsSnapshot]:
    row = db.execute(
        f"SELECT code, {_COLUMNS} FROM remote_codes LEFT JOIN remote_preferences USING(profile_id) "
        "WHERE profile_id = ?",
        (key,),
    ).fetchone()
    if row is None:
        raise ValueError("Missing remote profile code")
    code, enabled, media, timer, seen, location, network, media_record, timer_record, internet = row
    if enabled is None:
        return code, _DEFAULTS
    return code, RemoteControlSettingsSnapshot(
        enabled=enabled == 1,
        internet=internet == 1,
        media_enabled=media == 1,
        timer_enabled=timer == 1,
        onboarding_seen=seen == 1,
        location_name=location,
        network_selection=NetworkInterfaceSelection.deserialize(network) if network else None,
        media_credentials=CredentialRecord.deserialize(media_record) if media_record else None,
        timer_credentials=CredentialRecord.deserialize(timer_record) if timer_record else None,
    )


def update(
    db: sqlite3.Connection,
    key: str,
    before: RemoteControlSettingsSnapshot,
    after: RemoteControlSettingsSnapshot,
) -> None:
    if before == after:
        return
    if load(db, key)[1] != before:
        raise ValueError("Remote access changed in another session")
    _store(db, key, after)


def _store(db: sqlite3.Connection, key: str, settings: RemoteControlSettingsSnapshot) -> None:
    db.execute(
        _UPSERT,
        (
            key,
            settings.enabled,
            settings.media_enabled,
            settings.timer_enabled,
            settings.onboarding_seen,
            settings.location_name,
            settings.network_selection.serialize() if settings.network_selection else None,
            settings.media_credentials.serialize() if settings.media_credentials else None,
            settings.timer_credentials.serialize() if settings.timer_credentials else None,
            settings.internet,
        ),
    )
