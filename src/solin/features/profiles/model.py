"""Immutable profile values shared by a session and its storage worker."""

import math
import os
import re
from dataclasses import dataclass, field
from typing import TypeGuard

from solin.core.hosted_meeting.settings import RoomSettings
from solin.core.jw.quality import DEFAULT_HEIGHT, HEIGHTS
from solin.core.languages import LANGUAGES
from solin.core.remote_control.settings import RemoteControlSettingsSnapshot, validate_remote_profile_code

from ..automations.model import Automation
from ..meetings.model import Schedule
from ..obs.model import ObsSettings
from ..playback.queue import Order

RATES = (0.5, 0.75, 1.0, 1.25, 1.5, 2.0)
MEDIA_LANGUAGE = re.compile(r"[A-Za-z0-9_-]+")
BROWSER_ZOOM_DEFAULT = 1.0
BROWSER_ZOOM_MIN = 0.25
BROWSER_ZOOM_MAX = 5.0
BIBLE_DEFAULT_THEME = "paper"
BIBLE_THEMES = ("reading", "night", "blue", "paper", "graphite", "margin")
BIBLE_DEFAULT_REFERENCE = "selection"
BIBLE_REFERENCES = (BIBLE_DEFAULT_REFERENCE, "visible", "chapter")
BIBLE_SCALE_DEFAULT = 100
BIBLE_SCALE_MIN = 75
BIBLE_SCALE_MAX = 150
BIBLE_FAMILY_LIMIT = 100
MONITOR_OVERRIDES = ("off", "timer")
BOTTOM_DOCK = 2
PANEL_FIELDS = {
    "right": "right_panel_width",
    "bottom": "bottom_panel_height",
    "scenes": "scenes_panel_width",
    "sources": "sources_panel_width",
    "layers": "layers_panel_width",
    "properties": "properties_panel_width",
}

type MonitorAllocations = tuple[tuple[str, str], ...]


def valid_share_coordinate(value: int, *, allow_unset: bool = False) -> bool:
    """Only stored settings can use -1 for a missing QML coordinate."""
    return type(value) is int and (-1 if allow_unset else 0) <= value < 2**31


def valid_panel_size(value: object) -> bool:
    """Accept zero for a panel that was never resized. The interface owns the usable range."""
    return type(value) is int and 0 <= value < 2**31


def valid_dock(value: object, *, bottom: bool = True) -> TypeGuard[int]:
    """Temporary, right or, for tools that allow it, bottom, as declared by WorkspaceTool."""
    return type(value) is int and 0 <= value <= (BOTTOM_DOCK if bottom else 1)


def valid_panel_order(value: object) -> TypeGuard[str]:
    """Space-separated tool keys. Unknown keys stay valid, so tools can come and go."""
    return (
        isinstance(value, str)
        and re.fullmatch(r"([a-z]+( [a-z]+)*)?", value) is not None
        and len(set(value.split())) == len(value.split())
    )


def valid_panel_tool(value: object) -> TypeGuard[str]:
    """Accept an empty key for a panel whose tab was never chosen."""
    return valid_panel_order(value) and " " not in value


def valid_sidebar_layout(value: object) -> TypeGuard[str]:
    """Space-separated section and group keys. A section inside a group is written as group/section."""
    return (
        isinstance(value, str)
        and re.fullmatch(r"([a-z]+(/[a-z]+)?( [a-z]+(/[a-z]+)?)*)?", value) is not None
        and len({entry.split("/")[-1] for entry in value.split()}) == len(value.split())
    )


def valid_screen_key(key: str) -> bool:
    return isinstance(key, str) and bool(key.strip()) and key.isprintable()


def valid_linked_folder(path: object) -> TypeGuard[str]:
    """Check syntax only. An offline root remains a valid preference."""
    return isinstance(path, str) and (not path or ("\0" not in path and os.path.isabs(path)))


