"""Win32 share targets in physical virtual-desktop coordinates."""

import ctypes
import time
from collections.abc import Iterator
from contextlib import contextmanager
from ctypes import wintypes as wt

from solin.platform.windows.zoom.native import Input, KeyInput, MouseInput, WindowsDesktop
from solin.platform.windows.zoom.native import Point as WinPoint

from ._contract import CLICK_INTERVAL_MS, Cancelled, Chord, Point, Window, never_cancelled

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


def accepts(chord: Chord) -> bool:
    return chord.name in _VK_NAMES or (len(chord.key) == 1 and ord(chord.key) <= 0xFFFF)


class Windows:
    def __init__(self) -> None:
        self._native = WindowsDesktop()
        user = self._native.user
        user.GetPhysicalCursorPos.argtypes = [ctypes.POINTER(WinPoint)]
        user.GetPhysicalCursorPos.restype = wt.BOOL
        user.SetPhysicalCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
        user.SetPhysicalCursorPos.restype = wt.BOOL
        user.GetSystemMetrics.argtypes = [ctypes.c_int]
        user.GetSystemMetrics.restype = ctypes.c_int
        user.VkKeyScanW.argtypes = [wt.WCHAR]
        user.VkKeyScanW.restype = ctypes.c_short

    @contextmanager
    def session(self) -> Iterator[None]:
        # GetWindowRect and WindowFromPoint must agree with GetPhysicalCursorPos.
        set_context = self._native.user.SetThreadDpiAwarenessContext
        previous = set_context(-4)  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
        if not previous:
            raise OSError("Cannot establish physical desktop coordinates")
        try:
            yield
        finally:
            set_context(previous)

    def cursor(self) -> Point | None:
        point = WinPoint()
        if self._native.user.GetPhysicalCursorPos(ctypes.byref(point)):
            return point.x, point.y
        return None

    def windows(self) -> dict[int, Window] | None:
        user = self._native.user
        result: dict[int, Window] = {}

        def visit(handle: int, _param: int) -> bool:
            try:
                if (
                    not user.IsWindowVisible(handle)
                    or user.IsIconic(handle)
                    or not self._native.is_zoom(handle)
                ):
                    return True
                rect, pid = wt.RECT(), wt.DWORD()
                name = ctypes.create_unicode_buffer(256)
                if (
                    not user.GetWindowThreadProcessId(handle, ctypes.byref(pid))
                    or not user.GetWindowRect(handle, ctypes.byref(rect))
                    or not user.GetClassNameW(handle, name, len(name))
                ):
                    return False
                result[handle] = Window(
                    handle,
                    pid.value,
                    rect.left,
                    rect.top,
                    rect.right - rect.left,
                    rect.bottom - rect.top,
                    name.value,
                )
                return True
            except (OSError, ValueError, ctypes.ArgumentError):
                return False

        return result if user.EnumWindows(self._native.callback_type(visit), 0) else None

    def owns(self, window: Window, point: Point) -> bool:
        user = self._native.user
        recipient = user.WindowFromPoint(WinPoint(*point))
        return bool(recipient and user.GetAncestor(recipient, 2) == window.handle)  # GA_ROOT

    def _send(self, events: list[Input]) -> int:
        batch = (Input * len(events))(*events)
        return int(self._native.user.SendInput(len(batch), batch, ctypes.sizeof(Input)))

    def send(self, chord: Chord, cancelled: Cancelled = never_cancelled) -> bool:
        if not accepts(chord):
            return False
        vk = _VK_NAMES.get(chord.name)
        if vk is None:
            if chord.key.isascii() and chord.key.isalnum():
                vk = ord(chord.key.upper())
            else:
                scan = self._native.user.VkKeyScanW(chord.key)
                if scan == -1:
                    return False
                vk = scan & 0xFF
        keys = [_WIN_MODIFIERS[m] for m in chord.modifiers] + [vk]
        down = [Input(kind=1, key=KeyInput(vk=k)) for k in keys]
        up = [Input(kind=1, key=KeyInput(vk=k, flags=2)) for k in reversed(keys)]
        if cancelled():
            return False
        sent = self._send(down + up)
        if 0 < sent < 2 * len(keys):
            # Release only keys that were pressed but never released.
            held = min(sent, 2 * len(keys) - sent)
            self._send(up[-held:])
        return sent == 2 * len(keys)

    def double_click(self, point: Point, cancelled: Cancelled = never_cancelled) -> bool:
        user = self._native.user
        left, top, width, height = (user.GetSystemMetrics(i) for i in range(76, 80))
        x, y = point[0] - left, point[1] - top
        if width <= 1 or height <= 1 or not (0 <= x < width and 0 <= y < height):
            return False
        saved = self.cursor()
        if saved is None or cancelled():
            return False
        # Aim at the centre of each physical pixel on the 16-bit absolute input grid.
        move = MouseInput(dx=((2 * x + 1) * 32768) // width, dy=((2 * y + 1) * 32768) // height, flags=0xC001)
        events = [
            Input(kind=0, mouse=move),
            Input(kind=0, mouse=MouseInput(flags=2)),
            Input(kind=0, mouse=MouseInput(flags=4)),
        ]
        try:
            for i in range(2):
                if i:
                    time.sleep(CLICK_INTERVAL_MS / 1000)
                sent = self._send(events)
                if sent != len(events):
                    if sent == 2:
                        self._send(events[-1:])
                    return False
            return True
        finally:
            user.SetPhysicalCursorPos(*saved)
