"""Qt window controls backed by the Windows non-client frame and system menu."""

from __future__ import annotations

from collections.abc import Callable
import ctypes
from ctypes import wintypes as wt
import logging
import math
import sys
from typing import TYPE_CHECKING

from PySide6.QtCore import QMargins, QPoint, QPointF, QRectF, QTimer, Qt
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPainterPath, QPainterPathStroker, QPen
from PySide6.QtWidgets import (
    QMainWindow, QSizePolicy, QToolButton, QWidget,
)
from shiboken6 import isValid

from solin.styles.theme import PALETTE

from .titlebar import TITLEBAR_BUTTON_WIDTH

if TYPE_CHECKING:
    from solin.ui.titlebar import _QtTitleBar

_LOG = logging.getLogger(__name__)
_SNAP_LAYOUTS_BUILD = 22000

_WM_SIZE = 0x0005
_WM_ACTIVATE = 0x0006
_WM_SHOWWINDOW = 0x0018
_WM_CANCELMODE = 0x001F
_WM_STYLECHANGED = 0x007D
_WM_NCDESTROY = 0x0082
_WM_NCCALCSIZE = 0x0083
_WM_NCHITTEST = 0x0084
_WM_NCMOUSEMOVE = 0x00A0
_WM_NCLBUTTONDOWN = 0x00A1
_WM_NCLBUTTONUP = 0x00A2
_WM_NCLBUTTONDBLCLK = 0x00A3
_WM_NCRBUTTONUP = 0x00A5
_WM_SYSCOMMAND = 0x0112
_WM_MOUSEMOVE = 0x0200
_WM_LBUTTONUP = 0x0202
_WM_CAPTURECHANGED = 0x0215
_WM_NCMOUSELEAVE = 0x02A2
_WM_DPICHANGED = 0x02E0

_HTCLIENT = 1
_HTCAPTION = 2
_HTMAXBUTTON = 9
_HTTOP = 12
_HTCLOSE = 20
_SC_SIZE = 0xF000
_SC_MOVE = 0xF010
_SC_MINIMIZE = 0xF020
_SC_MAXIMIZE = 0xF030
_SC_RESTORE = 0xF120
_GWL_STYLE = -16
_WS_CAPTION = 0x00C00000
_WS_SYSMENU = 0x00080000
_WS_THICKFRAME = 0x00040000
_WS_MAXIMIZEBOX = 0x00010000
_WS_MINIMIZEBOX = 0x00020000
_REQUIRED_STYLE = _WS_CAPTION | _WS_SYSMENU
_SWP_FRAME_ONLY = 0x0037  # FRAMECHANGED | NOACTIVATE | NOZORDER | NOMOVE | NOSIZE
_MONITOR_DEFAULTTONEAREST = 2
_TME_LEAVE = 0x02
_TME_NONCLIENT = 0x10
_TPM_RIGHTBUTTON = 0x0002
_TPM_RETURNCMD = 0x0100
_MF_ENABLED = 0
_MF_GRAYED = 1


def supports_integrated_title_bar() -> bool:
    return sys.platform == "win32" and QGuiApplication.platformName() == "windows"


class _MonitorInfo(ctypes.Structure):
    _fields_ = [
        ("size", wt.DWORD),
        ("monitor", wt.RECT),
        ("work", wt.RECT),
        ("flags", wt.DWORD),
    ]


class _TrackMouseEvent(ctypes.Structure):
    _fields_ = [
        ("size", wt.DWORD),
        ("flags", wt.DWORD),
        ("hwnd", wt.HWND),
        ("hover_time", wt.DWORD),
    ]


def _bind(dll, name, result_type, *argument_types):
    function = getattr(dll, name)
    function.restype = result_type
    function.argtypes = argument_types
    return function


def _load_user32():
    if sys.platform != "win32":
        raise OSError("The Windows frame APIs are unavailable.")
    return ctypes.WinDLL("user32", use_last_error=True)


