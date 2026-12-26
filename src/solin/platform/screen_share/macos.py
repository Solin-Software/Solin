"""Quartz window enumeration and mouse events, with Accessibility hit testing."""

import ctypes
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from functools import cache
from importlib import import_module

from ._contract import CLICK_INTERVAL_MS, Cancelled, Chord, Point, Window, never_cancelled

# Qt PortableText on Apple platforms represents Command as Ctrl and Control as Meta.
_MAC_MODIFIERS = {
    "shift": "shift down",
    "ctrl": "command down",
    "alt": "option down",
    "meta": "control down",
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
    "del": 51,
}


def command(chord: Chord) -> str | None:
    code = _MAC_KEY_CODES.get(chord.name)
    if code is not None:
        action = f"key code {code}"
    elif chord.name == "plus":
        action = 'keystroke "+"'
    elif len(chord.key) == 1:
        escaped = chord.key.lower().replace("\\", "\\\\").replace('"', '\\"')
        action = f'keystroke "{escaped}"'
    else:
        return None
    modifiers = ", ".join(_MAC_MODIFIERS[m] for m in chord.modifiers)
    using = " using {" + modifiers + "}" if modifiers else ""
    return f'tell application "System Events" to {action}{using}'


@cache
def _accessibility() -> ctypes.CDLL:
    services = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
    pointer = ctypes.c_void_p
    services.AXIsProcessTrusted.argtypes = []
    services.AXIsProcessTrusted.restype = ctypes.c_bool
    services.AXUIElementCreateSystemWide.argtypes = []
    services.AXUIElementCreateSystemWide.restype = pointer
    services.AXUIElementCopyElementAtPosition.argtypes = [
        pointer,
        ctypes.c_float,
        ctypes.c_float,
        ctypes.POINTER(pointer),
    ]
    services.AXUIElementCopyElementAtPosition.restype = ctypes.c_int32
    services.AXUIElementGetPid.argtypes = [pointer, ctypes.POINTER(ctypes.c_int32)]
    services.AXUIElementGetPid.restype = ctypes.c_int32
    services.CFRelease.argtypes = [pointer]
    services.CFRelease.restype = None
    return services


def trusted() -> bool:
    return bool(_accessibility().AXIsProcessTrusted())


def _recipient(point: Point) -> int | None:
    ax = _accessibility()
    if not trusted():
        return None
    system = ax.AXUIElementCreateSystemWide()
    if not system:
        return None
    element = ctypes.c_void_p()
    pid = ctypes.c_int32()
    try:
        if ax.AXUIElementCopyElementAtPosition(system, *point, ctypes.byref(element)) or not element.value:
            # A surface may still be appearing. No hit is distinct from unavailable AX.
            return 0
        if ax.AXUIElementGetPid(element, ctypes.byref(pid)) or pid.value <= 0:
            return 0
        return pid.value
    finally:
        if element.value:
            ax.CFRelease(element.value)
        ax.CFRelease(system)


class MacOS:
    def __init__(self) -> None:
        self._quartz = import_module("Quartz")

    @contextmanager
    def session(self) -> Iterator[None]:
        if not trusted():
            raise PermissionError("macOS Accessibility permission required")
        yield

    def cursor(self) -> Point | None:
        quartz = self._quartz
        event = quartz.CGEventCreate(None)
        if not event:
            return None
        x, y = quartz.CGEventGetLocation(event)
        return round(x), round(y)

    def windows(self) -> dict[int, Window] | None:
        quartz = self._quartz
        records = quartz.CGWindowListCopyWindowInfo(
            quartz.kCGWindowListOptionOnScreenOnly | quartz.kCGWindowListExcludeDesktopElements,
            quartz.kCGNullWindowID,
        )
        if records is None:
            return None
        windows: dict[int, Window] = {}
        for record in records:
            owner = str(record.get("kCGWindowOwnerName") or "").strip().casefold()
            if owner not in {"zoom.us", "zoom", "zoom workplace"}:
                continue
            bounds = record["kCGWindowBounds"]
            handle = int(record["kCGWindowNumber"])
            pid = int(record["kCGWindowOwnerPID"])
            if handle <= 0 or pid <= 0:
                return None
            windows[handle] = Window(
                handle, pid, int(bounds["X"]), int(bounds["Y"]), int(bounds["Width"]), int(bounds["Height"])
            )
        return windows

    def owns(self, window: Window, point: Point) -> bool | None:
        pid = _recipient(point)
        return pid == window.pid if pid is not None else None

    def send(self, chord: Chord, cancelled: Cancelled = never_cancelled) -> bool:
        script = command(chord)
        if not script or not trusted() or cancelled():
            return False
        result = subprocess.run(
            ["/usr/bin/osascript", "-e", script],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=1.0,
            check=False,
        )
        return result.returncode == 0

    def _post(self, kind: int, point: Point, state: int = 0) -> bool:
        quartz = self._quartz
        # PyObjC owns these event references. Only raw AX references need CFRelease.
        event = quartz.CGEventCreateMouseEvent(None, kind, point, quartz.kCGMouseButtonLeft)
        if not event:
            return False
        if state:
            quartz.CGEventSetIntegerValueField(event, quartz.kCGMouseEventClickState, state)
        quartz.CGEventPost(quartz.kCGHIDEventTap, event)
        return True

    def double_click(self, point: Point, cancelled: Cancelled = never_cancelled) -> bool:
        saved = self.cursor()
        if saved is None or not trusted() or cancelled():
            return False
        quartz = self._quartz
        try:
            if not self._post(quartz.kCGEventMouseMoved, point) or cancelled():
                return False
            for state in (1, 2):
                if state == 2:
                    time.sleep(CLICK_INTERVAL_MS / 1000)
                try:
                    down = self._post(quartz.kCGEventLeftMouseDown, point, state)
                    if down:
                        time.sleep(0.03)
                finally:
                    up = self._post(quartz.kCGEventLeftMouseUp, point, state)
                if not down or not up:
                    return False
            return True
        finally:
            self._post(quartz.kCGEventMouseMoved, saved)
