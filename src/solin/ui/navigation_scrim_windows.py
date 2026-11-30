"""Raster-backed workspace scrim for the native Windows navigation drawer."""

from __future__ import annotations

import sys
from collections.abc import Callable
from ctypes import POINTER, byref
from ctypes.wintypes import BOOL, HWND, POINT

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import (
    QColor,
    QHideEvent,
    QMouseEvent,
    QPaintEvent,
    QPainter,
    QRasterWindow,
    QResizeEvent,
    QSurfaceFormat,
    QWheelEvent,
)


# Win32 excludes zero-alpha pixels of a layered window from hit testing.
_MIN_INPUT_ALPHA = 1


class WindowsNavigationScrim(QRasterWindow):
    """Composite over native content and consume the click that dismisses the drawer."""

    dismissed = Signal()
    _client_to_screen: Callable[..., int]
    _window_from_point: Callable[[POINT], int | None]

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise OSError("The native navigation backdrop requires Windows")
        from ctypes import WinDLL

        super().__init__()
        surface = QSurfaceFormat()
        surface.setAlphaBufferSize(8)
        self.setFormat(surface)
        self.setFlags(Qt.WindowType.SubWindow | Qt.WindowType.WindowDoesNotAcceptFocus)
        self._alpha = _MIN_INPUT_ALPHA
        self._pressed_button = Qt.MouseButton.NoButton

        user32 = WinDLL("user32")
        client_to_screen = user32.ClientToScreen
        client_to_screen.argtypes = [HWND, POINTER(POINT)]
        client_to_screen.restype = BOOL
        self._client_to_screen = client_to_screen
        window_from_point = user32.WindowFromPoint
        window_from_point.argtypes = [POINT]
        window_from_point.restype = HWND
        self._window_from_point = window_from_point

    def set_opacity(self, opacity: float) -> None:
        alpha = max(_MIN_INPUT_ALPHA, round(opacity * 255))
        if alpha != self._alpha:
            self._alpha = alpha
            self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        painter.fillRect(event.rect(), QColor(0, 0, 0, self._alpha))

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        # Commit the new layered bitmap even when the scrim opacity is unchanged.
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self._pressed_button = event.button()
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        event.accept()
        if event.button() != self._pressed_button:
            return
        self._pressed_button = Qt.MouseButton.NoButton
        scale = self.devicePixelRatio()
        position = event.position()
        point = POINT(round(position.x() * scale), round(position.y() * scale))
        handle = int(self.winId())
        if self._client_to_screen(handle, byref(point)) and self._window_from_point(point) == handle:
            self.dismissed.emit()

    def hideEvent(self, event: QHideEvent) -> None:
        self._pressed_button = Qt.MouseButton.NoButton
        super().hideEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        event.accept()
