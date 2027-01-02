"""Map portable preferences to validated session values without installation identities."""

from collections.abc import Callable
from dataclasses import asdict, fields, replace
from typing import Any

from solin.core.hosted_meeting.settings import LinkMode, MeetingQuality, RoomSettings
from solin.core.remote_control.settings import NetworkInterfaceSelection, RemoteControlSettingsSnapshot

from ..automations.model import Automation, Binding, Rule
from ..meetings.model import Schedule
from ..obs.model import ObsSettings
from .model import BackgroundSongOptions, BibleFont, Options, ProfileData, WindowPlacement, ZoomOptions

# Only these fields can cross either boundary in settings that also hold access records.
_ROOM = (
    "enabled",
    "pinned",
    "hall_name",
    "quality",
    "link_mode",
    "hall_feed_mode",
    "hall_feed_id",
    "hall_feed_name",
    "hall_feed_delay_ms",
    "hall_level",
    "echo_cancellation",
    "remote_audio_id",
    "remote_audio_name",
    "web_port",
)
_REMOTE = ("enabled", "internet", "media_enabled", "timer_enabled", "onboarding_seen", "location_name")
_OBS = ("enabled", "port", "default_scene", "media_scene", "dock", "thumbnails")


def _pick(source: object, names: tuple[str, ...]) -> dict:
    return {name: getattr(source, name) for name in names}


def encode(data: ProfileData) -> dict:
    remote = _pick(data.remote, _REMOTE)
    if network := data.remote.network_selection:
        remote["network_selection"] = network.serialize()
    settings = {
        "options": asdict(data.options),
        "automation": asdict(data.automation),
        "monitor_allocations": data.monitor_allocations,
        "zoom": asdict(data.zoom),
        "background_song": asdict(data.background_song),
        "remote": remote,
        "room": _pick(data.room, _ROOM),
        "obs": _pick(data.obs, _OBS),
        "bible_fonts": [asdict(font) for font in data.bible_fonts],
    }
    if data.schedule:
        settings["schedule"] = data.schedule.as_map()
    if data.window:
        settings["window"] = asdict(data.window)
    return settings


def _array(value: object) -> list:
    if not isinstance(value, list):
        raise ValueError("Expected an array")
    return value


def _automation(raw: dict) -> Automation:
    values = raw.copy()
    values["bindings"] = tuple(Binding(**item) for item in _array(raw.get("bindings", [])))
    values["rules"] = tuple(Rule(**item) for item in _array(raw.get("rules", [])))
    return Automation(**values)


def _room(raw: dict) -> RoomSettings:
    values = raw.copy()
    if "quality" in values:
        values["quality"] = MeetingQuality(values["quality"])
    if "link_mode" in values:
        values["link_mode"] = LinkMode(values["link_mode"])
    return RoomSettings(**values)


def _remote(raw: dict) -> RemoteControlSettingsSnapshot:
    values = raw.copy()
    if "network_selection" in values:
        network = NetworkInterfaceSelection.deserialize(values["network_selection"])
        if network is None:
            raise ValueError("Invalid network selection")
        values["network_selection"] = network
    return RemoteControlSettingsSnapshot(**values)


def _monitors(raw: object) -> tuple:
    return tuple(tuple(_array(pair)) for pair in _array(raw))


def _fonts(raw: object) -> tuple[BibleFont, ...]:
    return tuple(BibleFont(**font) for font in _array(raw))


# Keep interdependent records together. Scalar fields can fall back independently.
_SCALARS: dict[str, tuple[Callable[[dict], Any], tuple[str, ...]]] = {
    "options": (lambda raw: Options(**raw), tuple(f.name for f in fields(Options))),
    "zoom": (lambda raw: ZoomOptions(**raw), tuple(f.name for f in fields(ZoomOptions))),
    "background_song": (
        lambda raw: BackgroundSongOptions(**raw),
        tuple(f.name for f in fields(BackgroundSongOptions)),
    ),
    "obs": (lambda raw: ObsSettings(**raw), _OBS),
    "remote": (_remote, (*_REMOTE, "network_selection")),
    "room": (_room, _ROOM),
}
_RECORDS: dict[str, Callable[[Any], Any]] = {
    "schedule": Schedule.from_map,
    "window": lambda raw: WindowPlacement(**raw),
    "automation": _automation,
    "monitor_allocations": _monitors,
    "bible_fonts": _fonts,
}
INVALID = (ValueError, TypeError, KeyError, AttributeError, OverflowError, IndexError)
_PAIRS = (("share_x", "share_y"), ("hall_feed_mode", "hall_feed_id"))


def _scalars(group: str, raw: object, skipped: list[str]) -> object:
    if not isinstance(raw, dict):
        raise ValueError("Expected a settings object")
    build, names = _SCALARS[group]
    values = {name: value for name, value in raw.items() if name in names}
    skipped.extend(f"{group}.{name}" for name in raw if name not in names)
    try:
        return build(values)
    except INVALID:
        # Validate a selection and its target together when isolating incompatible fields.
        for name in tuple(values):
            if name not in values:
                continue
            keys = next((pair for pair in _PAIRS if name in pair), (name,))
            try:
                build({key: values[key] for key in keys if key in values})
            except INVALID:
                for key in keys:
                    if key in values:
                        skipped.append(f"{group}.{key}")
                        del values[key]
        return build(values)


def decode(settings: dict, skipped: list[str]) -> ProfileData:
    data = ProfileData()
    for name, raw in settings.items():
        try:
            if name in _SCALARS:
                value = _scalars(name, raw, skipped)
            elif name in _RECORDS:
                value = _RECORDS[name](raw)
            else:
                skipped.append(name)
                continue
            data = replace(data, **{name: value})
        except INVALID:
            skipped.append(name)
    return data
