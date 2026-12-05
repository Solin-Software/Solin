"""Direct game-controller input without a key-mapper app.

Windows exposes every HID game controller (including generic USB pads that
are not Xbox/XInput devices) through the WinMM joystick API. Reading it needs
no window focus, so buttons work while another app is in front.
"""

from __future__ import annotations

import ctypes
import logging
import sys
from ctypes import wintypes

from PySide6.QtCore import QObject, QTimer, Signal

from solin.core.integrations.automation.control_shortcuts import (
    gamepad_button_trigger,
    gamepad_direction_trigger,
)

log = logging.getLogger(__name__)

_MAX_DEVICES = 16
_JOY_RETURNALL = 0xFF
_JOYERR_NOERROR = 0
_POV_CENTERED = 0xFFFF
_JOYCAPS_HASPOV = 0x0010


class _JOYINFOEX(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("dwXpos", wintypes.DWORD),
        ("dwYpos", wintypes.DWORD),
        ("dwZpos", wintypes.DWORD),
        ("dwRpos", wintypes.DWORD),
        ("dwUpos", wintypes.DWORD),
        ("dwVpos", wintypes.DWORD),
        ("dwButtons", wintypes.DWORD),
        ("dwButtonNumber", wintypes.DWORD),
        ("dwPOV", wintypes.DWORD),
        ("dwReserved1", wintypes.DWORD),
        ("dwReserved2", wintypes.DWORD),
    ]


class _JOYCAPSW(ctypes.Structure):
    _fields_ = [
        ("wMid", wintypes.WORD),
        ("wPid", wintypes.WORD),
        ("szPname", wintypes.WCHAR * 32),
        ("wXmin", wintypes.UINT),
        ("wXmax", wintypes.UINT),
        ("wYmin", wintypes.UINT),
        ("wYmax", wintypes.UINT),
        ("wZmin", wintypes.UINT),
        ("wZmax", wintypes.UINT),
        ("wNumButtons", wintypes.UINT),
        ("wPeriodMin", wintypes.UINT),
        ("wPeriodMax", wintypes.UINT),
        ("wRmin", wintypes.UINT),
        ("wRmax", wintypes.UINT),
        ("wUmin", wintypes.UINT),
        ("wUmax", wintypes.UINT),
        ("wVmin", wintypes.UINT),
        ("wVmax", wintypes.UINT),
        ("wCaps", wintypes.UINT),
        ("wMaxAxes", wintypes.UINT),
        ("wNumAxes", wintypes.UINT),
        ("wMaxButtons", wintypes.UINT),
        ("szRegKey", wintypes.WCHAR * 32),
        ("szOEMVxD", wintypes.WCHAR * 260),
    ]


def _axis_direction(value: int, low: int, high: int) -> int:
    """-1, 0 or 1; the outer quarters of the axis range count as pressed."""
    span = max(1, high - low)
    if value < low + span // 4:
        return -1
    if value > high - span // 4:
        return 1
    return 0


def pressed_triggers(
    buttons: int,
    x: int,
    y: int,
    pov: int,
    *,
    x_range: tuple[int, int] = (0, 65535),
    y_range: tuple[int, int] = (0, 65535),
    has_pov: bool = True,
) -> frozenset[str]:
    """Every controller trigger held in one joystick reading."""
    held = {gamepad_button_trigger(index + 1) for index in range(32) if buttons & (1 << index)}
    horizontal = _axis_direction(x, *x_range)
    vertical = _axis_direction(y, *y_range)
    if horizontal:
        held.add(gamepad_direction_trigger("left" if horizontal < 0 else "right"))
    if vertical:
        held.add(gamepad_direction_trigger("up" if vertical < 0 else "down"))
    if not has_pov:
        return frozenset(held)
    if pov != _POV_CENTERED:
        angle = pov % 36000
        if angle >= 31500 or angle <= 4500:
            held.add(gamepad_direction_trigger("up"))
        if 4500 <= angle <= 13500:
            held.add(gamepad_direction_trigger("right"))
        if 13500 <= angle <= 22500:
            held.add(gamepad_direction_trigger("down"))
        if 22500 <= angle <= 31500:
            held.add(gamepad_direction_trigger("left"))
    return frozenset(held)


