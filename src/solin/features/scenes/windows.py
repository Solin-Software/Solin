"""Transient inventory for the active window capture dialog."""

from uuid import uuid4

from PySide6.QtCore import Property, QObject, QTimer, Signal, Slot

from solin.core.media.sidecar.window_capture import platform_name
from solin.platform.screen_capture import request_macos_screen_access

from .channel import SceneChannel


class WindowPicker(QObject):
    changed = Signal()

    def __init__(self, channel: SceneChannel, parent: QObject):
        super().__init__(parent)
        self._channel = channel
        self._platform = platform_name()
        self._token = ""
        self._choices: list[dict] = []
        self._error = ""
        self._wgc = False
        self._deadline = QTimer(self, singleShot=True, interval=20000)
        self._deadline.timeout.connect(self._offline)
        channel.offline.connect(self._offline)
        channel.windowsReady.connect(self._received)

    @Property(str, constant=True)
    def platform(self) -> str:
        return self._platform

    @Property(bool, notify=changed)
    def busy(self) -> bool:
        return bool(self._token)

    @Property(bool, notify=changed)
    def failed(self) -> bool:
        return bool(self._error)

    @Property(bool, notify=changed)
    def screenPermissionRequired(self) -> bool:
        return self._platform == "macos" and self._error == "screen_permission"

    @Property(bool, notify=changed)
    def wgcAvailable(self) -> bool:
        return self._wgc

    @Property(list, notify=changed)
    def choices(self) -> list[dict]:
        return self._choices

    @Slot()
    def refresh(self) -> None:
        if self._token or not self._platform:
            return
        self._token = uuid4().hex
        self._error = ""
        self._deadline.start()
        self._channel.windows(self._token)
        self.changed.emit()

    @Slot()
    def requestScreenAccess(self) -> None:
        if self.screenPermissionRequired and request_macos_screen_access():
            self.refresh()

    @Slot()
    def clear(self) -> None:
        self._finish([])

    @Slot()
    def _offline(self) -> None:
        if self._token or self._choices or self.screenPermissionRequired:
            self._finish([], "unavailable")

    @Slot(str, dict)
    def _received(self, token: str, event: dict) -> None:
        if token != self._token or not token:
            return
        choices = event.get("choices")
        error = event.get("error")
        if error or not isinstance(choices, list):
            self._finish([], error or "unavailable")
        else:
            self._wgc = event.get("wgcAvailable") is True
            self._finish(choices)

    def _finish(self, choices: list[dict], error: str = "") -> None:
        self._deadline.stop()
        self._token = ""
        self._error = error
        self._choices = choices
        self.changed.emit()
