"""Owner-scoped audio capture discovery through the shared playback sidecar."""

from uuid import uuid4

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from .engine import PlaybackEngine


class CaptureDevices(QObject):
    """Accept one outstanding query per owner, independent of any live recording."""

    changed = Signal()

    def __init__(self, engine: PlaybackEngine, parent: QObject) -> None:
        super().__init__(parent)
        self._engine = engine
        self._token = ""
        self.devices: dict[str, list[dict[str, str]]] = {}
        self.failed = False
        self._deadline = QTimer(self, singleShot=True, interval=20000)
        self._deadline.timeout.connect(self._failed)
        engine.sceneEvent.connect(self._event)

    @property
    def scanning(self) -> bool:
        return bool(self._token)

    def refresh(self) -> None:
        if self.scanning:
            return
        self.failed = False
        self._token = uuid4().hex
        self._deadline.start()
        self._engine.command(0, "recording", operation="devices", token=self._token)
        self.changed.emit()

    def cancel(self) -> None:
        if self.scanning:
            self._deadline.stop()
            self._token = ""
            self.changed.emit()

    @Slot()
    def _failed(self) -> None:
        self.failed = True
        self.devices = {}
        self.cancel()

    @Slot(dict)
    def _event(self, event: dict) -> None:
        if not self.scanning:
            return
        if event["type"] == "scene_offline":
            self._failed()
            return
        if event["type"] != "recording" or event["operation"] != "devices" or event["token"] != self._token:
            return
        devices = event.get("devices")
        if event["error"] or not isinstance(devices, dict):
            self._failed()
            return
        self.devices = devices
        self.cancel()