def normalize_browser_zoom(value: object) -> float:
    """Normalize browser events and legacy preferences before creating a snapshot."""
    if not isinstance(value, (int, float, str)) or isinstance(value, bool):
        return BROWSER_ZOOM_DEFAULT
    try:
        factor = float(value)
    except (ValueError, OverflowError):
        return BROWSER_ZOOM_DEFAULT
    if not math.isfinite(factor):
        return BROWSER_ZOOM_DEFAULT
    return max(BROWSER_ZOOM_MIN, min(factor, BROWSER_ZOOM_MAX))


def valid_bible_theme(value: object) -> bool:
    return isinstance(value, str) and (
        value in BIBLE_THEMES or re.fullmatch("[0-9a-f]{32}", value) is not None
    )


@dataclass(frozen=True, slots=True)
class BibleFont:
    theme: str = BIBLE_DEFAULT_THEME
    family: str = ""
    scale: int = BIBLE_SCALE_DEFAULT
    reference: str = field(default=BIBLE_DEFAULT_REFERENCE, kw_only=True)

    def __post_init__(self) -> None:
        if not valid_bible_theme(self.theme):
            raise ValueError("Invalid Bible theme")
        if self.reference not in BIBLE_REFERENCES:
            raise ValueError("Invalid Bible reference format")
        if (
            not isinstance(self.family, str)
            or len(self.family) > BIBLE_FAMILY_LIMIT
            or not self.family.isprintable()
            or self.family != self.family.strip()
        ):
            raise ValueError("Invalid Bible font family")
        if type(self.scale) is not int or not BIBLE_SCALE_MIN <= self.scale <= BIBLE_SCALE_MAX:
            raise ValueError("Invalid Bible font scale")


@dataclass(frozen=True, slots=True)
class BibleStyle(BibleFont):
    separate: bool = False

    def __post_init__(self) -> None:
        BibleFont.__post_init__(self)
        if type(self.separate) is not bool:
            raise ValueError("Invalid Bible pagination")


