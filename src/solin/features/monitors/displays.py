"""Keep hardware identity separate from transient output handles and UI labels."""

from dataclasses import dataclass
from itertools import count
from typing import NamedTuple

from PySide6.QtCore import QObject, QRect, QSize, Qt, Signal, Slot
from PySide6.QtGui import QGuiApplication, QScreen, QSurface, QWindow
from shiboken6 import Shiboken


@dataclass(frozen=True, slots=True)
class Display:
    handle: str
    key: str
    name: str
    width: int
    height: int


class DisplayArea(NamedTuple):
    """A detached copy of a screen's identity and bounds that any thread can read."""

    key: str
    bounds: QRect
    work_area: QRect


def identity(make: str, model: str, serial: str, name: str, bounds: tuple[int, ...]) -> str:
    """Use the keys from existing profiles. OS display numbers are volatile."""
    if make or model or serial:
        return "|".join(part for part in (make, model, serial or name) if part)
    return name + "|" + ",".join(map(str, bounds))


def screen_key(screen: QScreen) -> str:
    geometry = screen.geometry()
    return identity(
        screen.manufacturer().strip(),
        screen.model().strip(),
        screen.serialNumber().strip(),
        screen.name().strip(),
        (geometry.x(), geometry.y(), geometry.width(), geometry.height()),
    )


def display_areas() -> tuple[DisplayArea, ...]:
    """Copy the connected screens on the GUI thread."""
    return tuple(
        DisplayArea(screen_key(screen), screen.geometry(), screen.availableGeometry())
        for screen in QGuiApplication.screens()
    )


class DisplayTopology(QObject):
    """Observe Qt screens on the GUI thread. Never give QML a borrowed QScreen."""

    changed = Signal()

    def __init__(self, parent: QObject):
        super().__init__(parent)
        self._next = count(1)
        self._handles: dict[int, str] = {}
        app = QGuiApplication.instance()
        if isinstance(app, QGuiApplication):
            app.screenAdded.connect(self._add)
            app.screenRemoved.connect(self._remove)
            app.primaryScreenChanged.connect(self._refresh)
            for screen in app.screens():
                self._add(screen)

    @Slot(QScreen)
    def _add(self, screen: QScreen) -> None:
        connection = Shiboken.getCppPointer(screen)[0]
        if connection not in self._handles:
            self._handles[connection] = f"display{next(self._next)}"
            screen.geometryChanged.connect(self._refresh)
            screen.logicalDotsPerInchChanged.connect(self._refresh)
            self.changed.emit()

    @Slot()
    def _refresh(self) -> None:
        self.changed.emit()

    @Slot(QScreen)
    def _remove(self, screen: QScreen) -> None:
        # Remove before Qt moves orphaned fullscreen windows to the primary.
        self._handles.pop(Shiboken.getCppPointer(screen)[0], None)
        self.changed.emit()

    def _connected(self) -> dict[str, QScreen]:
        # Assigning a window to a different display can invalidate PySide wrappers
        # without a physical disconnect. Use the native identity only for lookup.
        current: dict[str, QScreen] = {}
        primary = QGuiApplication.primaryScreen()
        for screen in QGuiApplication.screens():
            handle = self._handles.get(Shiboken.getCppPointer(screen)[0])
            if handle and screen != primary:
                current[handle] = screen
        return current

    def secondary(self) -> tuple[Display, ...]:
        result: list[Display] = []
        for handle, screen in self._connected().items():
            geometry = screen.geometry()
            if geometry.isEmpty():
                continue
            name = screen.name().strip()
            model = screen.model().strip()
            key = screen_key(screen)
            pixels: QSize = geometry.size() * screen.devicePixelRatio()
            result.append(Display(handle, key, model or name, pixels.width(), pixels.height()))
        return tuple(result)

    @staticmethod
    def place_preview(window: QWindow) -> bool:
        if window.isVisible():
            return QGuiApplication.primaryScreen() is not None
        # The producer already paces this independent surface. Waiting for D3D
        # presentation while rebuilding its swap chain stalls interactive resize.
        if window.surfaceType() == QSurface.SurfaceType.Direct3DSurface:
            fmt = window.format()
            fmt.setSwapInterval(0)
            window.setFormat(fmt)

        # Borrow the screen after format setup, which can invalidate its wrapper.
        primary = QGuiApplication.primaryScreen()
        if not primary:
            return False
        area = primary.availableGeometry()
        height = max(window.minimumHeight(), int(area.height() * 0.30))
        window.setScreen(primary)
        window.setGeometry(area.x() + 50, area.y() + 50, round(height * 16 / 9), height)
        window.show()
        return True

    def place(self, handle: str, window: QWindow) -> bool:
        screen = self._connected().get(handle)
        if not screen:
            return False
        if window.screen() == screen and window.isVisible() and window.geometry() == screen.geometry():
            return True
        geometry = screen.geometry()
        window.setScreen(screen)
        window.setGeometry(geometry)
        # Create the native window on its target before requesting fullscreen.
        # Lazy creation during show can put every Cocoa output on the primary.
        window.create()
        window.setWindowStates(Qt.WindowState.WindowFullScreen)
        window.setVisible(True)
        return True
