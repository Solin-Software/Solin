"""Reconcile the visual presentation with one serialized Zoom share toggle."""

import sys
from collections.abc import Callable
from dataclasses import dataclass
from threading import Event

from PySide6.QtCore import Property, QCoreApplication, QEvent, QObject, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QGuiApplication

from solin.core.tasks import Tasks
from solin.platform import screen_share

from ..playback.service import PlaybackService
from ..profiles.preferences import Preferences

_RAISE_DELAY_MS = 1900


@dataclass(frozen=True, slots=True)
class Target:
    hotkey: str
    x: int
    y: int


class _Share:
    """Only touched on the serial worker, including the final stop during shutdown."""

    def __init__(self) -> None:
        self.hotkey = ""

    def start(self, target: Target, cancel: Event, warn: Callable[[], None]) -> bool:
        if cancel.is_set():
            return False
        if screen_share.start_share(
            target.hotkey, target.x, target.y, movement_warning=warn, cancelled=cancel.is_set
        ):
            self.hotkey = target.hotkey
            return True
        return False

    def stop(self) -> bool:
        if not self.hotkey:
            return True
        # The shortcut toggles. Do not retry an uncertain stop during teardown.
        hotkey, self.hotkey = self.hotkey, ""
        return screen_share.stop_share(hotkey)


class ScreenShare(QObject):
    """Per-profile coordinator. Never infer desktop operations from the preview or camera."""

    busyChanged = Signal()
    permissionChanged = Signal()
    raiseOutputs = Signal()
    warning = Signal(str, arguments=["reason"])
    _movement = Signal()

    def __init__(self, preferences: Preferences, player: PlaybackService, parent: QObject):
        super().__init__(parent)
        self.tasks = Tasks(self, concurrency=1)
        self._player = player
        self._preferences = preferences
        self._driver = _Share()
        self._supported = screen_share.supported()
        self._trusted = sys.platform != "darwin"
        self._closed = False
        self._active = False
        self._stopping = False
        self._starting: Event | None = None
        self._wanted: Target | None = None
        self._epoch = -1
        self._raise = QTimer(self, singleShot=True, interval=_RAISE_DELAY_MS)
        self._raise.timeout.connect(self.raiseOutputs)
        self._movement.connect(self._warn)
        player.video_hold_required = self._hold_required
        player.trackChanged.connect(self._sync)
        player.stateChanged.connect(self._sync)
        player.outputsChanged.connect(self._sync)
        preferences.autoShareChanged.connect(self._sync)
        preferences.shareHotkeyChanged.connect(self._sync)
        preferences.sharePositionChanged.connect(self._sync)
        if sys.platform == "darwin":
            self.refreshPermission()
            if isinstance(app := QGuiApplication.instance(), QGuiApplication):
                app.applicationStateChanged.connect(self.refreshPermission)

    @Property(bool, constant=True)
    def supported(self) -> bool:
        return self._supported

    @Property(bool, notify=permissionChanged)
    def trusted(self) -> bool:
        return self._trusted

    @Property(bool, notify=busyChanged)
    def starting(self) -> bool:
        return self._starting is not None

    @Slot()
    def refreshPermission(self) -> None:
        if self._closed or sys.platform != "darwin":
            return
        trusted = screen_share.macos_accessibility_trusted() is True
        if self._trusted != trusted:
            self._trusted = trusted
            self.permissionChanged.emit()
            if trusted:
                self._reconcile()
            elif self._starting:
                self._starting.set()

    @Slot()
    def openPermission(self) -> None:
        if sys.platform == "darwin":
            QDesktopServices.openUrl(
                QUrl("x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility")
            )

    @Slot(str, result=bool)
    def accepts(self, hotkey: str) -> bool:
        return screen_share.valid_hotkey(hotkey)

    def _target(self) -> Target | None:
        opts = self._preferences.data.options
        if (
            self._closed
            or not self._supported
            or not opts.auto_share
            or not self._player.projecting
            or min(opts.share_x, opts.share_y) < 0
            or not self.accepts(opts.share_hotkey)
        ):
            return None
        return Target(opts.share_hotkey, opts.share_x, opts.share_y)

    def _hold_required(self) -> bool:
        return not self._active and self._target() is not None

    @Slot()
    def _sync(self) -> None:
        if self._closed:
            return
        player = self._player
        visual = player.state not in ("stopped", "error") and (
            player.presentation is not None
            or (player.current is not None and player.current.media_type != "audio")
        )
        target = self._target() if visual else None
        if (target, player.epoch) == (self._wanted, self._epoch):
            return
        if self._starting and target != self._wanted:
            self._starting.set()
        self._wanted, self._epoch = target, player.epoch
        if target is None:
            self._raise.stop()
            player.resolve_video_hold(self._epoch, False)
        self._reconcile()

    def _reconcile(self) -> None:
        if self._closed or self._starting or self._stopping:
            return
        if not self._wanted:
            if self._active:
                self._stop()
            return
        if self._active:
            self._player.resolve_video_hold(self._epoch, True)
            return
        if not self._trusted:
            self.warning.emit("permission")
            self._player.resolve_video_hold(self._epoch, False)
            return
        target = self._wanted
        self._starting = cancel = Event()
        self._guard(True)
        self.tasks.start(
            lambda _: self._driver.start(target, cancel, self._movement.emit),
            self._started,
        )

    def _guard(self, active: bool) -> None:
        if app := QCoreApplication.instance():
            if active:
                app.installEventFilter(self)
            else:
                app.removeEventFilter(self)
        self._player.set_automation_locked(active)
        self.busyChanged.emit()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        # A click meant for Zoom must not activate a Solin control if focus changes.
        return self._starting is not None and event.type() in (
            QEvent.Type.MouseButtonPress,
            QEvent.Type.MouseButtonRelease,
            QEvent.Type.MouseButtonDblClick,
        )

    @Slot()
    def _warn(self) -> None:
        if self._starting and not self._closed:
            self.warning.emit("movement")

    def _started(self, ok: bool | None) -> None:
        cancelled = self._starting is not None and self._starting.is_set()
        self._starting = None
        self._active = bool(ok)
        self._guard(False)
        if self._closed:
            return
        if self._active and cancelled:
            # The previous target was committed while its cancellation was in flight.
            self._stop()
            return
        if self._active and self._wanted:
            self._raise.start()
        if self._active or cancelled:
            self._reconcile()
        else:
            self.warning.emit("start")
            self._player.resolve_video_hold(self._epoch, False)

    def _stop(self) -> None:
        self._active = False
        self._stopping = True
        self.tasks.start(lambda _: self._driver.stop(), self._stopped)

    def _stopped(self, ok: bool | None) -> None:
        self._stopping = False
        if self._closed:
            return
        if not ok:
            self.warning.emit("stop")
            self._player.resolve_video_hold(self._epoch, False)
            return
        self._reconcile()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._raise.stop()
        if self._starting:
            self._starting.set()
        if self._starting or self._active:
            # A click may have committed before its result reached the GUI.
            self.tasks.start(lambda _: self._driver.stop(), lambda _: None)

    def shutdown(self) -> None:
        self.close()
        self.tasks.shutdown(cancel_pending=False)
        if self._starting:
            self._starting = None
            self._guard(False)