@dataclass(frozen=True, slots=True)
class Options:
    language: str = ""
    theme: int = 0
    volume: float = 1.0
    rate: float = 1.0
    play_order: int = Order.OFF.value
    loop: bool = False
    meetings_auto_download: bool = False
    media_language: str = ""
    video_quality: int = DEFAULT_HEIGHT
    download_sort: str = "name"
    browser_zoom: float = BROWSER_ZOOM_DEFAULT
    windowed_preview: bool = False
    match_projection_aspect: bool = False
    constrain_to_frame: bool = False
    playback_protection: bool = True
    public_talk_path: str = ""
    linked_folder_path: str = ""
    auto_share: bool = False
    share_hotkey: str = ""
    share_x: int = -1
    share_y: int = -1
    announce_songs: bool = False
    start_videos_paused: bool = False
    right_panel_width: int = 0
    bottom_panel_height: int = 0
    scenes_panel_width: int = 0
    sources_panel_width: int = 0
    layers_panel_width: int = 0
    properties_panel_width: int = 0
    timer_in_rail: bool = False
    timer_dock: int = 0
    media_in_rail: bool = True
    media_dock: int = 0
    panel_order: str = ""
    right_panel_tool: str = ""
    bottom_panel_tool: str = ""
    sidebar_layout: str = ""
    bible_theme: str = BIBLE_DEFAULT_THEME
    bible_separate: bool = False

    def __post_init__(self) -> None:
        if self.language != "" and self.language not in LANGUAGES:
            raise ValueError("Invalid language")
        if type(self.theme) is not int or self.theme not in (0, 1, 2):
            raise ValueError("Invalid theme")
        if type(self.volume) not in (float, int) or not 0 <= self.volume <= 1:
            raise ValueError("Invalid volume")
        if type(self.rate) not in (float, int) or self.rate not in RATES:
            raise ValueError("Invalid playback speed")
        if type(self.play_order) is not int or self.play_order not in Order:
            raise ValueError("Invalid playback order")
        if type(self.playback_protection) is not bool or not isinstance(self.public_talk_path, str):
            raise ValueError("Invalid media options")
        if any(
            type(flag) is not bool
            for flag in (self.auto_share, self.announce_songs, self.start_videos_paused)
        ):
            raise ValueError("Invalid sharing or playback flag")
        if not isinstance(self.share_hotkey, str) or self.share_hotkey != self.share_hotkey.strip():
            raise ValueError("Invalid share hotkey")
        if not all(valid_share_coordinate(axis, allow_unset=True) for axis in (self.share_x, self.share_y)):
            raise ValueError("Invalid share position")
        if not valid_linked_folder(self.linked_folder_path):
            raise ValueError("Invalid linked folder path")
        if type(self.loop) is not bool:
            raise ValueError("Invalid repeat setting")
        if type(self.meetings_auto_download) is not bool:
            raise ValueError("Invalid automatic meeting download setting")
        if not isinstance(self.media_language, str) or (
            self.media_language and not MEDIA_LANGUAGE.fullmatch(self.media_language)
        ):
            raise ValueError("Invalid media language code")
        if self.download_sort not in ("name", "-name", "size", "-size", "date", "-date"):
            raise ValueError("Invalid download sort order")
        if type(self.video_quality) is not int or self.video_quality not in HEIGHTS:
            raise ValueError("Invalid video quality")
        if type(self.windowed_preview) is not bool:
            raise ValueError("Invalid windowed preview setting")
        if type(self.match_projection_aspect) is not bool or type(self.constrain_to_frame) is not bool:
            raise ValueError("Invalid framing preferences")
        if type(self.browser_zoom) not in (float, int) or not (
            BROWSER_ZOOM_MIN <= self.browser_zoom <= BROWSER_ZOOM_MAX
        ):
            raise ValueError("Invalid browser zoom")
        if not all(valid_panel_size(getattr(self, field)) for field in PANEL_FIELDS.values()):
            raise ValueError("Invalid panel size")
        if type(self.timer_in_rail) is not bool:
            raise ValueError("Invalid timer panel flag")
        if not valid_dock(self.timer_dock):
            raise ValueError("Invalid timer dock")
        if type(self.media_in_rail) is not bool:
            raise ValueError("Invalid media panel flag")
        if not valid_dock(self.media_dock, bottom=False):
            raise ValueError("Invalid media dock")
        if not valid_panel_order(self.panel_order):
            raise ValueError("Invalid panel order")
        if not valid_panel_tool(self.right_panel_tool) or not valid_panel_tool(self.bottom_panel_tool):
            raise ValueError("Invalid panel tool")
        if not valid_sidebar_layout(self.sidebar_layout):
            raise ValueError("Invalid sidebar layout")
        if not valid_bible_theme(self.bible_theme) or type(self.bible_separate) is not bool:
            raise ValueError("Invalid Bible projection options")


@dataclass(frozen=True, slots=True)
class BackgroundSongOptions:
    enabled: bool = False
    volume: int = 25
    fade_seconds: int = 5
    stop_before_seconds: int = 50

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool:
            raise ValueError("Invalid background song flag")
        for value, maximum in ((self.volume, 100), (self.fade_seconds, 30), (self.stop_before_seconds, 300)):
            if type(value) is not int or not 0 <= value <= maximum:
                raise ValueError("Invalid background song setting")


@dataclass(frozen=True, slots=True)
class ZoomOptions:
    enabled: bool = True
    mute_during_playback: bool = False
    monitoring: bool = False
    timer_integration: bool = False
    dock: int = 0
    background_song_link: bool = False

    def __post_init__(self) -> None:
        flags = (
            self.enabled,
            self.mute_during_playback,
            self.monitoring,
            self.timer_integration,
            self.background_song_link,
        )
        if any(type(value) is not bool for value in flags):
            raise ValueError("Invalid Zoom flag")
        if not valid_dock(self.dock, bottom=False):
            raise ValueError("Invalid Zoom dock")