def _message_position(packed: int) -> wt.POINT:
    return wt.POINT(ctypes.c_short(packed & 0xFFFF).value, ctypes.c_short(packed >> 16).value)


class _Win32:
    def __init__(self) -> None:
        user = _load_user32()
        rect = ctypes.POINTER(wt.RECT)
        point = ctypes.POINTER(wt.POINT)
        self.get_style = _bind(user, "GetWindowLongW", wt.LONG, wt.HWND, ctypes.c_int)
        self.is_visible = _bind(user, "IsWindowVisible", wt.BOOL, wt.HWND)
        self.is_iconic = _bind(user, "IsIconic", wt.BOOL, wt.HWND)
        self.is_zoomed = _bind(user, "IsZoomed", wt.BOOL, wt.HWND)
        self.window_rect = _bind(user, "GetWindowRect", wt.BOOL, wt.HWND, rect)
        self.client_rect = _bind(user, "GetClientRect", wt.BOOL, wt.HWND, rect)
        self.monitor_from_rect = _bind(user, "MonitorFromRect", wt.HMONITOR, rect, wt.DWORD)
        self.monitor_info = _bind(
            user, "GetMonitorInfoW", wt.BOOL, wt.HMONITOR, ctypes.POINTER(_MonitorInfo)
        )
        self.screen_to_client = _bind(user, "ScreenToClient", wt.BOOL, wt.HWND, point)
        self.default = _bind(
            user, "DefWindowProcW", ctypes.c_ssize_t, wt.HWND, wt.UINT,
            ctypes.c_size_t, ctypes.c_ssize_t,
        )
        self.set_position = _bind(
            user, "SetWindowPos", wt.BOOL, wt.HWND, wt.HWND,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT,
        )
        self.set_capture = _bind(user, "SetCapture", wt.HWND, wt.HWND)
        self.get_capture = _bind(user, "GetCapture", wt.HWND)
        self.release_capture = _bind(user, "ReleaseCapture", wt.BOOL)
        self.track_mouse = _bind(user, "TrackMouseEvent", wt.BOOL, ctypes.POINTER(_TrackMouseEvent))
        self.get_system_menu = _bind(user, "GetSystemMenu", wt.HMENU, wt.HWND, wt.BOOL)
        self.enable_menu_item = _bind(user, "EnableMenuItem", wt.BOOL, wt.HMENU, wt.UINT, wt.UINT)
        self.set_foreground = _bind(user, "SetForegroundWindow", wt.BOOL, wt.HWND)
        self.track_menu = _bind(
            user, "TrackPopupMenuEx", wt.BOOL, wt.HMENU, wt.UINT,
            ctypes.c_int, ctypes.c_int, wt.HWND, ctypes.c_void_p,
        )
        self.post_message = _bind(
            user, "PostMessageW", wt.BOOL, wt.HWND, wt.UINT, ctypes.c_size_t, ctypes.c_ssize_t
        )

    def recalculate_frame(self, hwnd: int) -> bool:
        return bool(self.set_position(hwnd, None, 0, 0, 0, 0, _SWP_FRAME_ONLY))

    def work_area_top(self, rect: wt.RECT) -> int | None:
        monitor = self.monitor_from_rect(ctypes.byref(rect), _MONITOR_DEFAULTTONEAREST)
        info = _MonitorInfo(size=ctypes.sizeof(_MonitorInfo))
        if monitor and self.monitor_info(monitor, ctypes.byref(info)):
            return info.work.top
        return None

    def track_caption_leave(self, hwnd: int) -> None:
        tracking = _TrackMouseEvent(
            size=ctypes.sizeof(_TrackMouseEvent), flags=_TME_NONCLIENT | _TME_LEAVE, hwnd=hwnd
        )
        self.track_mouse(ctypes.byref(tracking))

    def show_system_menu(self, hwnd: int, point: wt.POINT) -> None:
        menu = self.get_system_menu(hwnd, False)
        if not menu:
            return
        style = self.get_style(hwnd, _GWL_STYLE)
        iconic, zoomed = self.is_iconic(hwnd), self.is_zoomed(hwnd)
        normal = not (iconic or zoomed)
        # TrackPopupMenu displays the system menu copy without initializing the
        # state that DefWindowProc sets when opening its own caption menu.
        for command, enabled in (
            (_SC_RESTORE, not normal),
            (_SC_MOVE, normal),
            (_SC_SIZE, normal and bool(style & _WS_THICKFRAME)),
            (_SC_MINIMIZE, not iconic and bool(style & _WS_MINIMIZEBOX)),
            (_SC_MAXIMIZE, not zoomed and bool(style & _WS_MAXIMIZEBOX)),
        ):
            self.enable_menu_item(menu, command, _MF_ENABLED if enabled else _MF_GRAYED)
        self.set_foreground(hwnd)
        command = self.track_menu(
            menu, _TPM_RIGHTBUTTON | _TPM_RETURNCMD, point.x, point.y, hwnd, None
        )
        if command:
            self.post_message(hwnd, _WM_SYSCOMMAND, command, 0)


