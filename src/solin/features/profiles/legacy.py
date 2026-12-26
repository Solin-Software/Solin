"""Read file-based profiles and native preferences without modifying the source."""

import json
import math
import re
import struct
import sys
from collections.abc import Callable, Iterator, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date, timedelta
from functools import partial
from hashlib import sha256
from pathlib import Path
from typing import Self
from uuid import uuid4

from PySide6.QtCore import (
    QByteArray,
    QFileInfo,
    QPoint,
    QRect,
    QSettings,
    QStandardPaths,
    Qt,
)

from solin.core.languages import supported_locale
from solin.core.remote_control.security import CredentialRecord
from solin.core.remote_control.settings import (
    NetworkInterfaceSelection,
    RemoteControlSettingsSnapshot,
    validate_location_name,
    validate_remote_profile_code,
)

from ..automations.model import Automation, Binding, Rule
from ..automations.shortcuts import canonical_control_trigger, canonical_keyboard_shortcut
from ..compositions.legacy import palette
from ..meetings.model import Meeting, Schedule
from ..meetings.records import MeetingKey
from ..monitors.displays import DisplayArea, display_areas
from ..obs.model import ObsSettings
from ..playback.queue import Order
from ..timer.legacy import COUNTDOWN_FIELDS, TIMER_FIELDS
from .model import (
    BROWSER_ZOOM_DEFAULT,
    MEDIA_LANGUAGE,
    MONITOR_OVERRIDES,
    RATES,
    BackgroundSongOptions,
    MonitorAllocations,
    WindowPlacement,
    ZoomOptions,
    normalize_browser_zoom,
    valid_linked_folder,
    valid_screen_key,
    valid_share_coordinate,
)
from .room import LEGACY_FIELDS as ROOM_FIELDS

_INTEGRATIONS = {
    "control_keys": ("shortcuts", "background"),
    "auto_keys": ("actions", "enabled"),
    "obs": ("enabled", "port", "password", "default_scene", "media_window_scene"),
}
_PROJECTION_GROUPS = {
    **_INTEGRATIONS,
    "talk_theme": ("custom_colors", "custom_text_colors"),
    "watched_folder": ("path",),
    "share": ("enabled", "hotkey", "start_hotkey", "stop_hotkey", "click_x", "click_y"),
    "meeting_schedule": ("midweek_day", "midweek_time", "weekend_day", "weekend_time"),
    "browser": ("zoom_factor",),
    "hosted_meeting": ROOM_FIELDS,
    "zoom": ("enabled", "mute_during_playback", "background_song_link"),
    "zoom/raised_hands": ("monitoring", "timer_integration"),
    "background_song": ("enabled", "volume", "fade_seconds", "stop_before_seconds"),
    "image_projection": ("match_projection_aspect", "constrain_to_frame"),
    "media_countdown": COUNTDOWN_FIELDS,
}
_PREFERENCES = (
    "meetings_auto_download",
    "jw_language",
    "playback_protection_enabled",
    "sjjm_announce_mode",
    "start_videos_paused",
    "volume",
    "speed",
    "playback_order",
    "loop",
)
_MONITORS = ("allocation",)
_REMOTE = (
    "enabled",
    "media_enabled",
    "timer_enabled",
    "onboarding_seen",
    "location_name",
    "network_selection",
    "media_credentials",
    "timer_credentials",
)
_APP = ("media_language_code", "public_talk/source_path", "language", "theme")
_TOOLBAR = ("scenes_panel_docked",)
_WINDOW = ("geometry",)
_UPDATES = ("channel",)
_THEMES = {"light": Qt.ColorScheme.Light.value, "dark": Qt.ColorScheme.Dark.value}
_ORDERS = {"off": Order.OFF.value, "next": Order.NEXT.value, "random": Order.RANDOM.value}
# QWidget.saveGeometry(): magic, version, frame and normal client edges, screen, maximized, fullscreen.
_GEOMETRY = struct.Struct(">IHH8iiBB")
_GEOMETRY_MAGIC = 0x1D9D0CB
_RESERVED = re.compile(r"CON|PRN|AUX|NUL|(?:COM|LPT)[1-9]")