@dataclass(frozen=True, slots=True)
class WindowPlacement:
    """Normal client bounds relative to the display work area, in logical pixels."""

    screen: str
    x: int
    y: int
    width: int
    height: int
    state: str

    def __post_init__(self) -> None:
        if not isinstance(self.screen, str) or self.state not in ("normal", "maximized", "fullscreen"):
            raise ValueError("Invalid window placement")
        if not all(
            type(n) is int and -(2**31) <= n < 2**31 for n in (self.x, self.y, self.width, self.height)
        ):
            raise ValueError("Invalid window coordinates")
        if self.width <= 0 or self.height <= 0:
            raise ValueError("Invalid window size")


@dataclass(frozen=True, slots=True)
class ProfileData:
    options: Options = Options()
    schedule: Schedule | None = None
    automation: Automation = Automation()
    monitor_allocations: MonitorAllocations = ()
    zoom: ZoomOptions = ZoomOptions()
    background_song: BackgroundSongOptions = BackgroundSongOptions()
    remote: RemoteControlSettingsSnapshot = RemoteControlSettingsSnapshot()
    room: RoomSettings = RoomSettings()
    obs: ObsSettings = ObsSettings()
    window: WindowPlacement | None = None
    bible_fonts: tuple[BibleFont, ...] = ()
    # Assigned by storage. Identity is never part of a preferences edit.
    remote_code: str = field(default="", compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.options, Options) or not isinstance(self.automation, Automation):
            raise ValueError("Invalid profile settings")
        if self.schedule is not None and not isinstance(self.schedule, Schedule):
            raise ValueError("Invalid schedule")
        if self.window is not None and not isinstance(self.window, WindowPlacement):
            raise ValueError("Invalid profile window placement")
        if not isinstance(self.obs, ObsSettings):
            raise ValueError("Invalid OBS settings")
        if not isinstance(self.zoom, ZoomOptions):
            raise ValueError("Invalid Zoom settings")
        if not isinstance(self.background_song, BackgroundSongOptions):
            raise ValueError("Invalid background song settings")
        if not isinstance(self.remote, RemoteControlSettingsSnapshot):
            raise ValueError("Invalid remote settings")
        if not isinstance(self.room, RoomSettings):
            raise ValueError("Invalid room settings")
        fonts = self.bible_fonts
        if not isinstance(fonts, tuple):
            raise ValueError("Invalid Bible fonts")
        if fonts:
            if any(type(font) is not BibleFont for font in fonts):
                raise ValueError("Invalid Bible font")
            if len({font.theme for font in fonts}) != len(fonts):
                raise ValueError("Duplicate Bible font")
            overrides = (
                font
                for font in fonts
                if font.family
                or font.scale != BIBLE_SCALE_DEFAULT
                or font.reference != BIBLE_DEFAULT_REFERENCE
            )
            object.__setattr__(self, "bible_fonts", tuple(sorted(overrides, key=lambda font: font.theme)))
        if self.remote_code != "":
            validate_remote_profile_code(self.remote_code)
        allocations = self.monitor_allocations
        if not isinstance(allocations, tuple) or not all(
            isinstance(pair, tuple)
            and len(pair) == 2
            and valid_screen_key(pair[0])
            and pair[1] in MONITOR_OVERRIDES
            for pair in allocations
        ):
            raise ValueError("Invalid monitor allocation")
        if allocations:
            if len(dict(allocations)) != len(allocations):
                raise ValueError("Duplicate monitor allocation")
            object.__setattr__(self, "monitor_allocations", tuple(sorted(allocations)))

    def bible_font(self, theme: str) -> BibleFont:
        for font in self.bible_fonts:
            if font.theme == theme:
                return font
        return BibleFont(theme)


@dataclass(frozen=True, slots=True)
class Changes:
    before: ProfileData
    after: ProfileData