def _close_glyph_outline() -> QPainterPath:
    path = QPainterPath(QPointF(-4.5, -4.5))
    path.lineTo(4.5, 4.5)
    path.moveTo(-4.5, 4.5)
    path.lineTo(4.5, -4.5)
    # Fill the stroke outline so the rasterizer covers both diagonals evenly.
    return QPainterPathStroker().createStroke(path)


_CLOSE_GLYPH = _close_glyph_outline()


class _CaptionButton(QToolButton):
    def __init__(self, name: str, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName(f"titleBar{name}Button")
        self.setFixedWidth(TITLEBAR_BUTTON_WIDTH)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._glyph = name
        self._native_hovered = False

    def set_glyph(self, glyph: str) -> None:
        if self._glyph == glyph and self.accessibleName():
            return
        self._glyph = glyph
        self.refresh_language()
        self.update()

    def refresh_language(self) -> None:
        match self._glyph:
            case "Minimize":
                label = self.tr("Minimize")
            case "Maximize":
                label = self.tr("Maximize")
            case "Restore Down":
                label = self.tr("Restore Down")
            case _:
                label = self.tr("Close")
        self.setAccessibleName(label)

    def set_native_hovered(self, hovered: bool) -> None:
        if hovered == self._native_hovered:
            return
        self._native_hovered = hovered
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        enabled = self.isEnabled()
        hovered = enabled and (self.underMouse() or self._native_hovered)
        pressed = enabled and self.isDown()
        foreground = PALETTE.text_primary if enabled and self.window().isActiveWindow() else (
            PALETTE.text_secondary
        )
        if (hovered or pressed) and self._glyph == "Close":
            painter.fillRect(self.rect(), QColor("#a52217" if pressed else "#c42b1c"))
            foreground = "#ffffff"
        elif pressed or hovered:
            background = PALETTE.titlebar_pressed if pressed else PALETTE.titlebar_hover
            painter.fillRect(self.rect(), QColor(background))

        painter.translate(self.width() // 2, self.height() // 2)
        glyph_color = QColor(foreground)
        painter.setPen(QPen(glyph_color, 1))
        if self._glyph == "Minimize":
            painter.fillRect(QRectF(-5, -1, 10, 1), glyph_color)
        elif self._glyph == "Maximize":
            painter.drawRect(QRectF(-4.5, -4.5, 9, 9))
        elif self._glyph == "Restore Down":
            painter.drawRect(QRectF(-4.5, -1.5, 6, 6))
            painter.drawPolyline([
                QPointF(-1.5, -1.5), QPointF(-1.5, -4.5),
                QPointF(4.5, -4.5), QPointF(4.5, 1.5), QPointF(1.5, 1.5),
            ])
        else:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.fillPath(_CLOSE_GLYPH, glyph_color)


class WindowsTitleBar:
    """Draw controls in Qt and let Windows handle the frame and system gestures."""

    def __init__(
        self,
        window: QMainWindow,
        bar: _QtTitleBar,
        on_fallback: Callable[[], None],
    ) -> None:
        self._window = window
        self._bar = bar
        self._on_fallback = on_fallback
        self._api: _Win32 | None = None
        self._hwnd = 0
        self._frame_calculated = False
        self._resize_height = 0
        self._window_margins = window.contentsMargins()
        self._snap_layouts = sys.platform == "win32" and sys.getwindowsversion().build >= (
            _SNAP_LAYOUTS_BUILD
        )
        self._hovered_button: _CaptionButton | None = None
        self._pressed_button: _CaptionButton | None = None
        self._refresh = QTimer(bar)
        self._refresh.setSingleShot(True)
        self._refresh.timeout.connect(self._refresh_frame)

        self._minimize = _CaptionButton("Minimize", bar)
        self._maximize = _CaptionButton("Maximize", bar)
        self._close = _CaptionButton("Close", bar)
        self._buttons = (self._minimize, self._maximize, self._close)
        self._non_client_buttons = {_HTCLOSE: self._close}
        if self._snap_layouts:
            self._non_client_buttons[_HTMAXBUTTON] = self._maximize
        self._minimize.clicked.connect(window.showMinimized)
        self._maximize.clicked.connect(self._toggle_maximized)
        self._close.clicked.connect(window.close)
        for button in self._buttons:
            bar.row.addWidget(button)
        self.refresh_language()

    def install(self) -> bool:
        if not supports_integrated_title_bar():
            self._remove_controls()
            return False
        try:
            api = _Win32()
        except (AttributeError, OSError) as exc:
            _LOG.debug("Windows title bar APIs unavailable: %s", exc)
            self._remove_controls()
            return False

        hwnd = int(self._window.winId())
        if api.get_style(hwnd, _GWL_STYLE) & _REQUIRED_STYLE != _REQUIRED_STYLE:
            self._remove_controls()
            return False

        self._hwnd = hwnd
        self._api = api
        if not api.recalculate_frame(hwnd) or not self._frame_calculated:
            self._restore_standard_frame()
            return False
        self._bar.set_integrated(True)
        self._window.setMenuWidget(self._bar)
        self._refresh_frame()
        return True

    def _toggle_maximized(self) -> None:
        if self._window.isMaximized():
            self._window.showNormal()
        else:
            self._window.showMaximized()

    def refresh_language(self) -> None:
        for button in self._buttons:
            button.refresh_language()

    def apply_theme(self) -> None:
        for button in self._buttons:
            button.update()

    def native_window_changed(self, handle: int) -> None:
        if handle and handle != self._hwnd and isValid(self._refresh):
            # Run once Qt has finished creating the replacement HWND.
            self._refresh.start()

    def native_event(self, message: int) -> tuple[bool, int]:
        if self._api is None or not message:
            return False, 0
        msg = wt.MSG.from_address(message)
        if msg.hWnd != self._hwnd:
            return False, 0

        if msg.message == _WM_NCDESTROY:
            self._api = None
            self._hwnd = 0
            return False, 0
        if msg.message in (_WM_SIZE, _WM_ACTIVATE, _WM_SHOWWINDOW, _WM_STYLECHANGED, _WM_DPICHANGED):
            if isValid(self._refresh):
                self._refresh.start()
            return False, 0
        if msg.message == _WM_NCCALCSIZE and msg.lParam and self._has_caption():
            self._calculate_client_rect(msg)
            return True, 0
        if msg.message == _WM_NCHITTEST and self._has_caption():
            return self._hit_test(msg)
        if msg.message == _WM_NCRBUTTONUP:
            if msg.wParam != _HTCAPTION:
                return False, 0
            # Qt translates WM_CONTEXTMENU into a widget event. Route caption
            # clicks directly to the Windows system menu.
            self._api.show_system_menu(self._hwnd, _message_position(msg.lParam))
            return True, 0
        if isValid(self._bar):
            return self._caption_mouse_event(msg), 0
        return False, 0

    def _has_caption(self) -> bool:
        assert self._api is not None
        return self._api.get_style(self._hwnd, _GWL_STYLE) & _REQUIRED_STYLE == _REQUIRED_STYLE

    def _calculate_client_rect(self, msg: wt.MSG) -> None:
        assert self._api is not None
        # Both NCCALCSIZE forms start with the proposed RECT. Keep the native
        # side and bottom frame; use the title area for the Qt title bar.
        rect = wt.RECT.from_address(msg.lParam)
        outer_top, outer_bottom = rect.top, rect.bottom
        self._api.default(msg.hWnd, msg.message, msg.wParam, msg.lParam)
        self._resize_height = max(0, outer_bottom - rect.bottom)
        rect.top = outer_top
        self._frame_calculated = True

    def _client_position(self, packed: int, *, screen: bool) -> wt.POINT | None:
        assert self._api is not None
        point = _message_position(packed)
        if screen and not self._api.screen_to_client(self._hwnd, ctypes.byref(point)):
            return None
        return point

    def _window_position(self, point: wt.POINT) -> QPoint:
        assert self._api is not None
        scale = self._window.devicePixelRatioF()
        x = math.floor(point.x / scale)
        width = self._window.width()
        # A native client pixel can lie past the rounded Qt width at high DPI.
        if x >= width:
            rect = wt.RECT()
            if self._api.client_rect(self._hwnd, ctypes.byref(rect)) and point.x < rect.right:
                x = width - 1
        return QPoint(x, math.floor(point.y / scale))

    def _inside(self, widget: QWidget, pos: QPoint) -> bool:
        return widget.isVisible() and widget.rect().contains(widget.mapFrom(self._window, pos))

    def _hit_test(self, msg: wt.MSG) -> tuple[bool, int]:
        assert self._api is not None
        default_hit = self._api.default(msg.hWnd, msg.message, msg.wParam, msg.lParam)
        if default_hit != _HTCLIENT:
            return True, default_hit
        point = self._client_position(msg.lParam, screen=True)
        if point is None:
            return False, 0
        if 0 <= point.y < self._resize_height and not self._api.is_zoomed(self._hwnd):
            return True, _HTTOP
        pos = self._window_position(point)
        if not isValid(self._bar) or not self._inside(self._bar, pos):
            return False, 0
        if self._inside(self._maximize, pos):
            # Windows 11 uses this result to show its own Snap Layouts flyout.
            return True, _HTMAXBUTTON if self._snap_layouts and self._maximize.isEnabled() else (
                _HTCLIENT
            )
        if self._inside(self._close, pos):
            return True, _HTCLOSE
        if self._inside(self._minimize, pos) or (
            self._bar.back_button.isEnabled() and self._inside(self._bar.back_button, pos)
        ):
            return True, _HTCLIENT
        return True, _HTCAPTION

    def _set_caption_hovered(self, button: _CaptionButton | None) -> None:
        assert self._api is not None
        if self._hovered_button is button:
            return
        if self._hovered_button is not None:
            self._hovered_button.set_native_hovered(False)
        self._hovered_button = button
        if button is not None:
            button.set_native_hovered(True)
            self._api.track_caption_leave(self._hwnd)

    def _end_caption_press(self, *, clicked: bool = False) -> None:
        assert self._api is not None
        button = self._pressed_button
        assert button is not None
        self._pressed_button = None
        button.setDown(False)
        self._set_caption_hovered(None)
        if self._api.get_capture() == self._hwnd:
            self._api.release_capture()
        if clicked:
            button.click()

    def _caption_mouse_event(self, msg: wt.MSG) -> bool:
        assert self._api is not None
        message = msg.message
        target = self._non_client_buttons.get(msg.wParam)
        if message == _WM_NCMOUSEMOVE:
            self._set_caption_hovered(target)
        elif message == _WM_NCMOUSELEAVE:
            self._set_caption_hovered(None)
        elif message in (_WM_NCLBUTTONDOWN, _WM_NCLBUTTONDBLCLK) and target is not None:
            if target.isEnabled() and target.isVisible():
                self._api.set_capture(self._hwnd)
                if self._api.get_capture() == self._hwnd:
                    self._pressed_button = target
                    target.setDown(True)
                    self._set_caption_hovered(None)
            return True
        elif self._pressed_button is not None:
            if message in (_WM_CANCELMODE, _WM_CAPTURECHANGED):
                self._end_caption_press()
            elif message in (_WM_MOUSEMOVE, _WM_LBUTTONUP, _WM_NCLBUTTONUP):
                point = self._client_position(msg.lParam, screen=message == _WM_NCLBUTTONUP)
                inside = point is not None and self._inside(
                    self._pressed_button, self._window_position(point)
                )
                if message == _WM_MOUSEMOVE:
                    self._pressed_button.setDown(inside)
                else:
                    self._end_caption_press(clicked=inside)
                return True
        return False

    def _refresh_frame(self) -> None:
        handle = int(self._window.internalWinId())
        if not handle:
            return
        if handle != self._hwnd:
            self._api = None
            self._hwnd = 0
            self._remove_controls()
            self._on_fallback()
            return
        assert self._api is not None
        style = self._api.get_style(handle, _GWL_STYLE)
        has_caption = style & _REQUIRED_STYLE == _REQUIRED_STYLE
        self._bar.setVisible(has_caption)
        zoomed = bool(self._api.is_zoomed(handle))
        maximized = zoomed or (not self._api.is_visible(handle) and self._window.isMaximized())
        inset = self._maximized_top_inset(zoomed) if has_caption and maximized else 0
        self._set_top_inset(inset)
        self._minimize.setEnabled(bool(style & _WS_MINIMIZEBOX))
        self._maximize.setEnabled(bool(style & _WS_MAXIMIZEBOX))
        self._maximize.set_glyph("Restore Down" if maximized else "Maximize")
        self.apply_theme()

    def _maximized_top_inset(self, zoomed: bool) -> int:
        assert self._api is not None
        inset = self._resize_height
        outer = wt.RECT()
        if zoomed and self._api.window_rect(self._hwnd, ctypes.byref(outer)):
            work_top = self._api.work_area_top(outer)
            if work_top is not None:
                inset = max(0, work_top - outer.top)
        # Keep the client origin stable for Qt geometry restoration. Only move
        # the layout down when the maximized frame extends above the work area.
        # Round toward the offscreen frame so the first visible pixel is
        # covered at fractional scale factors.
        return math.floor(inset / self._window.devicePixelRatioF())

    def _set_top_inset(self, inset: int) -> None:
        margins = self._window_margins + QMargins(0, inset, 0, 0)
        if self._window.contentsMargins() != margins:
            self._window.setContentsMargins(margins)

    def _restore_standard_frame(self) -> None:
        assert self._api is not None
        api, hwnd = self._api, self._hwnd
        self._api = None
        self._hwnd = 0
        self._remove_controls()
        if not api.recalculate_frame(hwnd):
            error = ctypes.get_last_error() if sys.platform == "win32" else 0
            _LOG.warning("Could not restore the Windows frame (Win32 error %d)", error)

    def _remove_controls(self) -> None:
        self._refresh.stop()
        self._refresh.deleteLater()
        self._set_top_inset(0)
        for button in self._buttons:
            button.hide()
            self._bar.row.removeWidget(button)
            button.deleteLater()
