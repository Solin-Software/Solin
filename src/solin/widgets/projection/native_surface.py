from __future__ import annotations

from collections.abc import Callable
import ctypes
import logging
import sys
import weakref

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QSize, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QGuiApplication, QMouseEvent
from PySide6.QtWidgets import QApplication, QWidget

from solin.core.scenes.engine import OutputWindowTarget, WindowOutputBus
from solin.core.scenes.model import BusId
from solin.styles.theme import PALETTE


_LOGGER = logging.getLogger(__name__)
_GWL_EXSTYLE = -20
_LWA_ALPHA = 0x00000002
_INPUT_PLANE_ALPHA = 1
_WS_EX_LAYERED = 0x00080000


def native_routing_supported() -> bool:
    """Direct displays use Windows or X11. Cocoa uses a shared surface endpoint."""
    return QGuiApplication.platformName() in ("windows", "xcb", "cocoa")


class _NativeVideoInputOverlay(QWidget):
    """App-process input plane placed above a cross-process video presenter."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._target_ref: weakref.ReferenceType[QWidget] | None = None
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DontCreateNativeAncestors, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        if sys.platform == "win32":
            # Qt's per-pixel translucent backing store uses
            # UpdateLayeredWindowIndirect, which cannot coexist with the
            # global alpha needed to keep a fully transparent HWND in Windows
            # hit testing.  This input-only child never paints; Win32 applies
            # its near-zero global alpha instead.
            self.setUpdatesEnabled(False)
        else:
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setStyleSheet("background: transparent;")
        self.hide()

    def set_target(self, target: QWidget | None) -> None:
        self._target_ref = weakref.ref(target) if target is not None else None
        self.setVisible(target is not None)

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        # QShowEvent is delivered before Qt has committed the child HWND.  Run
        # after the current event so winId() resolves to the final live handle.
        QTimer.singleShot(0, self, self._enable_native_hit_testing)

    def _enable_native_hit_testing(self) -> None:
        if sys.platform != "win32" or not self.isVisible():
            return
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        user32.SetWindowLongPtrW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_ssize_t,
        ]
        user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        user32.SetLayeredWindowAttributes.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_ubyte,
            ctypes.c_uint32,
        ]
        user32.SetLayeredWindowAttributes.restype = ctypes.c_int
        handle = ctypes.c_void_p(int(self.winId()))
        ctypes.set_last_error(0)
        extended_style = user32.GetWindowLongPtrW(handle, _GWL_EXSTYLE)
        if extended_style == 0 and ctypes.get_last_error() != 0:
            self._log_native_input_error()
            return
        if not extended_style & _WS_EX_LAYERED:
            user32.SetWindowLongPtrW(
                handle,
                _GWL_EXSTYLE,
                extended_style | _WS_EX_LAYERED,
            )
            updated_style = user32.GetWindowLongPtrW(handle, _GWL_EXSTYLE)
            if not updated_style & _WS_EX_LAYERED:
                self._log_native_input_error()
                return
        if not user32.SetLayeredWindowAttributes(
            handle,
            0,
            _INPUT_PLANE_ALPHA,
            _LWA_ALPHA,
        ):
            self._log_native_input_error()

    @staticmethod
    def _log_native_input_error() -> None:
        error_code = ctypes.get_last_error()
        _LOGGER.warning(
            "Could not enable native hit testing for the video input plane "
            "(Win32 error %d)",
            error_code,
        )

    def _forward(self, event: QMouseEvent) -> None:
        target = self._target_ref() if self._target_ref is not None else None
        if target is None:
            event.ignore()
            return
        global_position = event.globalPosition()
        target_position = QPointF(
            target.mapFromGlobal(global_position.toPoint())
        )
        forwarded = QMouseEvent(
            event.type(),
            target_position,
            global_position,
            event.button(),
            event.buttons(),
            event.modifiers(),
        )
        QApplication.sendEvent(target, forwarded)
        event.accept()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self._forward(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        self._forward(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._forward(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        self._forward(event)


class NativeVideoSurface(QWidget):
    """Stable native host for a platform video presenter."""

    #: Emitted after this surface's size or position on screen changes.
    #:
    #: The engine renders into this window through an ``obs_display`` sized when the
    #: window target was last sent. Nothing re-sends that target on its own, so without
    #: this signal a resized surface keeps an ``obs_display`` at the old dimensions and
    #: the letterboxed image is stretched into the new shape. Coalesced, because a
    #: window drag emits a resize per frame.
    geometry_changed = Signal()

    _GEOMETRY_SETTLE_MS = 50

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._awaiting_geometry = False
        self._geometry_timer = QTimer(self)
        self._geometry_timer.setSingleShot(True)
        self._geometry_timer.setInterval(self._GEOMETRY_SETTLE_MS)
        self._geometry_timer.timeout.connect(self.geometry_changed)
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DontCreateNativeAncestors, True)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setStyleSheet(f"background: {PALETTE.bg0};")
        self._input_overlay: _NativeVideoInputOverlay | None = None
        self._cocoa_presenter = None
        self.hide()

    @property
    def native_handle(self) -> int:
        return int(self.winId())

    @property
    def surface_endpoint(self) -> str:
        if sys.platform != "darwin" or QApplication.platformName() != "cocoa":
            return ""
        if self._cocoa_presenter is None:
            from solin.controllers.cocoa_surface_presenter import CocoaSurfacePresenterController

            self._cocoa_presenter = CocoaSurfacePresenterController(self)
        return self._cocoa_presenter.endpoint

    def matches_window_target(self, target: OutputWindowTarget) -> bool:
        if target.surface_endpoint:
            return self.surface_endpoint == target.surface_endpoint
        return self.native_handle == target.native_handle

    def window_target(
        self,
        target_id: str,
        bus_id: BusId | WindowOutputBus,
        *,
        scene_id: str = "",
        size: QSize | None = None,
    ) -> OutputWindowTarget:
        """Describe this view without exporting a process-local Cocoa handle."""
        self._watch_fallback_geometry(False)
        screen = self.screen() or QApplication.primaryScreen()
        origin = self.mapToGlobal(QPoint(0, 0))
        endpoint = self.surface_endpoint
        try:
            return OutputWindowTarget(
                bus_id=bus_id,
                target_id=target_id,
                screen_id=(screen.name() or "primary") if screen is not None else "primary",
                native_handle=0 if endpoint else self.native_handle,
                surface_endpoint=endpoint,
                x=origin.x(),
                y=origin.y(),
                width=max(1, self.width() if size is None else size.width()),
                height=max(1, self.height() if size is None else size.height()),
                device_pixel_ratio=self.devicePixelRatioF(),
                scene_id=scene_id,
            )
        except ValueError:
            # Qt defers resize events for hidden children until they are shown.
            self._watch_fallback_geometry(True)
            raise

    def _watch_fallback_geometry(self, enabled: bool) -> None:
        if self._awaiting_geometry == enabled:
            return
        self._awaiting_geometry = enabled
        # An internal layout can resize the player without resizing its window.
        # The top-level window also reports moves between displays.
        for host in {self.parentWidget(), self.window()}:
            if host is None or host is self:
                continue
            if enabled:
                host.installEventFilter(self)
            else:
                host.removeEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if self._awaiting_geometry and event.type() in (
            QEvent.Type.Show, QEvent.Type.Move, QEvent.Type.Resize, QEvent.Type.DevicePixelRatioChange,
        ):
            self._geometry_timer.start()
        return super().eventFilter(watched, event)

    @property
    def surface_recovery_pending(self) -> bool:
        return self._cocoa_presenter is not None and self._cocoa_presenter.allocation_pending

    def request_reactivation(self) -> None:
        # The child is explicitly hidden in fallback, so only its host will
        # receive Show if the retry became due while the window was hidden.
        host = self.window()
        if host is not self and not host.isVisible():
            self._watch_fallback_geometry(True)
            return
        self.geometry_changed.emit()

    def recover_surface_connection(self, endpoint: str) -> bool:
        return self._cocoa_presenter is not None and self._cocoa_presenter.recover_disconnection(endpoint)

    def renew_surface_recovery(self, *, exhausted_only: bool = False) -> None:
        if self._cocoa_presenter is not None:
            self._cocoa_presenter.renew_recovery_budget(exhausted_only=exhausted_only)

    def hideEvent(self, event) -> None:
        self._geometry_timer.stop()
        if self._cocoa_presenter is not None:
            self._cocoa_presenter.set_visible(False, allow_initial_retry=self.isHidden())
        super().hideEvent(event)

    def closeEvent(self, event) -> None:
        self._watch_fallback_geometry(False)
        if self._cocoa_presenter is not None:
            self._cocoa_presenter.close()
        super().closeEvent(event)

    @property
    def input_overlay(self) -> QWidget | None:
        return self._input_overlay

    def set_input_target(self, target: QWidget | None) -> None:
        if self._input_overlay is None and target is not None:
            self._input_overlay = _NativeVideoInputOverlay(self)
        if self._input_overlay is None:
            return
        self._input_overlay.setGeometry(self.rect())
        self._input_overlay.set_target(target)
        if target is not None:
            self._input_overlay.raise_()

    def set_interaction_cursor(self, cursor: Qt.CursorShape) -> None:
        self.setCursor(cursor)
        if self._input_overlay is not None:
            self._input_overlay.setCursor(cursor)

    def _schedule_geometry_changed(self) -> None:
        if self.isVisible() or self._awaiting_geometry:
            self._geometry_timer.start()

    def event(self, event: QEvent) -> bool:
        handled = super().event(event)
        if event.type() in (QEvent.Type.DevicePixelRatioChange, QEvent.Type.WinIdChange):
            self._schedule_geometry_changed()
        return handled

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        if self._input_overlay is not None:
            self._input_overlay.setGeometry(self.rect())
            self._input_overlay.raise_()
        self._schedule_geometry_changed()

    def moveEvent(self, event) -> None:  # type: ignore[override]
        # The target carries x/y as well, and moving between screens can change the
        # device pixel ratio, so a move must refresh the target too.
        super().moveEvent(event)
        self._schedule_geometry_changed()

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        if self._cocoa_presenter is not None:
            self._cocoa_presenter.set_visible(True)
        if self._input_overlay is not None:
            self._input_overlay.setGeometry(self.rect())
            self._input_overlay.raise_()
        self._schedule_geometry_changed()


class NativeSurfaceOwner(QObject):
    """Keep the host presentation mode independent of its replaceable Qt child."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.current: NativeVideoSurface | None = None
        self.active = False

    def ensure(self, create: Callable[[], NativeVideoSurface]) -> NativeVideoSurface:
        if self.current is None:
            self.current = create()
            self.current.destroyed.connect(self._released)
        return self.current

    @Slot()
    def _released(self) -> None:
        # Only a route transition can relinquish native mode and restore Qt content.
        self.current = None

    def set_active(self, active: bool, create: Callable[[], NativeVideoSurface]) -> bool:
        if active:
            surface = self.ensure(create)
            if self.active and not surface.isHidden():
                return False
            surface.show()
            surface.raise_()
        elif not self.active:
            return False
        elif self.current is not None:
            self.current.hide()
        self.active = active
        return True
