"""Persist one room policy, invitation set and device registry per profile."""

import json
import sqlite3
from dataclasses import astuple, fields

from solin.core.hosted_meeting.links import LinkMode, LinksState
from solin.core.hosted_meeting.settings import HostedMeetingSettingsStore, MeetingQuality, RoomSettings

LEGACY_FIELDS = (
    "provider",
    "panel_docked",
    "hall_name",
    "quality",
    "link_mode",
    "link",
    "devices",
    "hall_feed",
    "hall_feed_delay_ms",
    "hall_level",
    "echo_cancellation",
    "remote_audio_device",
    "web_port",
)

_DEFAULTS = RoomSettings()
_FIELDS = tuple(field.name for field in fields(RoomSettings))
_COLUMNS = ", ".join(_FIELDS)
_UPSERT = (
    f"INSERT INTO room_preferences(profile_id, {_COLUMNS}) VALUES (?, {', '.join('?' for _ in _FIELDS)}) "
    "ON CONFLICT(profile_id) DO UPDATE SET " + ", ".join(f"{name} = excluded.{name}" for name in _FIELDS)
)


def upgrade(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS room_preferences (
            profile_id TEXT PRIMARY KEY REFERENCES profiles(id) ON DELETE CASCADE,
            enabled INTEGER NOT NULL CHECK(enabled IN (0, 1)),
            pinned INTEGER NOT NULL CHECK(pinned IN (0, 1)),
            hall_name TEXT NOT NULL CHECK(length(hall_name) <= 80),
            quality TEXT NOT NULL CHECK(quality IN ('audio', '360p', '720p')),
            link_mode TEXT NOT NULL CHECK(link_mode IN ('same', 'per_meeting')),
            links_json TEXT NOT NULL CHECK(json_valid(links_json) AND json_type(links_json) = 'object'),
            devices_json TEXT NOT NULL CHECK(json_valid(devices_json) AND json_type(devices_json) = 'array'),
            hall_feed_mode TEXT NOT NULL CHECK(hall_feed_mode IN ('system_default', 'device', 'none')),
            hall_feed_id TEXT NOT NULL,
            hall_feed_name TEXT NOT NULL,
            hall_feed_delay_ms INTEGER NOT NULL CHECK(hall_feed_delay_ms BETWEEN 0 AND 5000),
            hall_level TEXT NOT NULL CHECK(hall_level IN ('auto', 'off', '6', '12', '18', '24')),
            echo_cancellation INTEGER NOT NULL CHECK(echo_cancellation IN (0, 1)),
            remote_audio_id TEXT NOT NULL,
            remote_audio_name TEXT NOT NULL,
            web_port INTEGER NOT NULL CHECK(web_port BETWEEN 1024 AND 65535)
        ) STRICT
    """)


def validate(db: sqlite3.Connection) -> None:
    db.execute(f"SELECT {_COLUMNS} FROM room_preferences LIMIT 0")


def load(db: sqlite3.Connection, key: str) -> RoomSettings:
    row = db.execute(f"SELECT {_COLUMNS} FROM room_preferences WHERE profile_id = ?", (key,)).fetchone()
    if row is None:
        return _DEFAULTS
    values = dict(zip(_FIELDS, row, strict=True))
    for flag in ("enabled", "pinned", "echo_cancellation"):
        if values[flag] not in (0, 1):
            raise ValueError("Invalid stored room flag")
        values[flag] = bool(values[flag])
    values["quality"] = MeetingQuality(values["quality"])
    values["link_mode"] = LinkMode(values["link_mode"])
    settings = RoomSettings(**values)
    _validate_records(settings)
    return settings


def _validate_records(settings: RoomSettings) -> None:
    links = json.loads(settings.links_json)
    if (
        not isinstance(links, dict)
        or not isinstance(links.get("meetings"), list)
        or LinksState.from_json(links).to_json() != links
    ):
        raise ValueError("Invalid stored room links")
    devices = json.loads(settings.devices_json)
    if not isinstance(devices, list) or not all(isinstance(item, dict) for item in devices):
        raise ValueError("Invalid stored room devices")


def update(db: sqlite3.Connection, key: str, before: RoomSettings, after: RoomSettings) -> None:
    if before == after:
        return
    # A stale edit must never restore revoked devices or credentials.
    if load(db, key) != before:
        raise ValueError("Room settings changed in another session")
    _validate_records(after)
    db.execute(_UPSERT, (key, *astuple(after)))


def import_settings(db: sqlite3.Connection, key: str, values: dict[str, object]) -> None:
    # Even a reset to defaults is an explicit local choice. Do not merge access records.
    if not values or db.execute("SELECT 1 FROM room_preferences WHERE profile_id = ?", (key,)).fetchone():
        return

    def text(name: str) -> str:
        raw = values.get(name)
        return raw if isinstance(raw, str) else ""

    def number(name: str, fallback: int) -> int:
        raw = values.get(name)
        if isinstance(raw, bool) or not isinstance(raw, (str, int)):
            return fallback
        try:
            return int(raw)
        except ValueError:
            return fallback

    def flag(name: str, default: bool = False) -> bool:
        return str(values.get(name, default)).strip().lower() in {"1", "true", "yes"}

    def audio(name: str) -> dict[str, str]:
        value = json.loads(text(name) or "{}")
        if not isinstance(value, dict) or not all(isinstance(item, str) for item in value.values()):
            raise ValueError("Invalid legacy room audio device")
        return value

    for name in ("link", "devices", "hall_feed", "remote_audio_device"):
        if name in values and not isinstance(values[name], str):
            raise ValueError("Invalid legacy room record")
    store = HostedMeetingSettingsStore()
    store.set_enabled(text("provider") == "solin")
    store.set_pinned(flag("panel_docked"))
    store.set_hall_name(text("hall_name"))
    quality = text("quality")
    mode = text("link_mode")
    store.set_quality(MeetingQuality(quality) if quality in MeetingQuality else _DEFAULTS.quality)
    store.set_link_mode(LinkMode(mode) if mode in LinkMode else _DEFAULTS.link_mode)
    store.set_hall_level(text("hall_level"))
    store.set_hall_feed_delay_ms(number("hall_feed_delay_ms", 0))
    store.set_web_port(number("web_port", _DEFAULTS.web_port))
    store.set_echo_cancellation(flag("echo_cancellation", default=True))
    feed = audio("hall_feed")
    store.set_hall_feed(
        feed.get("mode", _DEFAULTS.hall_feed_mode), feed.get("device_id", ""), feed.get("display_name", "")
    )
    output = audio("remote_audio_device")
    store.set_remote_audio_device(output.get("id", ""), output.get("name", ""))
    if text("link"):
        links = json.loads(text("link"))
        if not isinstance(links, dict) or not isinstance(links.get("meetings", []), list):
            raise ValueError("Invalid legacy room links")
        state = LinksState.from_json(links)
        canonical = state.to_json()
        if links.get("version") != canonical["version"] or any(
            name not in canonical or canonical[name] != value for name, value in links.items()
        ):
            raise ValueError("Unsupported legacy room links")
        store.set_links(state)
    if text("devices"):
        from solin.core.hosted_meeting.devices import DeviceRegistry

        devices = json.loads(text("devices"))
        if not isinstance(devices, list) or not all(isinstance(item, dict) for item in devices):
            raise ValueError("Invalid legacy room devices")
        # Older registries also held remote-control grants. They confer no room role
        # and cannot authenticate a device to the independent remote-control service.
        room_devices = [item for item in devices if item.get("role") != "remote"]
        records = DeviceRegistry.from_json(room_devices).to_json()
        if len(records) != len(room_devices):
            raise ValueError("Invalid legacy room approval")
        store.set_devices(records)
    if store.snapshot != _DEFAULTS:
        db.execute(_UPSERT, (key, *astuple(store.snapshot)))
