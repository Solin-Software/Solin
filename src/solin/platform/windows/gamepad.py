"""Demand-driven WinMM input for generic USB controllers as well as gamepads."""

import ctypes
import logging
import sys
from ctypes import wintypes
from threading import Condition
from time import monotonic

from PySide6.QtCore import QObject, QThread, Signal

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
    span = high - low
    if span <= 0:
        return 0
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
    held = {f"gamepad:button:{index + 1}" for index in range(32) if buttons & (1 << index)}
    horizontal = _axis_direction(x, *x_range)
    vertical = _axis_direction(y, *y_range)
    if horizontal:
        held.add("gamepad:left" if horizontal < 0 else "gamepad:right")
    if vertical:
        held.add("gamepad:up" if vertical < 0 else "gamepad:down")
    if not has_pov:
        return frozenset(held)
    if pov != _POV_CENTERED:
        angle = pov % 36000
        if angle >= 31500 or angle <= 4500:
            held.add("gamepad:up")
        if 4500 <= angle <= 13500:
            held.add("gamepad:right")
        if 13500 <= angle <= 22500:
            held.add("gamepad:down")
        if 22500 <= angle <= 31500:
            held.add("gamepad:left")
    return frozenset(held)


class _Reader:
    def __init__(self, winmm: ctypes.CDLL) -> None:
        self._winmm = winmm
        self._winmm.joyGetPosEx.argtypes = (wintypes.UINT, ctypes.POINTER(_JOYINFOEX))
        self._winmm.joyGetPosEx.restype = wintypes.UINT
        self._winmm.joyGetDevCapsW.argtypes = (
            ctypes.c_size_t,
            ctypes.POINTER(_JOYCAPSW),
            wintypes.UINT,
        )
        self._winmm.joyGetDevCapsW.restype = wintypes.UINT
        self._caps: dict[int, tuple[tuple[int, int], tuple[int, int], bool]] = {}
        self._info = _JOYINFOEX()
        self._info.dwSize = ctypes.sizeof(_JOYINFOEX)
        self._info.dwFlags = _JOY_RETURNALL
        self._held: dict[int, frozenset[str]] = {}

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
            info.dwButtons,
            info.dwXpos,
            info.dwYpos,
            info.dwPOV,
            x_range=x_range,
            y_range=y_range,
            has_pov=has_pov,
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

    def sample(self, *, discover: bool) -> list[str]:
        """Use the first sample on every connection as the baseline."""
        edges: list[str] = []
        for device in range(_MAX_DEVICES) if discover else tuple(self._held):
            previous = self._held.get(device)
            state = self._read(device)
            if state is None:
                self._held.pop(device, None)
                self._caps.pop(device, None)
            else:
                self._held[device] = state
                if previous is not None:
                    edges.extend(sorted(state - previous))
        return edges

    @property
    def connected(self) -> bool:
        return bool(self._held)

    def reset(self) -> None:
        self._held.clear()
        self._caps.clear()


class Gamepad(QThread):
    """Sleep between discovery scans when disconnected, indefinitely without demand."""

    pressed = Signal(int, str)

    def __init__(self, parent: QObject, reader: _Reader) -> None:
        super().__init__(parent)
        self._reader = reader
        self._changed = Condition()
        self._epoch: int | None = None
        self._closed = False

    def listen(self, epoch: int | None) -> None:
        with self._changed:
            self._epoch = epoch
            self._changed.notify()
        if epoch is not None and not self.isRunning():
            self.start()

    def shutdown(self) -> None:
        with self._changed:
            self._closed = True
            self._changed.notify()
        self.wait()

    def run(self) -> None:
        while True:
            with self._changed:
                self._changed.wait_for(lambda: self._closed or self._epoch is not None)
                if self._closed:
                    return
                epoch = self._epoch

            self._reader.reset()
            next_scan = 0.0
            while True:
                now = monotonic()
                discover = now >= next_scan
                if discover:
                    next_scan = now + 2.0
                for trigger in self._reader.sample(discover=discover):
                    self.pressed.emit(epoch, trigger)
                deadline = min(next_scan, now + 0.016) if self._reader.connected else next_scan
                with self._changed:
                    if self._changed.wait_for(
                        lambda current=epoch: self._closed or self._epoch != current, deadline - monotonic()
                    ):
                        break


def create_gamepad(parent: QObject) -> Gamepad | None:
    if sys.platform == "win32":
        try:
            return Gamepad(parent, _Reader(ctypes.WinDLL("winmm")))
        except OSError:
            log.warning("Game controller input is unavailable", exc_info=True)
    return None