type Choices = dict[str, str | int | float | bool]


@dataclass(frozen=True, slots=True)
class LegacyMeeting:
    key: MeetingKey
    issue: str
    record: dict


@dataclass(frozen=True, slots=True)
class LegacyProfile:
    key: str
    name: str
    schedule: Schedule | None
    created_at: float = 0.0
    meetings_auto_download: bool = False
    media_language: str = ""
    meetings: tuple[LegacyMeeting, ...] = ()
    browser_zoom: float = BROWSER_ZOOM_DEFAULT
    match_projection_aspect: bool = False
    constrain_to_frame: bool = False
    monitor_allocations: MonitorAllocations = ()
    zoom: ZoomOptions = ZoomOptions()
    background_song: BackgroundSongOptions = BackgroundSongOptions()
    playback_protection: bool = True
    public_talk_path: str = ""
    linked_folder_path: str = ""
    auto_share: bool = False
    share_hotkey: str = ""
    share_x: int = -1
    share_y: int = -1
    announce_songs: bool = False
    start_videos_paused: bool = False
    remote: RemoteControlSettingsSnapshot = RemoteControlSettingsSnapshot()
    remote_code: str | None = None
    composition_palette: tuple[str, ...] = ()
    composition_automatic: bool = True
    # Only explicitly saved options. An absent key leaves the destination's default in place.
    choices: Choices = field(default_factory=dict, hash=False)
    window: WindowPlacement | None = None
    scenes_docked: bool = False
    # Defer document and vault reads until the repository has checked the destination.
    integration_values: dict[str, object] = field(default_factory=dict, repr=False, compare=False)
    room_values: dict[str, object] = field(default_factory=dict, repr=False, compare=False)
    timer_values: dict[str, object] = field(default_factory=dict, repr=False, compare=False)
    profile_root: Path | None = field(default=None, repr=False, compare=False)

    @property
    def source_id(self) -> str:
        # Slugs can be reused after deletion. Avoid retaining their display text in tombstones.
        return sha256(f"{self.key}:{float(self.created_at).hex()}".encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class LegacyRegistry:
    profiles: tuple[LegacyProfile, ...] = ()
    retired_remote_codes: frozenset[str] = frozenset()
    # The source saves the stable channel by itself, so only beta is known to be a choice.
    receive_beta: bool = False

    def __iter__(self) -> Iterator[LegacyProfile]:
        return iter(self.profiles)

    def __getitem__(self, index: int) -> LegacyProfile:
        return self.profiles[index]

    def __len__(self) -> int:
        return len(self.profiles)


@dataclass(frozen=True, slots=True)
class LegacySource:
    registry: Callable[[], Path]
    preferences: Callable[[str, str], dict[str, object]]
    today: Callable[[], date] = date.today
    displays: tuple[DisplayArea, ...] = ()
    namespace: str = "Solin"
    force: bool = False

    @classmethod
    def installed(cls, namespace: str = "Solin", *, force: bool = False) -> Self:
        """Copy the displays on the GUI thread. Defer paths and all storage access to the worker."""
        return cls(
            _installed_registry,
            partial(_windows_preferences, namespace=namespace)
            if sys.platform == "win32"
            else _QtPreferences(namespace),
            namespace=namespace,
            force=force,
            displays=display_areas(),
        )

    def read(self) -> LegacyRegistry:
        path = self.registry()
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return LegacyRegistry()

        data = json.loads(raw)
        if not isinstance(data, dict) or not isinstance(entries := data.get("profiles", []), list):
            raise ValueError("Invalid legacy profile registry")

        retired = data.get("retired_remote_codes", [])
        if not isinstance(retired, list):
            raise ValueError("Invalid retired remote codes")
        for code in retired:
            validate_remote_profile_code(code)
        unavailable = set(retired)

        today = self.today()
        monday = today - timedelta(days=today.weekday())
        profiles: dict[str, LegacyProfile] = {}
        beta = False
        for entry in entries:
            key, name, created_at = _identity(entry)
            code = entry.get("remote_code")
            if code is not None:
                validate_remote_profile_code(code)
                if code in unavailable:
                    raise ValueError("Duplicate or retired remote profile code")
                unavailable.add(code)
            if key in profiles:
                raise ValueError("Duplicate legacy profile ID")
            values = self.preferences(f"{self.namespace}_{key}", "ProjectionPrefs")
            beta = beta or values.get("updates/channel") == "beta"
            midweek = _meeting(
                values.get("meeting_schedule/midweek_day"), values.get("meeting_schedule/midweek_time")
            )
            weekend = _meeting(
                values.get("meeting_schedule/weekend_day"), values.get("meeting_schedule/weekend_time")
            )
            schedule = Schedule(midweek, weekend) if midweek or weekend else None
            download = _enabled(values.get("meetings_auto_download"))
            folder = values.get("watched_folder/path")
            trees = path.parent / "profiles" / key / "meeting_trees.json"
            profiles[key] = LegacyProfile(
                key,
                name,
                schedule,
                created_at,
                remote_code=code,
                composition_palette=palette(values),
                composition_automatic=_enabled(values.get("talk_theme/follow_output_aspect"), default=True),
                choices=_choices(values),
                window=_window(values.get("geometry"), self.displays),
                scenes_docked=_enabled(values.get("toolbar/scenes_panel_docked")),
                remote=_remote_settings(values),
                meetings_auto_download=download,
                playback_protection=_enabled(values.get("playback_protection_enabled"), default=True),
                public_talk_path=str(values.get("public_talk/source_path") or ""),
                linked_folder_path=folder if valid_linked_folder(folder) else "",
                auto_share=_enabled(values.get("share/enabled")),
                share_hotkey=_share_hotkey(values),
                share_x=_share_coordinate(values.get("share/click_x")),
                share_y=_share_coordinate(values.get("share/click_y")),
                announce_songs=_enabled(values.get("sjjm_announce_mode")),
                start_videos_paused=_enabled(values.get("start_videos_paused")),
                media_language=_language(values),
                meetings=_meetings(trees, monday),
                browser_zoom=normalize_browser_zoom(values.get("browser/zoom_factor")),
                match_projection_aspect=_enabled(values.get("image_projection/match_projection_aspect")),
                constrain_to_frame=_enabled(values.get("image_projection/constrain_to_frame")),
                monitor_allocations=_monitor_allocations(values.get("allocation")),
                background_song=_background_song(values),
                zoom=ZoomOptions(
                    background_song_link=_enabled(values.get("zoom/background_song_link")),
                    enabled=_enabled(values.get("zoom/enabled"), default=True),
                    mute_during_playback=_enabled(values.get("zoom/mute_during_playback")),
                    monitoring=_enabled(values.get("zoom/raised_hands/monitoring")),
                    timer_integration=_enabled(values.get("zoom/raised_hands/timer_integration")),
                ),
                integration_values={
                    name: value
                    for name, value in values.items()
                    if value is not None and name.partition("/")[0] in _INTEGRATIONS
                },
                room_values={
                    name: value
                    for name in ROOM_FIELDS
                    if (value := values.get(f"hosted_meeting/{name}")) is not None
                },
                timer_values={
                    name: value
                    for name, value in values.items()
                    if name in TIMER_FIELDS or name.startswith("schedule/")
                }
                | {
                    name: values[f"media_countdown/{name}"]
                    for name in COUNTDOWN_FIELDS
                    if f"media_countdown/{name}" in values
                },
                profile_root=trees.parent,
            )
        return LegacyRegistry(tuple(profiles.values()), frozenset(retired), beta)


def _choices(values: Mapping[str, object]) -> Choices:
    choices: Choices = {}
    if language := supported_locale(_text(values.get("language"))):
        choices["language"] = language
    if (theme := _THEMES.get(_text(values.get("theme")))) is not None:
        choices["theme"] = theme
    if (volume := _number(values.get("volume"))) is not None:
        choices["volume"] = max(0.0, min(1.0, volume))
    if (speed := _number(values.get("speed"))) is not None:
        choices["rate"] = min(RATES, key=lambda rate: abs(rate - speed))
    if (order := _ORDERS.get(_text(values.get("playback_order")))) is not None:
        choices["play_order"] = order
    loop = values.get("loop")
    # Both fallbacks agree only when the profile saved a readable flag.
    if _enabled(loop) == _enabled(loop, default=True):
        choices["loop"] = _enabled(loop)
    return choices


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _window(raw: object, displays: tuple[DisplayArea, ...]) -> WindowPlacement | None:
    """Convert saved widget geometry to client bounds on the display that showed the window."""
    data = raw.data() if isinstance(raw, QByteArray) else raw
    if not isinstance(data, bytes) or len(data) < _GEOMETRY.size:
        return None
    magic, _, _, *edges, _, maximized, fullscreen = _GEOMETRY.unpack_from(data)
    left, top, right, bottom = edges[4:]
    if magic != _GEOMETRY_MAGIC or right < left or bottom < top:
        return None
    frame = QRect(QPoint(*edges[:2]), QPoint(*edges[2:4]))

    def visible(display: DisplayArea) -> int:
        shown = display.bounds.intersected(frame)
        return shown.width() * shown.height()

    display = max(displays, key=visible, default=None)
    key, x, y = "", 0, 0
    if display is not None and visible(display):
        origin = display.work_area.topLeft()
        key, x, y = display.key, left - origin.x(), top - origin.y()
    # Without a known display, the window opens centered on the primary one.
    state = "fullscreen" if fullscreen else "maximized" if maximized else "normal"
    try:
        return WindowPlacement(key, x, y, right - left + 1, bottom - top + 1, state)
    except ValueError:
        return None


def _remote_settings(values: dict[str, object]) -> RemoteControlSettingsSnapshot:
    def value(name: str) -> object:
        return values.get(f"remote_control/{name}")

    def credentials(name: str) -> CredentialRecord | None:
        raw = value(name)
        return CredentialRecord.deserialize(raw) if isinstance(raw, str) else None

    network = value("network_selection")
    location = value("location_name")
    try:
        name = validate_location_name(location) if isinstance(location, str) else ""
    except ValueError:
        name = ""
    return RemoteControlSettingsSnapshot(
        enabled=_enabled(value("enabled")),
        media_enabled=_enabled(value("media_enabled")),
        timer_enabled=_enabled(value("timer_enabled")),
        onboarding_seen=_enabled(value("onboarding_seen")),
        location_name=name,
        network_selection=NetworkInterfaceSelection.deserialize(network)
        if isinstance(network, str)
        else None,
        media_credentials=credentials("media_credentials"),
        timer_credentials=credentials("timer_credentials"),
    )


def _monitor_allocations(raw: object) -> MonitorAllocations:
    if raw is None or raw == "":
        return ()
    if not isinstance(raw, str) or not isinstance(mapping := json.loads(raw), dict):
        raise ValueError("Invalid legacy monitor allocation map")
    return tuple(
        sorted(
            (key, owner)
            for key, owner in mapping.items()
            if valid_screen_key(key) and owner in MONITOR_OVERRIDES
        )
    )


def _enabled(value: object, *, default: bool = False) -> bool:
    normalized = str(value).strip().casefold()
    if normalized in ("true", "1"):
        return True
    if normalized in ("false", "0"):
        return False
    return default


def _rows(raw: object) -> Iterator[dict]:
    if raw is None or raw == "":
        return
    if not isinstance(raw, str) or not isinstance(rows := json.loads(raw), list):
        raise ValueError("Invalid automation document")
    for row in rows:
        if isinstance(row, dict):
            yield row


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _bindings(raw: object) -> Iterator[Binding]:
    for row in _rows(raw):
        sequence = canonical_control_trigger(_text(row.get("sequence")).strip())
        try:
            yield Binding(
                _text(row.get("id")) or uuid4().hex,
                _text(row.get("action")),
                sequence,
                _enabled(row.get("enabled", True)),
            )
        except ValueError:
            # Unsupported rows are inert in the installed controller.
            continue


def _rules(raw: object) -> Iterator[Rule]:
    for row in _rows(raw):
        kind = row.get("kind") or "shortcut"
        port = ""
        state = False
        sequence = ""
        if kind == "usb_relay":
            # Never interpret a damaged port as permission to select a device automatically.
            port = row.get("relay_port", "")
            state = row.get("relay_on", False)
            if not isinstance(port, str) or type(state) is not bool:
                raise ValueError("Invalid legacy relay settings")
            port = port.strip()
        elif kind == "shortcut":
            # Legacy actions execute only the first chord. A comma can itself be the key.
            chord = _text(row.get("sequence")).strip()
            prefix, separator, _ = chord.partition(",")
            sequence = canonical_keyboard_shortcut(
                prefix + separator if not prefix or prefix.rstrip().endswith("+") else prefix
            )
        else:
            continue
        try:
            yield Rule(
                _text(row.get("id")) or uuid4().hex,
                _text(row.get("event")),
                sequence,
                _enabled(row.get("enabled", True)),
                kind,
                state,
                port,
            )
        except ValueError:
            continue


def read_automation(values: Mapping[str, object], local: Mapping[str, bool]) -> Automation:
    incoming = "background" not in local
    outgoing = "enabled" not in local
    return Automation(
        bindings=tuple(_bindings(values.get("control_keys/shortcuts"))) if incoming else (),
        rules=tuple(_rules(values.get("auto_keys/actions"))) if outgoing else (),
        background=not incoming or _enabled(values.get("control_keys/background", True)),
        enabled=outgoing and _enabled(values.get("auto_keys/enabled")),
    )


def read_obs(values: Mapping[str, object]) -> ObsSettings:
    raw = values.get("obs/port")
    port = 0
    if isinstance(raw, (str, int)) and not isinstance(raw, bool):
        with suppress(ValueError):
            port = int(raw)
    configured = 1 <= port <= 65535
    return ObsSettings(
        enabled=configured and _enabled(values.get("obs/enabled")),
        port=port if configured else ObsSettings().port,
        password=_text(values.get("obs/password")),
        default_scene=_text(values.get("obs/default_scene")),
        media_scene=_text(values.get("obs/media_window_scene")),
    )


def _share_hotkey(values: dict[str, object]) -> str:
    for key in ("share/hotkey", "share/start_hotkey", "share/stop_hotkey"):
        value = values.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _share_coordinate(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return -1
    try:
        axis = int(value)
    except ValueError:
        return -1
    return axis if valid_share_coordinate(axis) else -1


def _background_song(values: dict[str, object]) -> BackgroundSongOptions:
    defaults = BackgroundSongOptions()

    def number(key: str, maximum: int, fallback: int) -> int:
        raw = values.get(f"background_song/{key}")
        if isinstance(raw, bool) or not isinstance(raw, (str, int, float)):
            return fallback
        try:
            return max(0, min(maximum, int(raw)))
        except (ValueError, OverflowError):
            return fallback

    return BackgroundSongOptions(
        enabled=_enabled(values.get("background_song/enabled")),
        volume=number("volume", 100, defaults.volume),
        fade_seconds=number("fade_seconds", 30, defaults.fade_seconds),
        stop_before_seconds=number("stop_before_seconds", 300, defaults.stop_before_seconds),
    )


def _language(values: dict[str, object]) -> str:
    for key in ("media_language_code", "jw_language"):
        value = values.get(key)
        if isinstance(value, str) and MEDIA_LANGUAGE.fullmatch(value.strip()):
            return value.strip()
    return ""


def _issue_order(issue: str) -> tuple[int, int | str, str]:
    # Publication numbers sort numerically and take precedence over nonnumeric editions.
    if issue.isdecimal():
        return 1, int(issue), issue
    return 0, issue, issue


def _meetings(path: Path, monday: date) -> tuple[LegacyMeeting, ...]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ()
    if not isinstance(data, dict) or not isinstance(trees := data.get("trees"), dict):
        raise ValueError("Invalid legacy meeting tree store")
    version = data.get("version", 0)
    if type(version) is not int or not 0 <= version <= 6:
        raise ValueError("Unsupported legacy meeting tree version")

    first = monday - timedelta(weeks=2)
    end = monday + timedelta(weeks=6)
    selected: dict[MeetingKey, LegacyMeeting] = {}
    for key, record in trees.items():
        parts = key.split(":", 3)
        if len(parts) != 4:
            continue
        kind, day_text, language, issue = parts
        if kind not in ("mwb", "wt", "memorial") or not MEDIA_LANGUAGE.fullmatch(language):
            continue
        try:
            day = date.fromisoformat(day_text)
        except ValueError:
            continue
        # Memorial keys carry the event date, weekly publications the Monday.
        if not first <= day < end or (kind != "memorial" and day.weekday() != 0):
            continue
        if not isinstance(record, dict) or not isinstance(record.get("nodes"), list):
            continue
        sign = issue.startswith("sign:")
        issue = issue.removeprefix("sign:")
        destination = MeetingKey(kind, day, language, sign)
        previous = selected.get(destination)
        if previous is None or _issue_order(issue) > _issue_order(previous.issue):
            selected[destination] = LegacyMeeting(destination, issue, record)
    return tuple(selected.values())


def _identity(entry: object) -> tuple[str, str, float]:
    if not isinstance(entry, dict):
        raise ValueError("Invalid legacy profile")
    key, name = entry.get("id"), entry.get("name")
    if not isinstance(key, str) or not isinstance(name, str):
        raise ValueError("Missing legacy profile identity")
    key, name = key.strip(), name.strip()
    if not re.fullmatch(r"[\w-]+", key) or _RESERVED.fullmatch(key.upper()):
        raise ValueError("Invalid legacy profile ID")
    if not name or any(ord(c) < 32 for c in name):
        raise ValueError("Invalid legacy profile name")
    name.encode("utf-8")
    created = entry.get("created_at", 0)
    if not isinstance(created, (int, str, float)) or isinstance(created, bool):
        raise ValueError("Invalid legacy timestamp")
    timestamp = float(created)
    if not math.isfinite(timestamp):
        raise ValueError("Invalid legacy timestamp")
    return key, name, timestamp


def _meeting(day: object, time: object) -> Meeting | None:
    """Match legacy slot parsing, then convert Monday-based weekdays and normalize the clock."""
    if not isinstance(day, (str, int)) or isinstance(day, bool) or not isinstance(time, str):
        return None
    try:
        weekday = int(day)
        hour, minute = map(int, time.split(":", 1))
    except ValueError:
        return None
    if not (0 <= weekday <= 6 and 0 <= hour < 24 and 0 <= minute < 60):
        return None
    return Meeting((weekday + 1) % 7, f"{hour:02}:{minute:02}")


def _installed_registry() -> Path:
    # The JSON registry uses roaming data on Windows and the same Qt identity as the desktop.
    location = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
    root = Path(location)
    if not root.is_absolute():
        raise OSError("No application data location available")
    return root / "profiles.json"


class _QtPreferences:
    def __init__(self, namespace: str = "Solin") -> None:
        self._namespace = namespace
        self._invalid: dict[str, tuple[int, int]] = {}

    def __call__(self, organization: str, application: str) -> dict[str, object]:
        fields = (
            *_PREFERENCES,
            *(f"{group}/{field}" for group, keys in _PROJECTION_GROUPS.items() for field in keys),
        )
        return (
            self._read(organization, application, fields)
            | self._read(
                organization,
                "App",
                (
                    *_APP,
                    *(f"toolbar/{name}" for name in _TOOLBAR),
                    *(f"remote_control/{name}" for name in _REMOTE),
                ),
            )
            | self._read(organization, "MainWindowGeometry", _WINDOW)
            | self._read(self._namespace, "GlobalApp", ("talk_theme/follow_output_aspect",))
            | self._read(self._namespace, "App", tuple(f"updates/{name}" for name in _UPDATES))
            | self._read(organization, "Monitors", _MONITORS)
            | self._read(organization, "Timer", TIMER_FIELDS)
        )

    def _read(self, organization: str, application: str, fields: tuple[str, ...]) -> dict[str, object]:
        settings = QSettings(organization, application)
        settings.setFallbacksEnabled(False)
        values = {field: settings.value(field) for field in fields}
        if application == "Timer":
            values.update(
                (key, settings.value(key)) for key in settings.allKeys() if key.startswith("schedule/")
            )
        status = settings.status()
        # Qt caches parsed INI data by size and modification time, but not its format error.
        path = settings.fileName()
        if status == settings.Status.FormatError or path in self._invalid:
            info = QFileInfo(path)
            revision = (info.size(), info.lastModified().toMSecsSinceEpoch())
            if status == settings.Status.FormatError:
                self._invalid[path] = revision
            if self._invalid[path] == revision:
                raise OSError("Malformed legacy profile settings")
            del self._invalid[path]
        if status != settings.Status.NoError:
            raise OSError("Could not read legacy profile settings")
        return values


if sys.platform == "win32":
    import winreg

    def _windows_preferences(
        organization: str, application: str, *, namespace: str = "Solin"
    ) -> dict[str, object]:
        # Native QSettings can create the application's registry key even on a lookup.
        prefs = rf"Software\{organization}\{application}"
        projection = _registry_values(prefs, _PREFERENCES)
        for group, keys in _PROJECTION_GROUPS.items():
            path = prefs + "\\" + group.replace("/", "\\")
            for name, value in _registry_values(path, keys).items():
                projection[f"{group}/{name}"] = value
        output = _registry_values(rf"Software\{namespace}\GlobalApp\talk_theme", ("follow_output_aspect",))
        updates = _registry_values(rf"Software\{namespace}\App\updates", _UPDATES)
        remote = _registry_values(rf"Software\{organization}\App\remote_control", _REMOTE)
        toolbar = _registry_values(rf"Software\{organization}\App\toolbar", _TOOLBAR)
        window = _registry_values(rf"Software\{organization}\MainWindowGeometry", _WINDOW)
        return {
            **{name: _byte_array(value) for name, value in window.items()},
            **{f"toolbar/{name}": value for name, value in toolbar.items()},
            **{f"updates/{name}": value for name, value in updates.items()},
            **{f"remote_control/{name}": value for name, value in remote.items()},
            **projection,
            **{f"talk_theme/{name}": value for name, value in output.items()},
            **_registry_values(rf"Software\{organization}\Timer", TIMER_FIELDS),
            **_timer_schedules(rf"Software\{organization}\Timer\schedule"),
            **_registry_values(rf"Software\{organization}\Monitors", _MONITORS),
            **_registry_values(rf"Software\{organization}\App", _APP),
        }

    def _byte_array(value: object) -> bytes | None:
        """Decode QSettings text. Qt stores strings containing null characters as binary UTF-16."""
        with suppress(UnicodeError):
            text = value.decode("utf-16-le") if isinstance(value, bytes) else _text(value)
            if text.startswith("@ByteArray(") and text.endswith(")"):
                return text[len("@ByteArray(") : -1].encode("latin-1")
        return None

    def _timer_schedules(path: str) -> dict[str, object]:
        try:
            parent = winreg.OpenKey(winreg.HKEY_CURRENT_USER, path)
        except FileNotFoundError:
            return {}
        schedules = {}
        with parent:
            count, _, _ = winreg.QueryInfoKey(parent)
            for index in range(count):
                week = winreg.EnumKey(parent, index)
                with winreg.OpenKey(parent, week) as key:
                    _, size, _ = winreg.QueryInfoKey(key)
                    for position in range(size):
                        kind, value, _ = winreg.EnumValue(key, position)
                        schedules[f"schedule/{week}/{kind}"] = value
        return schedules

    def _registry_values(path: str, fields: tuple[str, ...]) -> dict[str, object]:
        try:
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, path)
        except FileNotFoundError:
            return {}
        values: dict[str, object] = {}
        with key as handle:
            for name in fields:
                with suppress(FileNotFoundError):
                    values[name] = winreg.QueryValueEx(handle, name)[0]
        return values
