"""Integrate Qt Quick content with a standard resizable Win32 window."""

import ctypes as ct
import sys
from contextlib import ExitStack
from ctypes import wintypes as win

from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication
from PySide6.QtGui import QWindow

if sys.platform != "win32":
    raise ImportError("The Win32 window frame requires Windows")

SWP_NOMOVE, SWP_NOZORDER, SWP_NOACTIVATE, SWP_FRAMECHANGED = 2, 4, 16, 32
WM_NCCALCSIZE, WM_NCHITTEST, WM_NCMOUSEMOVE, WM_NCMOUSELEAVE = 0x83, 0x84, 0xA0, 0x2A2
WM_ACTIVATE, WM_MOUSEMOVE, WM_LBUTTONDOWN = 6, 0x200, 0x201
WM_NCLBUTTONDOWN, WM_NCLBUTTONDBLCLK = 0xA1, 0xA3
MK_LBUTTON = 1
HTCLIENT, HTCAPTION, HTMINBUTTON, HTMAXBUTTON, HTTOP, HTCLOSE = 1, 2, 8, 9, 12, 20
BUTTONS = (HTCLOSE, HTMAXBUTTON, HTMINBUTTON)
SM_CYSIZEFRAME, SM_CXPADDEDBORDER = 33, 92
TME_LEAVE, TME_NONCLIENT = 2, 16


class _TrackMouseEvent(ct.Structure):
    _fields_ = [("size", win.DWORD), ("flags", win.DWORD), ("hwnd", win.HWND), ("time", win.DWORD)]


_user = ct.WinDLL("user32", use_last_error=True)
_user.SetWindowPos.argtypes = (win.HWND, win.HWND, ct.c_int, ct.c_int, ct.c_int, ct.c_int, win.UINT)
_user.ScreenToClient.argtypes = (win.HWND, ct.POINTER(win.POINT))
_user.GetDpiForWindow.argtypes = (win.HWND,)
_user.IsZoomed.argtypes = (win.HWND,)
_user.GetClientRect.argtypes = (win.HWND, ct.POINTER(win.RECT))
_user.DefWindowProcW.argtypes = (win.HWND, win.UINT, win.WPARAM, win.LPARAM)
_user.DefWindowProcW.restype = win.LPARAM
_user.SendMessageW.argtypes = _user.DefWindowProcW.argtypes
_user.SendMessageW.restype = win.LPARAM
_user.TrackMouseEvent.argtypes = (ct.POINTER(_TrackMouseEvent),)
_dwm = ct.WinDLL("dwmapi")
_dwm.DwmDefWindowProc.argtypes = (*_user.DefWindowProcW.argtypes, ct.POINTER(win.LPARAM))


class CaptionFilter(QAbstractNativeEventFilter):
    def __init__(self, window: QWindow) -> None:
        super().__init__()
        self.window = window
        self.hwnd: int | None = None
        self._hovered = -1

    def _border(self) -> int:
        dpi = _user.GetDpiForWindow(self.hwnd)
        return sum(_user.GetSystemMetricsForDpi(i, dpi) for i in (SM_CYSIZEFRAME, SM_CXPADDEDBORDER))

    def attach(self, surface: ExitStack) -> bool:
        app = QCoreApplication.instance()
        if app is None:
            raise RuntimeError("The Qt application is unavailable")
        self.hwnd = self.window.winId()
        surface.callback(self._reset)
        # Preserve the requested client size while reclaiming the caption.
        rect = win.RECT()
        if not _user.GetClientRect(self.hwnd, ct.byref(rect)):
            raise ct.WinError(ct.get_last_error())
        border = self._border()
        flags = SWP_FRAMECHANGED | SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE
        app.installNativeEventFilter(self)
        surface.callback(app.removeNativeEventFilter, self)
        if not _user.SetWindowPos(
            self.hwnd, None, 0, 0, rect.right + 2 * border, rect.bottom + border, flags
        ):
            raise ct.WinError(ct.get_last_error())
        return True

    def _reset(self) -> None:
        self.hwnd = None
        self._hover(-1)

    def nativeEventFilter(self, event_type, message):
        if event_type != b"windows_generic_MSG":
            return False, 0
        msg = win.MSG.from_address(int(message))
        if msg.hWnd != self.hwnd:
            return False, 0

        if msg.message == WM_NCCALCSIZE and msg.wParam:
            # The first member of NCCALCSIZE_PARAMS is the proposed window rect.
            rect = win.RECT.from_address(msg.lParam)
            top = rect.top
            _user.DefWindowProcW(self.hwnd, msg.message, msg.wParam, msg.lParam)
            rect.top = top + (self._border() if _user.IsZoomed(self.hwnd) else 0)
            return True, 0

        if msg.message in (WM_NCLBUTTONDOWN, WM_NCLBUTTONDBLCLK) and msg.wParam in BUTTONS:
            # Keep non-client hit codes for Windows Snap. The visible Qt button
            # owns the press, pointer capture, cancellation and release.
            point = self._client_point(msg.lParam)
            if point is not None:
                coords = ((point.y & 0xFFFF) << 16) | (point.x & 0xFFFF)
                _user.SendMessageW(self.hwnd, WM_LBUTTONDOWN, MK_LBUTTON, coords)
                return True, 0

        if msg.message in (WM_NCMOUSEMOVE, WM_NCMOUSELEAVE, WM_MOUSEMOVE, WM_ACTIVATE):
            code = msg.wParam if msg.message == WM_NCMOUSEMOVE else None
            self._hover(BUTTONS.index(code) if code in BUTTONS else -1)

        if msg.message not in (WM_NCHITTEST, WM_NCMOUSELEAVE):
            return False, 0
        result = win.LPARAM()
        handled = _dwm.DwmDefWindowProc(self.hwnd, msg.message, msg.wParam, msg.lParam, ct.byref(result))
        if msg.message == WM_NCHITTEST:
            zone = self._hit_test(msg.lParam)
            if zone is not None:
                return True, zone
        return bool(handled), result.value

    def _hover(self, index: int) -> None:
        if index == self._hovered:
            return
        if self._hovered == -1:
            tracking = _TrackMouseEvent(ct.sizeof(_TrackMouseEvent), TME_NONCLIENT | TME_LEAVE, self.hwnd, 0)
            _user.TrackMouseEvent(ct.byref(tracking))
        self._hovered = index
        self.window.setProperty("captionHover", index)

    def _client_point(self, position: int) -> win.POINT | None:
        point = win.POINT(ct.c_short(position).value, ct.c_short(position >> 16).value)
        return point if _user.ScreenToClient(self.hwnd, ct.byref(point)) else None

    def _hit_test(self, position: int) -> int | None:
        point = self._client_point(position)
        if point is None:
            return None
        scale = self.window.devicePixelRatio()
        if not 0 <= point.y < self.window.property("captionHeight") * scale:
            return None
        rect = win.RECT()
        if not _user.GetClientRect(self.hwnd, ct.byref(rect)) or not 0 <= point.x < rect.right:
            return None

        button_width = self.window.property("captionButtonWidth") * scale
        index = int((rect.right - 1 - point.x) / button_width)
        if index < len(BUTTONS):
            return BUTTONS[index]
        if not _user.IsZoomed(self.hwnd) and point.y < self._border():
            return HTTOP
        if point.x < self.window.property("backExtent") * scale:
            return HTCLIENT
        return HTCAPTION
