"""OBS profile storage. Resolve secrets on the storage worker outside SQLite transactions."""

import sqlite3
from contextlib import ExitStack
from typing import NamedTuple
from uuid import uuid4

from solin.core.cameras import vault

from ..obs.model import ObsSettings

_COLUMNS = "enabled,port,credential_ref,default_scene,media_scene,dock,thumbnails"


def upgrade(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS obs_preferences (
            profile_id TEXT PRIMARY KEY REFERENCES profiles(id) ON DELETE CASCADE,
            enabled INTEGER NOT NULL CHECK(enabled IN (0, 1)),
            port INTEGER NOT NULL CHECK(port BETWEEN 1 AND 65535),
            credential_ref TEXT NOT NULL CHECK(credential_ref='' OR
                (length(credential_ref)=32 AND credential_ref NOT GLOB '*[^0-9a-f]*')),
            default_scene TEXT NOT NULL,
            media_scene TEXT NOT NULL
        ) STRICT
    """)


def upgrade_to_v34(db: sqlite3.Connection) -> None:
    if "dock" not in {row[1] for row in db.execute("PRAGMA table_info(obs_preferences)")}:
        db.execute(
            "ALTER TABLE obs_preferences ADD COLUMN dock INTEGER NOT NULL DEFAULT 0 CHECK(dock IN (0,1,2))"
        )


def upgrade_to_v43(db: sqlite3.Connection) -> None:
    if "thumbnails" not in {row[1] for row in db.execute("PRAGMA table_info(obs_preferences)")}:
        db.execute(
            "ALTER TABLE obs_preferences ADD COLUMN thumbnails INTEGER NOT NULL DEFAULT 1 CHECK(thumbnails IN (0,1))"
        )


def validate(db: sqlite3.Connection) -> None:
    db.execute(f"SELECT {_COLUMNS} FROM obs_preferences LIMIT 0")


class Record(NamedTuple):
    enabled: int
    port: int
    reference: str
    default_scene: str
    media_scene: str
    dock: int
    thumbnails: int


def read(db: sqlite3.Connection, key: str) -> Record | None:
    row = db.execute(f"SELECT {_COLUMNS} FROM obs_preferences WHERE profile_id=?", (key,)).fetchone()
    return Record(*row) if row else None


def resolve(key: str, row: Record | None) -> ObsSettings:
    if row is None:
        return ObsSettings()
    if row.enabled not in (0, 1) or row.thumbnails not in (0, 1):
        raise ValueError("Invalid OBS flag")
    enabled = bool(row.enabled)
    password = ""
    if row.reference:
        pair = vault.resolve("obs:" + key, row.reference)
        if not pair or pair[0] != "obs":
            # A locked keyring must not prevent opening the rest of the profile.
            enabled = False
        else:
            password = pair[1]
    return ObsSettings(
        enabled, row.port, password, row.default_scene, row.media_scene, row.dock, bool(row.thumbnails)
    )


def discard(key: str, row: Record | None) -> None:
    if row and row.reference:
        vault.discard("obs:" + key, row.reference)


class Pending(NamedTuple):
    previous: Record | None
    current: Record

    def apply(self, db: sqlite3.Connection, key: str) -> None:
        if read(db, key) != self.previous:
            raise ValueError("OBS settings changed during save")
        db.execute(
            f"INSERT INTO obs_preferences(profile_id,{_COLUMNS}) VALUES(?,?,?,?,?,?,?,?) "
            "ON CONFLICT(profile_id) DO UPDATE SET enabled=excluded.enabled, port=excluded.port, "
            "credential_ref=excluded.credential_ref, default_scene=excluded.default_scene, "
            "media_scene=excluded.media_scene, dock=excluded.dock, thumbnails=excluded.thumbnails",
            (key, *self.current),
        )

    def committed(self, key: str) -> None:
        if self.previous and self.previous.reference != self.current.reference:
            discard(key, self.previous)


def stage(
    key: str, previous: Record | None, before: ObsSettings, after: ObsSettings, rollback: ExitStack
) -> Pending:
    if resolve(key, previous) != before:
        raise ValueError("OBS settings changed in another session")
    reference = previous.reference if previous else ""
    if reference and not before.password and not after.password:
        raise ValueError("OBS credential unavailable")
    if before.password != after.password:
        reference = uuid4().hex if after.password else ""
        if reference:
            # Separate the profile namespace from capture and camera credentials.
            rollback.callback(vault.discard, "obs:" + key, reference)
            if not vault.store("obs:" + key, reference, "obs", after.password):
                raise ValueError("Could not store OBS credential")
    return Pending(
        previous,
        Record(
            after.enabled,
            after.port,
            reference,
            after.default_scene,
            after.media_scene,
            after.dock,
            after.thumbnails,
        ),
    )
