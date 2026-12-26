"""Select the presentation before loading QML and bind resources to each native surface."""

import sys
import warnings
from collections.abc import Callable
from contextlib import ExitStack
from enum import Enum
from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import Property, QEvent, QObject, QRect, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QGuiApplication, QPlatformSurfaceEvent, QWindow
from PySide6.QtQml import QmlElement

if TYPE_CHECKING:
    # PySide's stubs erase the enum type and omit QmlUncreatable.__call__.
    def QEnum[T: Enum](cls: type[T]) -> type[T]: ...

    class QmlUncreatable:
        def __init__(self, reason: str) -> None: ...
        def __call__[T: QObject](self, cls: type[T]) -> type[T]: ...
else:
    from PySide6.QtCore import QEnum
    from PySide6.QtQml import QmlUncreatable

QML_IMPORT_NAME = "Solin.Window"
QML_IMPORT_MAJOR_VERSION = 1


class SurfaceAdapter(Protocol):
    def attach(self, surface: ExitStack) -> bool:
        """Register cleanup as resources are acquired. Return False to retry on Show."""
        ...


def _windows(window: QWindow) -> SurfaceAdapter:
    if sys.platform != "win32":
        raise RuntimeError("The Windows backend requires Windows")
    from .windows import CaptionFilter

    return CaptionFilter(window)


def _cocoa(window: QWindow) -> SurfaceAdapter:
    if sys.platform != "darwin":
        raise RuntimeError("The Cocoa backend requires macOS")
    from .cocoa import CocoaFrame

    return CocoaFrame(window)


@QmlElement
@QmlUncreatable("The application supplies the window frame")
class WindowFrame(QObject):
    @QEnum
    class Presentation(Enum):
        SystemTitle = 0
        ClientTitle = 1
        NativeToolbar = 2

    presentationChanged = Signal()

    def __init__(self, backend: str, native_frame: bool, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._presentation, self._factory = self._select(backend, native_frame)
        self.adapter: SurfaceAdapter | None = None
        self._surface: ExitStack | None = None

    @classmethod
    def _select(
        cls, backend: str, native_frame: bool
    ) -> tuple[Presentation, Callable[[QWindow], SurfaceAdapter] | None]:
        if not native_frame:
            if backend == "windows":
                return cls.Presentation.ClientTitle, _windows
            if backend == "cocoa":
                return cls.Presentation.NativeToolbar, _cocoa
        return cls.Presentation.SystemTitle, None

    @Property(int, notify=presentationChanged)
    def presentation(self) -> int:
        return self._presentation.value

    def install(self, window: QWindow) -> None:
        if self._factory is None or self.adapter is not None:
            return
        self._original_flags = window.flags()
        try:
            self.adapter = self._factory(window)
            window.create()
            window.installEventFilter(self)
        except (ImportError, OSError, RuntimeError) as error:
            self._fallback(window, error)
            return
        self._attach(window)

    def eventFilter(self, window: QObject, event: QEvent, /) -> bool:
        if not isinstance(window, QWindow):
            return False
        if isinstance(event, QPlatformSurfaceEvent):
            if event.surfaceEventType() == QPlatformSurfaceEvent.SurfaceEventType.SurfaceAboutToBeDestroyed:
                self._detach()
            else:
                self._attach(window)
        elif event.type() == QEvent.Type.Show:
            self._attach(window, showing=True)
        return False

    def _attach(self, window: QWindow, showing: bool = False) -> None:
        if self._surface is not None or self.adapter is None:
            return
        # Reserve the slot before native calls that can synchronously dispatch Qt events.
        self._surface = ExitStack()
        try:
            if not self.adapter.attach(self._surface):
                if showing:
                    raise RuntimeError("The native window is unavailable")
                self._detach()
        except Exception as error:  # noqa: BLE001
            # Native frameworks (including PyObjC) can translate failures into Python exceptions.
            self._fallback(window, error)

    def _detach(self) -> None:
        surface, self._surface = self._surface, None
        if surface is not None:
            try:
                surface.close()
            except Exception as error:  # noqa: BLE001
                # ExitStack still runs the remaining callbacks, including native filter removal.
                warnings.warn(
                    f"Failed to release a native window resource: {error}", RuntimeWarning, stacklevel=2
                )

    def _fallback(self, window: QWindow, error: Exception) -> None:
        window.removeEventFilter(self)
        self._detach()
        if window.flags() != self._original_flags:
            window.setFlags(self._original_flags)
        self.adapter = None
        self._factory = None
        self._presentation = self.Presentation.SystemTitle
        self.presentationChanged.emit()
        warnings.warn(f"Using the system title bar: {error}", RuntimeWarning, stacklevel=2)


@QmlElement
class FloatingFullscreen(QObject):
    """Preserve each floating window's geometry across native fullscreen transitions."""

    _bounds: QRect | None = None

    @Slot(QWindow)
    def enter(self, window: QWindow) -> None:
        if self._bounds is not None and QGuiApplication.platformName() == "cocoa":
            return
        self._bounds = window.geometry()
        if QGuiApplication.platformName() == "cocoa":
            window.installEventFilter(self)
        window.setScreen(QGuiApplication.primaryScreen())
        window.showFullScreen()

    @Slot(QWindow)
    def leave(self, window: QWindow) -> None:
        window.showNormal()
        if QGuiApplication.platformName() != "cocoa":
            self._restore(window)

    def eventFilter(self, window: QObject, event: QEvent, /) -> bool:
        # On Cocoa showNormal() only requests the transition. The spontaneous
        # event also covers exits initiated by the window manager.
        if (
            event.type() == QEvent.Type.WindowStateChange
            and event.spontaneous()
            and isinstance(window, QWindow)
            and window.windowState() == Qt.WindowState.WindowNoState
        ):
            window.removeEventFilter(self)
            # AppKit can still apply its saved frame after this notification.
            # Finish outside the native callback, tied to the window lifetime.
            QTimer.singleShot(0, window, lambda: self._restore(window))
        return False

    def _restore(self, window: QWindow) -> None:
        bounds, self._bounds = self._bounds, None
        if bounds is not None and window.isVisible() and window.windowState() == Qt.WindowState.WindowNoState:
            window.setGeometry(bounds)


@QmlElement
class GestureCursor(QObject):
    """Hold a Qt override only for the duration of an exclusive pointer gesture."""

    shapeChanged = Signal()

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._shape = -1
        self._lifetime = ExitStack()
        self.destroyed.connect(self._lifetime.close)

    def _get_shape(self) -> int:
        return self._shape

    def _set_shape(self, value: int) -> None:
        if value == self._shape:
            return
        if value < 0:
            self._lifetime.close()
        elif self._shape < 0:
            QGuiApplication.setOverrideCursor(Qt.CursorShape(value))
            self._lifetime.callback(QGuiApplication.restoreOverrideCursor)
        else:
            QGuiApplication.changeOverrideCursor(Qt.CursorShape(value))
        self._shape = value
        self.shapeChanged.emit()

    shape = Property(int, _get_shape, _set_shape, notify=shapeChanged)
