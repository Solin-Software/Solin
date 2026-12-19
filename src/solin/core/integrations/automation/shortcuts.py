"""Automatic action dispatch (keyboard shortcuts, USB relays) for app events."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import os
import shutil
import subprocess
import sys
from typing import Protocol

from PySide6.QtCore import (
    QObject,
    Qt,
    QTimer,
)
from PySide6.QtGui import QKeySequence

from .auto_key_actions import (
    EVENT_MEDIA_ENDED,
    EVENT_MEDIA_STARTED,
    EVENT_VIDEO_ENDED,
    EVENT_VIDEO_STARTED,
    IDLE_EVENTS,
    AutoKeyAction,
    available_auto_key_events,
    first_shortcut_chord,
)
from .usb_relay import UsbRelayController
from .control_shortcuts import gamepad_button_trigger, parse_gamepad_trigger

log = logging.getLogger(__name__)


def canonical_keyboard_shortcut(text: str) -> str:
    sequence = QKeySequence.fromString(text, QKeySequence.SequenceFormat.PortableText)
    if sequence.isEmpty() or sequence[0].key() == Qt.Key.Key_unknown:
        return ""
    return QKeySequence(sequence[0]).toString(QKeySequence.SequenceFormat.PortableText)


def canonical_control_trigger(text: str) -> str:
    trigger = parse_gamepad_trigger(text)
    if trigger is None:
        return canonical_keyboard_shortcut(text)
    kind, number = trigger
    return gamepad_button_trigger(number) if kind == "button" else text


_MODIFIER_ALIASES = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "shift": "shift",
    "alt": "alt",
    "option": "alt",
    "meta": "meta",
    "cmd": "meta",
    "command": "meta",
    "win": "meta",
    "windows": "meta",
}


class AutoKeySettingsSource(Protocol):
    def is_enabled(self) -> bool: ...

    def actions(self) -> list[AutoKeyAction]: ...


# Moving between media items can briefly report "media ended" or "video
# ended". Waiting this long before applying their relay actions keeps a light
# from flashing.
RELAY_IDLE_DELAY_MS = 1500
_SHUTDOWN_RELAY_WAIT_MS = 1500
# A start cancels the waiting relay actions of the end it follows.
_CANCELLED_BY = {EVENT_MEDIA_STARTED: EVENT_MEDIA_ENDED, EVENT_VIDEO_STARTED: EVENT_VIDEO_ENDED}


class AutoKeyDispatcher(QObject):
    """Runs the configured actions of each event: shortcuts in order, relays at once."""

    def __init__(
        self, settings: AutoKeySettingsSource, parent=None,
        *, relay: UsbRelayController | None = None,
    ):
        super().__init__(parent)
        self._settings = settings
        self._relay = relay if relay is not None else UsbRelayController(self)
        # Relay actions of end events, waiting out RELAY_IDLE_DELAY_MS in order.
        self._pending_relays: list[AutoKeyAction] = []
        self._closed = False
        self._idle_timer = QTimer(self)
        self._idle_timer.setSingleShot(True)
        self._idle_timer.setInterval(RELAY_IDLE_DELAY_MS)
        self._idle_timer.timeout.connect(self._apply_pending_relays)

    @property
    def relay(self) -> UsbRelayController:
        return self._relay

    def dispatch(self, event: str) -> None:
        if self._closed or event not in available_auto_key_events(sys.platform):
            return
        if not self._settings.is_enabled():
            return
        actions = self._actions_for(event)
        relays = [action for action in actions if action.is_relay]
        if event in IDLE_EVENTS:
            # "Video ended" and "media ended" can arrive together: keep both.
            if relays:
                self._pending_relays += relays
                self._idle_timer.start()
        elif self._pending_relays or relays:
            # A start cancels the end it follows, so the light does not flash;
            # other waiting changes apply now, before this event's own.
            cancelled = _CANCELLED_BY.get(event)
            self._idle_timer.stop()
            waiting, self._pending_relays = self._pending_relays, []
            self._switch_relays([action for action in waiting if action.event != cancelled])
            self._switch_relays(relays)
        shortcuts = [action for action in actions if not action.is_relay]
        for index, action in enumerate(shortcuts):
            QTimer.singleShot(
                index * 160,
                lambda sequence=action.sequence: self._send(sequence),
            )

    def restore_idle_state(self) -> None:
        """Apply the "media ended" and "video ended" relay actions: nothing is shown."""
        self._idle_timer.stop()
        self._pending_relays = []
        if not self._closed and self._settings.is_enabled():
            self._switch_relays([action for event in IDLE_EVENTS
                                 for action in self._actions_for(event) if action.is_relay])

    def shutdown(self) -> None:
        """Leave relays in their idle state, then stop the relay thread."""
        if self._closed:
            return
        self.restore_idle_state()
        self._closed = True
        self._relay.shutdown(_SHUTDOWN_RELAY_WAIT_MS)

    def _actions_for(self, event: str) -> list[AutoKeyAction]:
        return [
            action for action in self._settings.actions()
            if action.enabled and action.event == event
        ]

    def _apply_pending_relays(self) -> None:
        relays, self._pending_relays = self._pending_relays, []
        self._switch_relays(relays)

    def _switch_relays(self, relays: list[AutoKeyAction]) -> None:
        for action in relays:
            self._relay.set_state(action.relay_port, action.relay_on)

    def _send(self, sequence: str) -> None:
        try:
            send_key_sequence(sequence)
        except Exception:  # noqa: BLE001 - desktop automation worker boundary
            log.exception("Failed to send automatic key sequence: %s", sequence)


def send_key_sequence(sequence: str) -> bool:
    """Send one Qt-style key sequence such as Ctrl+Alt+1."""
    chord = first_shortcut_chord(sequence)
    return _send_chord(chord) if chord else False


def _send_chord(chord: str) -> bool:
    modifiers, key = _parse_chord(chord)
    if not key:
        return False
    if sys.platform == "win32":
        return _send_chord_windows(modifiers, key)
    if sys.platform == "darwin":
        return _send_chord_macos(modifiers, key)
    return _send_chord_linux(modifiers, key)


def _parse_chord(chord: str) -> tuple[list[str], str]:
    raw_tokens = [t.strip() for t in chord.replace("++", "+Plus").split("+")]
    modifiers: list[str] = []
    key_parts: list[str] = []
    for token in raw_tokens:
        if not token:
            continue
        normalized = token.lower().replace(" ", "")
        modifier = _MODIFIER_ALIASES.get(normalized)
        if modifier:
            if modifier not in modifiers:
                modifiers.append(modifier)
        else:
            key_parts.append(token)
    return modifiers, "+".join(key_parts).strip()


_VK_NAMES = {
    "backspace": 0x08,
    "tab": 0x09,
    "clear": 0x0C,
    "return": 0x0D,
    "enter": 0x0D,
    "escape": 0x1B,
    "esc": 0x1B,
    "space": 0x20,
    "pageup": 0x21,
    "pgup": 0x21,
    "pagedown": 0x22,
    "pgdown": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "insert": 0x2D,
    "ins": 0x2D,
    "delete": 0x2E,
    "del": 0x2E,
    "plus": 0xBB,
    "minus": 0xBD,
    "comma": 0xBC,
    "period": 0xBE,
    "slash": 0xBF,
    "backslash": 0xDC,
}

for _i in range(1, 25):
    _VK_NAMES[f"f{_i}"] = 0x70 + _i - 1

_WIN_MODIFIERS = {
    "shift": 0x10,
    "ctrl": 0x11,
    "alt": 0x12,
    "meta": 0x5B,
}


def _vk_for_key(key: str) -> int:
    normalized = key.lower().replace(" ", "")
    if normalized in _VK_NAMES:
        return _VK_NAMES[normalized]
    if len(key) == 1:
        char = key.upper()
        if "A" <= char <= "Z" or "0" <= char <= "9":
            return ord(char)
        if sys.platform == "win32":
            vk = ctypes.windll.user32.VkKeyScanW(ord(key))
            if vk != -1:
                return vk & 0xFF
    return 0


_HOTKEY_MODIFIER_FLAGS = {
    "alt": 0x0001,
    "ctrl": 0x0002,
    "shift": 0x0004,
    "meta": 0x0008,
}


def _scan_hotkey_character(key: str) -> int:
    if sys.platform != "win32":
        return ord(key.upper()) if key.isascii() and key.isalnum() else -1
    if ord(key) > 0xFFFF:
        return -1
    # Indexing produces a separate ctypes function, so dispatch's binding is
    # unaffected by the incoming hotkey conversion.
    scan = ctypes.windll.user32["VkKeyScanW"]
    scan.argtypes = (wintypes.WCHAR,)
    scan.restype = ctypes.c_short
    return scan(key)


def windows_hotkey_for_sequence(sequence: str) -> tuple[int, int] | None:
    """Translate a Qt sequence into ``RegisterHotKey`` (modifier flags, virtual key)."""
    chord = first_shortcut_chord(sequence)
    if not chord:
        return None
    modifiers, key = _parse_chord(chord)
    if not key:
        return None
    flags = 0
    for modifier in modifiers:
        flags |= _HOTKEY_MODIFIER_FLAGS.get(modifier, 0)
    if key == "Plus":
        key = "+"
    if len(key) != 1:
        vk = _vk_for_key(key)
        return (flags, vk) if vk else None

    # Portable Qt renders letter names in upper case regardless of Shift.
    character = key.lower()
    scan = _scan_hotkey_character(character if len(character) == 1 else key)
    shift_state = scan >> 8
    if scan == -1 or shift_state & ~0x07:
        return None
    for bit, modifier in enumerate(("shift", "ctrl", "alt")):
        if shift_state & (1 << bit):
            flags |= _HOTKEY_MODIFIER_FLAGS[modifier]
    return flags, scan & 0xFF


def _send_chord_windows(modifiers: list[str], key: str) -> bool:
    vk = _vk_for_key(key)
    if not vk:
        log.warning("Unsupported automatic shortcut key on Windows: %s", key)
        return False

    ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", wintypes.DWORD),
            ("wParamL", wintypes.WORD),
            ("wParamH", wintypes.WORD),
        ]

    class INPUT_UNION(ctypes.Union):
        _fields_ = [
            ("mi", MOUSEINPUT),
            ("ki", KEYBDINPUT),
            ("hi", HARDWAREINPUT),
        ]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("union", INPUT_UNION)]

    INPUT_KEYBOARD = 1
    KEYEVENTF_KEYUP = 0x0002

    events: list[INPUT] = []

    def add(vk_code: int, flags: int = 0) -> None:
        inp = INPUT()
        inp.type = INPUT_KEYBOARD
        inp.union.ki = KEYBDINPUT(vk_code, 0, flags, 0, 0)
        events.append(inp)

    mod_vks = [_WIN_MODIFIERS[m] for m in modifiers if m in _WIN_MODIFIERS]
    for mod_vk in mod_vks:
        add(mod_vk)
    add(vk)
    add(vk, KEYEVENTF_KEYUP)
    for mod_vk in reversed(mod_vks):
        add(mod_vk, KEYEVENTF_KEYUP)

    arr = (INPUT * len(events))(*events)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
    user32.SendInput.restype = wintypes.UINT
    sent = user32.SendInput(len(events), arr, ctypes.sizeof(INPUT))
    if sent != len(events):
        err = ctypes.get_last_error()
        log.warning(
            "SendInput sent %s/%s events for %s+%s (last_error=%s)",
            sent,
            len(events),
            "+".join(modifiers),
            key,
            err,
        )
        return False
    return True


_MAC_MODIFIERS = {
    "shift": "shift down",
    "ctrl": "control down",
    "alt": "option down",
    "meta": "command down",
}

_MAC_KEY_CODES = {
    "return": 36,
    "enter": 36,
    "tab": 48,
    "space": 49,
    "delete": 51,
    "backspace": 51,
    "escape": 53,
    "esc": 53,
    "left": 123,
    "right": 124,
    "down": 125,
    "up": 126,
    "home": 115,
    "end": 119,
    "pageup": 116,
    "pgup": 116,
    "pagedown": 121,
    "pgdown": 121,
}


def _send_chord_macos(modifiers: list[str], key: str) -> bool:
    using = [_MAC_MODIFIERS[m] for m in modifiers if m in _MAC_MODIFIERS]
    using_clause = ""
    if using:
        using_clause = " using {" + ", ".join(using) + "}"
    normalized = key.lower().replace(" ", "")
    if len(key) == 1 and normalized not in _MAC_KEY_CODES:
        escaped = key.replace("\\", "\\\\").replace('"', '\\"')
        command = f'tell application "System Events" to keystroke "{escaped}"{using_clause}'
    else:
        code = _MAC_KEY_CODES.get(normalized)
        if code is None:
            return False
        command = f'tell application "System Events" to key code {code}{using_clause}'
    try:
        subprocess.run(
            ["osascript", "-e", command],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=1.0,
        )
        return True
    except (OSError, subprocess.SubprocessError):
        return False


_XDOTOOL_KEYS = {
    "ctrl": "ctrl",
    "shift": "shift",
    "alt": "alt",
    "meta": "super",
}

_LINUX_KEY_NAMES = {
    "return": "Return",
    "enter": "Return",
    "escape": "Escape",
    "esc": "Escape",
    "space": "space",
    "tab": "Tab",
    "backspace": "BackSpace",
    "delete": "Delete",
    "del": "Delete",
    "insert": "Insert",
    "ins": "Insert",
    "pageup": "Page_Up",
    "pgup": "Page_Up",
    "pagedown": "Page_Down",
    "pgdown": "Page_Down",
    "left": "Left",
    "right": "Right",
    "up": "Up",
    "down": "Down",
    "home": "Home",
    "end": "End",
    "plus": "plus",
    "minus": "minus",
}


def _send_chord_linux(modifiers: list[str], key: str) -> bool:
    xdotool = shutil.which("xdotool")
    if not xdotool:
        log.warning("xdotool not found; automatic keys are unavailable on this Linux session")
        return False
    normalized = key.lower().replace(" ", "")
    key_name = _LINUX_KEY_NAMES.get(normalized)
    if key_name is None:
        if len(key) == 1:
            key_name = key
        elif normalized.startswith("f") and normalized[1:].isdigit():
            key_name = normalized.upper()
        else:
            return False
    parts = [_XDOTOOL_KEYS[m] for m in modifiers if m in _XDOTOOL_KEYS]
    parts.append(key_name)
    env = os.environ.copy()
    try:
        result = subprocess.run(
            [xdotool, "key", "--clearmodifiers", "+".join(parts)],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=1.0,
            env=env,
        )
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False
