from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from solin.core.foundation.constants import QSETTINGS_PREFS_APP
from solin.core.foundation.settings_keys import SettingsKey
from solin.core.foundation.settings_store import SettingsStore
from solin.core.profiles.settings import ProfileSettings

from .auto_key_actions import AutoKeyAction, parse_actions, serialize_actions
from .control_shortcuts import (
    ControlShortcut,
    parse_control_shortcuts,
    serialize_control_shortcuts,
)


def _as_int(value: object, default: int) -> int:
    if not isinstance(value, (str, bytes, bytearray, int, float)):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True, slots=True)
class _ProfilePrefsSettings:
    settings: SettingsStore

    @classmethod
    def for_profile_settings(cls, profile_settings: ProfileSettings):
        return cls(
            SettingsStore.for_namespace(
                profile_settings.organization,
                QSETTINGS_PREFS_APP,
            )
        )


class OBSConnectionSettings(Protocol):
    def is_configured(self) -> bool: ...

    def websocket_port(self, default: int = 4455) -> int: ...

    def password(self) -> str: ...


@dataclass(frozen=True, slots=True)
class OBSSettingsStore(_ProfilePrefsSettings):
    def is_enabled(self) -> bool:
        return bool(self.settings.value(SettingsKey.OBS_ENABLED, False, bool))

    def set_enabled(self, enabled: bool) -> None:
        self.settings.set_value(SettingsKey.OBS_ENABLED, bool(enabled))

    def websocket_port(self, default: int = 4455) -> int:
        return _as_int(self.settings.value(SettingsKey.OBS_PORT, default, int), default)

    def raw_websocket_port(self) -> str:
        return self.settings.string(SettingsKey.OBS_PORT)

    def is_configured(self) -> bool:
        return self.websocket_port(default=0) > 0

    def password(self) -> str:
        return self.settings.string(SettingsKey.OBS_PASSWORD)

    def set_connection(self, port: int, password: str) -> None:
        self.settings.set_value(SettingsKey.OBS_PORT, int(port), sync=False)
        self.settings.set_value(SettingsKey.OBS_PASSWORD, password, sync=False)
        self.settings.sync()

    def default_scene(self) -> str:
        return self.settings.string(SettingsKey.OBS_DEFAULT_SCENE)

    def media_window_scene(self) -> str:
        return self.settings.string(SettingsKey.OBS_MEDIA_WINDOW_SCENE)

    def set_scenes(self, default_scene: str, media_scene: str) -> None:
        self.settings.set_value(SettingsKey.OBS_DEFAULT_SCENE, default_scene, sync=False)
        self.settings.set_value(
            SettingsKey.OBS_MEDIA_WINDOW_SCENE,
            media_scene,
            sync=False,
        )
        self.settings.sync()

    def has_media_window_scene(self) -> bool:
        scene = self.media_window_scene()
        return bool(scene and not scene.startswith("-") and not scene.startswith("\u2014"))

    def ndi_enabled(self) -> bool:
        return bool(self.settings.value(SettingsKey.OBS_NDI_ENABLED, False, bool))

    def set_ndi_enabled(self, enabled: bool) -> None:
        self.settings.set_value(SettingsKey.OBS_NDI_ENABLED, bool(enabled))

    def ndi_source(self) -> str:
        return self.settings.string(SettingsKey.OBS_NDI_SOURCE).strip()

    def set_ndi_source(self, source: str) -> None:
        self.settings.set_value(SettingsKey.OBS_NDI_SOURCE, source)

    def ndi_stream_configured(self) -> bool:
        return self.ndi_enabled() and bool(self.ndi_source())


@dataclass(frozen=True, slots=True)
class ZoomSettingsStore(_ProfilePrefsSettings):
    def is_enabled(self) -> bool:
        return bool(self.settings.value(SettingsKey.ZOOM_ENABLED, True, bool))

    def set_enabled(self, enabled: bool) -> None:
        self.settings.set_value(SettingsKey.ZOOM_ENABLED, bool(enabled))

    def background_song_linked(self) -> bool:
        return bool(self.settings.value(SettingsKey.ZOOM_BACKGROUND_SONG_LINK, False, bool))

    def set_background_song_linked(self, linked: bool) -> None:
        self.settings.set_value(SettingsKey.ZOOM_BACKGROUND_SONG_LINK, bool(linked))

    def mute_during_playback(self) -> bool:
        return bool(self.settings.value(SettingsKey.ZOOM_MUTE_DURING_PLAYBACK, False, bool))

    def set_mute_during_playback(self, enabled: bool) -> None:
        self.settings.set_value(SettingsKey.ZOOM_MUTE_DURING_PLAYBACK, enabled)

    def raised_hands_monitoring_enabled(self) -> bool:
        return bool(self.settings.value(SettingsKey.ZOOM_RAISED_HANDS_MONITORING, False, bool))

    def set_raised_hands_monitoring_enabled(self, enabled: bool) -> None:
        self.settings.set_value(SettingsKey.ZOOM_RAISED_HANDS_MONITORING, bool(enabled))

    def raised_hands_timer_integration_enabled(self) -> bool:
        return bool(self.settings.value(SettingsKey.ZOOM_RAISED_HANDS_TIMER_INTEGRATION, False, bool))

    def set_raised_hands_timer_integration_enabled(self, enabled: bool) -> None:
        self.settings.set_value(SettingsKey.ZOOM_RAISED_HANDS_TIMER_INTEGRATION, bool(enabled))


