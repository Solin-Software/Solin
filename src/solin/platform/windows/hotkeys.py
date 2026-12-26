"""Layout-aware Win32 key translation and GUI-thread hotkey registration."""

import ctypes
import logging
import sys
from collections.abc import Callable
from ctypes import wintypes
from itertools import count

from PySide6.QtCore import QAbstractNativeEventFilter, QByteArray, QCoreApplication, QKeyCombination, Qt
from PySide6.QtGui import QKeySequence

_MODIFIERS = {
    Qt.KeyboardModifier.AltModifier: 1,
    Qt.KeyboardModifier.ControlModifier: 2,
    Qt.KeyboardModifier.ShiftModifier: 4,
    Qt.KeyboardModifier.MetaModifier: 8,
}
_VIRTUAL_KEYS = {
    Qt.Key.Key_Backspace: 0x08,
    Qt.Key.Key_Tab: 0x09,
    Qt.Key.Key_Clear: 0x0C,
    Qt.Key.Key_Return: 0x0D,
    Qt.Key.Key_Enter: 0x0D,
    Qt.Key.Key_Escape: 0x1B,
    Qt.Key.Key_Space: 0x20,
    Qt.Key.Key_PageUp: 0x21,
    Qt.Key.Key_PageDown: 0x22,
    Qt.Key.Key_End: 0x23,
    Qt.Key.Key_Home: 0x24,
    Qt.Key.Key_Left: 0x25,
    Qt.Key.Key_Up: 0x26,
    Qt.Key.Key_Right: 0x27,
    Qt.Key.Key_Down: 0x28,
    Qt.Key.Key_Insert: 0x2D,
    Qt.Key.Key_Delete: 0x2E,
    **{Qt.Key(Qt.Key.Key_F1 + n): 0x70 + n for n in range(24)},
}


def _scan_character(character: str) -> int:
    if sys.platform != "win32":
        return -1
    # Indexed lookup gives this call its own function prototype, including on workers.
    scan = ctypes.windll.user32["VkKeyScanW"]
    scan.argtypes = (wintypes.WCHAR,)
    scan.restype = ctypes.c_short
    return scan(character)


def windows_hotkey_for_sequence(sequence: str) -> tuple[int, int] | None:
    """Return MOD flags and virtual key for one Qt PortableText chord."""
    chord = QKeySequence.fromString(sequence, QKeySequence.SequenceFormat.PortableText)
    if chord.count() != 1:
        return None
    # QKeySequence indexing is missing from the PySide stubs.
    combination: QKeyCombination = chord[0]  # pyright: ignore[reportIndexIssue]
    modifiers = combination.keyboardModifiers()
    if modifiers & (Qt.KeyboardModifier.KeypadModifier | Qt.KeyboardModifier.GroupSwitchModifier):
        return None
    flags = sum(flag for modifier, flag in _MODIFIERS.items() if modifiers & modifier)
    key = combination.key()
    if key in _VIRTUAL_KEYS:
        return flags, _VIRTUAL_KEYS[key]
    if not 0x20 < key <= 0xFFFF:
        return None
    # PortableText capitalizes letters regardless of Shift. The local layout
    # can also require Shift or AltGr for digits and punctuation.
    character = chr(key)
    lower = character.lower()
    scan = _scan_character(lower if len(lower) == 1 else character)
    state = scan >> 8
    if state & ~7:
        return None
    implicit = (state & 1) << 2 | (state & 2) | (state & 4) >> 2
    return flags | implicit, scan & 0xFF


class WindowsHotkeys(QAbstractNativeEventFilter):
    """Receive only our own thread messages. Old IDs can still be in the OS queue."""

    _ids = count(1)
    _MAX_ID = 0xBFFF
    _WM_HOTKEY = 0x0312
    _MOD_NOREPEAT = 0x4000

    def __init__(self, activated: Callable[[int], None], user32: ctypes.CDLL) -> None:
        super().__init__()
        self._user = user32
        self._user.RegisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT)
        self._user.RegisterHotKey.restype = wintypes.BOOL
        self._user.UnregisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int)
        self._user.UnregisterHotKey.restype = wintypes.BOOL
        self._activated = activated
        self._registered: set[int] = set()

    def register(self, modifiers: int, vk: int) -> int | None:
        app = QCoreApplication.instance()
        if app is None or len(self._registered) >= self._MAX_ID:
            return None
        # Focus changes release and re-register shortcuts. Delay reuse for a full
        # circuit of the application ID range to let queued WM_HOTKEYs drain.
        identifier = (next(self._ids) - 1) % self._MAX_ID + 1
        while identifier in self._registered:
            identifier = (next(self._ids) - 1) % self._MAX_ID + 1
        if not self._user.RegisterHotKey(None, identifier, modifiers | self._MOD_NOREPEAT, vk):
            return None
        if not self._registered:
            app.installNativeEventFilter(self)
        self._registered.add(identifier)
        return identifier

    def clear(self) -> None:
        if not self._registered:
            return
        app = QCoreApplication.instance()
        if app is not None:
            app.removeNativeEventFilter(self)
        for identifier in self._registered:
            self._user.UnregisterHotKey(None, identifier)
        self._registered.clear()

    def nativeEventFilter(
        self, eventType: QByteArray | bytes | bytearray | memoryview, message: int, /
    ) -> tuple[bool, int]:
        # PySide may pass a size-zero VoidPtr, which tests false even for valid addresses.
        address = int(message) if message is not None else 0
        if address and eventType in (b"windows_dispatcher_MSG", b"windows_generic_MSG"):
            msg = wintypes.MSG.from_address(address)
            if not msg.hWnd and msg.message == self._WM_HOTKEY and msg.wParam in self._registered:
                self._activated(msg.wParam)
                return True, 0
        return False, 0


def create_hotkeys(activated: Callable[[int], None]) -> WindowsHotkeys | None:
    if sys.platform == "win32":
        try:
            return WindowsHotkeys(activated, ctypes.WinDLL("user32", use_last_error=True))
        except OSError:
            logging.getLogger(__name__).warning("Global hotkeys unavailable", exc_info=True)
    return None