class WindowsGamepadReader(QObject):
    """Polls connected controllers and emits a trigger once per press."""

    pressed = Signal(str)
    devices_changed = Signal(int)

    def __init__(self, parent: QObject | None = None, *, poll_ms: int = 16, scan_ms: int = 2000):
        super().__init__(parent)
        self._winmm = ctypes.WinDLL("winmm")
        self._winmm.joyGetPosEx.argtypes = (wintypes.UINT, ctypes.POINTER(_JOYINFOEX))
        self._winmm.joyGetPosEx.restype = wintypes.UINT
        self._winmm.joyGetDevCapsW.argtypes = (
            ctypes.c_size_t, ctypes.POINTER(_JOYCAPSW), wintypes.UINT,
        )
        self._winmm.joyGetDevCapsW.restype = wintypes.UINT
        self._caps: dict[int, tuple[tuple[int, int], tuple[int, int], bool]] = {}
        self._info = _JOYINFOEX()
        self._info.dwSize = ctypes.sizeof(_JOYINFOEX)
        self._info.dwFlags = _JOY_RETURNALL
        self._held: dict[int, frozenset[str]] = {}
        self._poll = QTimer(self)
        self._poll.setInterval(poll_ms)
        self._poll.timeout.connect(self._read_all)
        self._scan = QTimer(self)
        self._scan.setInterval(scan_ms)
        self._scan.timeout.connect(self._rescan)

    @property
    def device_count(self) -> int:
        return len(self._held)

    def start(self) -> None:
        self._rescan()
        self._scan.start()

    def stop(self) -> None:
        self._poll.stop()
        self._scan.stop()
        self._held.clear()

    def _read(self, device: int) -> frozenset[str] | None:
        if self._winmm.joyGetPosEx(device, ctypes.byref(self._info)) != _JOYERR_NOERROR:
            return None
        caps = self._caps.get(device)
        if caps is None:
            caps = self._read_caps(device)
            self._caps[device] = caps
        x_range, y_range, has_pov = caps
        info = self._info
        return pressed_triggers(
            info.dwButtons, info.dwXpos, info.dwYpos, info.dwPOV,
            x_range=x_range, y_range=y_range, has_pov=has_pov,
        )

    def _read_caps(self, device: int) -> tuple[tuple[int, int], tuple[int, int], bool]:
        caps = _JOYCAPSW()
        if self._winmm.joyGetDevCapsW(device, ctypes.byref(caps), ctypes.sizeof(caps)) != 0:
            return (0, 65535), (0, 65535), False
        log.info("Game controller %d: %s, %d buttons", device, caps.szPname, caps.wNumButtons)
        return (
            (caps.wXmin, caps.wXmax),
            (caps.wYmin, caps.wYmax),
            bool(caps.wCaps & _JOYCAPS_HASPOV),
        )

    def _rescan(self) -> None:
        before = set(self._held)
        for device in range(_MAX_DEVICES):
            if device in self._held:
                continue
            state = self._read(device)
            if state is not None:
                # Buttons already held at connect time do not count as presses.
                self._held[device] = state
        if set(self._held) != before:
            log.info("Game controllers connected: %d", len(self._held))
            self.devices_changed.emit(len(self._held))
        if self._held and not self._poll.isActive():
            self._poll.start()

    def _read_all(self) -> None:
        for device, previous in list(self._held.items()):
            state = self._read(device)
            if state is None:
                del self._held[device]
                self._caps.pop(device, None)
                log.info("Game controller disconnected: %d", device)
                self.devices_changed.emit(len(self._held))
                continue
            self._held[device] = state
            for trigger in sorted(state - previous):
                self.pressed.emit(trigger)
        if not self._held:
            self._poll.stop()


def create_gamepad_reader(parent: QObject | None = None) -> QObject | None:
    if sys.platform != "win32":
        return None
    try:
        return WindowsGamepadReader(parent)
    except OSError:
        log.warning("Game controller input is unavailable", exc_info=True)
        return None


__all__ = ["WindowsGamepadReader", "create_gamepad_reader", "pressed_triggers"]