@dataclass(frozen=True, slots=True)
class AutoKeySettingsStore(_ProfilePrefsSettings):
    def is_enabled(self) -> bool:
        return bool(self.settings.value(SettingsKey.AUTO_KEYS_ENABLED, False, bool))

    def set_enabled(self, enabled: bool) -> None:
        self.settings.set_value(SettingsKey.AUTO_KEYS_ENABLED, bool(enabled))

    def actions(self) -> list[AutoKeyAction]:
        return parse_actions(self.settings.string(SettingsKey.AUTO_KEYS_ACTIONS, "[]"))

    def save_actions(self, actions: list[AutoKeyAction]) -> None:
        self.settings.set_value(SettingsKey.AUTO_KEYS_ACTIONS, serialize_actions(actions))

    def action_count_for_event(self, event: str) -> int:
        return sum(
            1
            for action in self.actions()
            if action.enabled and action.event == event
        )


@dataclass(frozen=True, slots=True)
class ControlShortcutSettingsStore(_ProfilePrefsSettings):
    """Keys (usually sent by a game-controller mapper) that trigger Solin actions."""

    def background_enabled(self) -> bool:
        return bool(self.settings.value(SettingsKey.CONTROL_KEYS_BACKGROUND, True, bool))

    def set_background_enabled(self, enabled: bool) -> None:
        self.settings.set_value(SettingsKey.CONTROL_KEYS_BACKGROUND, bool(enabled))

    def shortcuts(self) -> list[ControlShortcut]:
        return parse_control_shortcuts(
            self.settings.string(SettingsKey.CONTROL_KEYS_SHORTCUTS, "[]")
        )

    def save_shortcuts(self, shortcuts: list[ControlShortcut]) -> None:
        self.settings.set_value(
            SettingsKey.CONTROL_KEYS_SHORTCUTS,
            serialize_control_shortcuts(shortcuts),
        )


@dataclass(frozen=True, slots=True)
class AutoShareSettingsStore(_ProfilePrefsSettings):
    def is_enabled(self) -> bool:
        return bool(self.settings.value(SettingsKey.SHARE_ENABLED, False, bool))

    def set_enabled(self, enabled: bool) -> None:
        self.settings.set_value(SettingsKey.SHARE_ENABLED, bool(enabled))

    def hotkey(self) -> str:
        hotkey = self.settings.string(SettingsKey.SHARE_HOTKEY).strip()
        if hotkey:
            return hotkey
        return (
            self.settings.string(SettingsKey.SHARE_START_HOTKEY).strip()
            or self.settings.string(SettingsKey.SHARE_STOP_HOTKEY).strip()
        )

    def ensure_hotkey(self) -> str:
        hotkey = self.hotkey()
        if hotkey and not self.settings.string(SettingsKey.SHARE_HOTKEY).strip():
            self.set_hotkey(hotkey)
        return hotkey

    def set_hotkey(self, hotkey: str) -> None:
        self.settings.set_value(SettingsKey.SHARE_HOTKEY, hotkey, sync=False)
        self.settings.remove(SettingsKey.SHARE_START_HOTKEY, sync=False)
        self.settings.remove(SettingsKey.SHARE_STOP_HOTKEY, sync=False)
        self.settings.sync()

    def is_configured(self) -> bool:
        x, y = self.click_position()
        return self.is_enabled() and bool(self.hotkey()) and x >= 0 and y >= 0

    def click_position(self) -> tuple[int, int]:
        return (
            _as_int(self.settings.value(SettingsKey.SHARE_CLICK_X, -1, int), -1),
            _as_int(self.settings.value(SettingsKey.SHARE_CLICK_Y, -1, int), -1),
        )

    def has_click_position(self) -> bool:
        x, y = self.click_position()
        return x >= 0 and y >= 0

    def set_click_position(self, x: int, y: int) -> None:
        if x < 0 or y < 0:
            raise ValueError("Share click position must use non-negative coordinates")
        self.settings.set_value(SettingsKey.SHARE_CLICK_X, int(x), sync=False)
        self.settings.set_value(SettingsKey.SHARE_CLICK_Y, int(y), sync=False)
        self.settings.sync()
