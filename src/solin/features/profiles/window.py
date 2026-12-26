"""Restore the desktop window at session boundaries and checkpoint its normal bounds."""

from dataclasses import replace

from PySide6.QtCore import QMargins, QObject, QRect, QSize, Qt, QTimer, Slot
from PySide6.QtGui import QGuiApplication, QWindow

from ..monitors.displays import screen_key
from .controller import ProfileController
from .model import WindowPlacement
from .preferences import Preferences

_State = Qt.WindowState
_STATES = {
    "normal": _State.WindowNoState,
    "maximized": _State.WindowMaximized,
    "fullscreen": _State.WindowFullScreen,
}


def restored_bounds(
    saved: WindowPlacement, area: QRect, minimum: QSize, margins: QMargins, *, center: bool
) -> QRect:
    """Fit the client area while keeping native title bars reachable."""
    usable = area.marginsRemoved(margins)
    width = max(minimum.width(), min(saved.width, usable.width()))
    height = max(minimum.height(), min(saved.height, usable.height()))
    x = area.x() + saved.x
    y = area.y() + saved.y
    if center:
        x = usable.x() + (usable.width() - width) // 2
        y = usable.y() + (usable.height() - height) // 2
    return QRect(
        max(usable.left(), min(x, usable.right() + 1 - width)),
        max(usable.top(), min(y, usable.bottom() + 1 - height)),
        width,
        height,
    )


class ProfileWindow(QObject):
    def __init__(self, window: QWindow, profiles: ProfileController):
        super().__init__(window)
        self._window = window
        self._profiles = profiles
        self._prefs: Preferences | None = None
        self._default: WindowPlacement | None = None
        self._normal: WindowPlacement | None = None
        self._pending_state = _State.WindowNoState
        # A maximize can deliver the resize before the state change. Sample once
        # after the native event batch. ProfileController coalesces disk writes.
        self._sample = QTimer(self)
        self._sample.setSingleShot(True)
        self._sample.timeout.connect(self._capture)
        for signal in (
            window.xChanged,
            window.yChanged,
            window.widthChanged,
            window.heightChanged,
            window.windowStateChanged,
            window.screenChanged,
        ):
            signal.connect(self._schedule)
        window.visibleChanged.connect(self._apply_state)
        profiles.sessionChanged.connect(self._activate)
        profiles.checkpointRequested.connect(self._flush)

    def _bounds(self) -> WindowPlacement:
        screen = self._window.screen()
        area = screen.availableGeometry()
        rect = self._window.geometry()
        return WindowPlacement(
            screen_key(screen),
            rect.x() - area.x(),
            rect.y() - area.y(),
            rect.width(),
            rect.height(),
            "normal",
        )

    @Slot()
    def _activate(self) -> None:
        self._sample.stop()
        self._pending_state = _State.WindowNoState
        self._prefs = None
        session = self._profiles.property("session")
        if not session:
            return
        prefs: Preferences = session.settings
        saved = prefs.data.window
        if self._default is None:
            self._default = self._bounds()
        if saved is not None or self._normal is not None:
            self._restore(saved or self._default)
        else:
            self._normal = self._default
        self._prefs = prefs

    def _restore(self, saved: WindowPlacement) -> None:
        window = self._window
        target = next((s for s in QGuiApplication.screens() if screen_key(s) == saved.screen), None)
        screen = target or QGuiApplication.primaryScreen()
        # Native margins and the platform's restore rectangle require a surface.
        window.create()
        area = screen.availableGeometry()
        if window.windowState() != _State.WindowNoState:
            window.setWindowState(_State.WindowNoState)
        rect = restored_bounds(
            saved, area, window.minimumSize(), window.frameMargins(), center=target is None
        )
        if QGuiApplication.platformName().startswith("wayland"):
            window.resize(rect.size())
        else:
            window.setGeometry(rect)
        self._normal = self._bounds()
        self._pending_state = _STATES[saved.state]
        self._apply_state()

    @Slot()
    def _apply_state(self) -> None:
        # The platform needs the normal bounds on its first show before maximizing.
        if self._window.isVisible() and self._pending_state != _State.WindowNoState:
            state, self._pending_state = self._pending_state, _State.WindowNoState
            self._window.setWindowState(state)

    @Slot()
    def _schedule(self) -> None:
        if self._prefs and not self._prefs.frozen and self._window.isVisible():
            self._sample.start()

    @Slot()
    def _flush(self) -> None:
        # The native move/resize notification may still be queued on immediate exit.
        self._sample.stop()
        self._capture()

    @Slot()
    def _capture(self) -> None:
        if not self._prefs or self._prefs.frozen or not self._window.isVisible():
            return
        state = self._window.windowState()
        if state == _State.WindowMinimized:
            return
        if state == _State.WindowNoState:
            self._normal = self._bounds()
        assert self._normal is not None
        if state == _State.WindowFullScreen:
            placement = replace(self._normal, state="fullscreen")
        elif state == _State.WindowMaximized:
            placement = replace(self._normal, state="maximized")
        else:
            placement = self._normal
        self._prefs.set_window(placement)
