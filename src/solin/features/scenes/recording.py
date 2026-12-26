"""Per-profile recording lifecycle. Capture and muxing run entirely in the sidecar."""

from pathlib import Path
from time import monotonic
from uuid import uuid4

from PySide6.QtCore import (
    Property,
    QObject,
    QPermission,
    Qt,
    QTimer,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import QDesktopServices

from solin.core.media import microphone
from solin.core.media.capture_devices import CaptureDevices
from solin.core.media.engine import PlaybackEngine
from solin.core.media.recording import VIDEO_PROFILES
from solin.core.tasks import Tasks

from .operator_store import OperatorStore, default_recording
from .recording_files import RecordingFiles, Reservation, default_directory


class ProgramRecording(QObject):
    changed = Signal()
    elapsedChanged = Signal()
    drained = Signal(bool)

    def __init__(self, database: Path, profile: str, engine: PlaybackEngine, parent: QObject):
        super().__init__(parent)
        self.tasks = Tasks(self, concurrency=1)
        self._engine = engine
        self._store = OperatorStore(database, profile)
        self._files = RecordingFiles(database, profile)
        self._config = default_recording()
        self._default = ""
        self._state = "idle"
        self._token = ""
        self._permission_pending = False
        self._capture = CaptureDevices(engine, self)
        self._capture.changed.connect(self.changed)
        self._error = ""
        self._path = ""
        self._reservation: Reservation | None = None
        self._ready = self._saving = self._available = self._retiring = self._closed = False
        self._started = 0.0
        self._clock = QTimer(self, interval=1000)
        self._clock.timeout.connect(self.elapsedChanged)
        self._deadline = QTimer(self, singleShot=True, interval=20000)
        self._deadline.timeout.connect(self._timeout)
        engine.sceneEvent.connect(self._event)

    def load(self) -> None:
        def read(_):
            return self._store.recording(), str(default_directory()), self._files.interrupted()

        def done(result):
            if result is None:
                self._error = "storage"
            else:
                self._config, self._default, interrupted = result
                self._ready = True
                if interrupted:
                    self._error = "interrupted"
                    self._path = str(interrupted)
            self.changed.emit()

        self.tasks.start(read, done)

    @Property(dict, notify=changed)
    def config(self) -> dict:
        return self._config

    @Property(list, constant=True)
    def resolutions(self) -> list[int]:
        return list(VIDEO_PROFILES)

    @Property(str, notify=changed)
    def directory(self) -> str:
        return self._config["output_directory"] or self._default

    @Slot(QUrl, result=str)
    def localPath(self, url: QUrl) -> str:
        return str(Path(url.toLocalFile()))

    @Property(str, notify=changed)
    def defaultDirectory(self) -> str:
        return self._default

    @Property(QUrl, notify=changed)
    def folder(self) -> QUrl:
        return QUrl.fromLocalFile(str(self.directory))

    @Property(str, notify=changed)
    def path(self) -> str:
        return self._path

    @Property(dict, notify=changed)
    def devices(self) -> dict:
        return self._capture.devices

    @Property(bool, notify=changed)
    def scanning(self) -> bool:
        return self._capture.scanning

    @Property(str, notify=changed)
    def state(self) -> str:
        return self._state

    @Property(bool, notify=changed)
    def busy(self) -> bool:
        return self._state != "idle"

    @Property(str, notify=changed)
    def error(self) -> str:
        return self._error or ("devices" if self._capture.failed else "")

    @Property(bool, notify=changed)
    def editable(self) -> bool:
        return (
            self._ready
            and not self._saving
            and not self._permission_pending
            and not self._retiring
            and not self._closed
            and self._state in ("idle", "recording")
        )

    @Property(bool, notify=changed)
    def canStart(self) -> bool:
        return self.editable and not self.busy and self._available

    @property
    def started_at(self) -> float | None:
        return self._started or None

    @property
    def waiting_for_permission(self) -> bool:
        return self._state == "starting" and self._permission_pending

    @Property(int, notify=elapsedChanged)
    def elapsed(self) -> int:
        return int(monotonic() - self._started) if self._started else 0

    def available(self, ready: bool) -> None:
        if ready != self._available:
            self._available = ready
            self.changed.emit()

    @Slot()
    def refresh(self) -> None:
        if not self._closed and not self._retiring:
            self._capture.refresh()

    @Slot(bool)
    def openFolder(self, result: bool) -> None:
        path = Path(self._path).parent if result and self._path else Path(str(self.directory))

        def prepare(_):
            if not result:
                path.mkdir(parents=True, exist_ok=True)
            return path.is_dir()

        def open_ready(ok):
            if not self._closed and (not ok or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))):
                self._error = "path"
                self.changed.emit()

        self.tasks.start(prepare, open_ready)

    @Slot(int, QUrl, "QVariantMap", "QVariantMap")
    def save(self, resolution: int, folder: QUrl, microphone: dict, system: dict) -> None:
        if not self.editable or (not folder.isEmpty() and not folder.isLocalFile()):
            return
        config = self._config | dict(microphone=microphone, system_audio=system)
        if not self.busy:
            config.update(resolution=resolution, output_directory=folder.toLocalFile())
        if config == self._config:
            return
        self._saving = True
        self.changed.emit()

        def save(_):
            self._store.set_recording(config)
            return self._store.recording()

        def saved(result):
            self._saving = False
            if result is None:
                self._error = "storage"
            else:
                self._config = result
                if self._state == "recording":
                    self._with_permission()
                elif self._error in ("storage", "permission", "path"):
                    self._error = ""
            self._notify()

        self.tasks.start(save, saved)

    @Slot()
    def start(self) -> None:
        if not self.canStart:
            return
        self._error = self._path = ""
        self._state = "starting"
        self._token = uuid4().hex
        self.changed.emit()
        self._with_permission()

    def _with_permission(self) -> None:
        if self._config["microphone"]["mode"] != "none":
            status = microphone.request(self, self._permission)
            if status == Qt.PermissionStatus.Undetermined:
                self._permission_pending = True
                self.changed.emit()
                return
            if status == Qt.PermissionStatus.Denied:
                self._permission_denied()
                return
        self._prepare()

    @Slot(QPermission)
    def _permission(self, permission: QPermission) -> None:
        self._permission_pending = False
        if self._closed:
            return
        if self._retiring or self._state not in ("starting", "recording"):
            self.changed.emit()
            return
        if permission.status() == Qt.PermissionStatus.Granted:
            self._prepare()
        else:
            self._permission_denied()

    def _permission_denied(self) -> None:
        if self._state == "starting":
            self._finish("permission")
        else:
            audio = self._audio()
            audio["microphone"] = dict(mode="none", device_id="")
            self._send("audio", **audio)
            self._error = "permission"
            self.changed.emit()

    def _prepare(self) -> None:
        if self._state == "recording":
            self._error = ""
            self._send("audio", **self._audio())
            self.changed.emit()
            return
        directory = Path(str(self.directory))
        self._state = "reserving"
        self.changed.emit()
        self.tasks.start(lambda _: self._files.reserve(directory), self._reserved)

    def _reserved(self, reservation: Reservation | None) -> None:
        self._reservation = reservation
        if not reservation or not self._available or self._retiring or self._closed:
            self._finish("path" if not reservation else "unavailable")
            return
        self._state = "opening"
        self._send(
            "start", path=str(reservation.staging), resolution=self._config["resolution"], **self._audio()
        )
        self._deadline.start()

    def _audio(self) -> dict:
        return {
            name: {k: self._config[name][k] for k in ("mode", "device_id")}
            for name in ("microphone", "system_audio")
        }

    def _send(self, operation: str, **fields: object) -> None:
        self._engine.command(0, "recording", operation=operation, token=self._token, **fields)

    @Slot()
    def stop(self) -> None:
        if self._state == "starting":
            self._finish("")
        elif self._state in ("opening", "recording"):
            self._state = "stopping"
            self._send("stop")
            self._deadline.start()
            self.changed.emit()

    @Slot()
    def _timeout(self) -> None:
        if self._state == "opening":
            self.stop()
        else:
            self._finish("timeout")

    @Slot(dict)
    def _event(self, event: dict) -> None:
        if self._closed:
            return
        if event["type"] == "scene_offline":
            self.available(False)
            if self._state in ("opening", "recording", "stopping"):
                self._finish("offline")
            self.changed.emit()
            return
        if event["type"] != "recording":
            return
        operation, token = event["operation"], event["token"]
        if token != self._token or not token:
            return
        if operation == "stop" or (event["error"] and operation != "audio"):
            self._finish(event["error"], publish=operation == "stop" and not event["error"])
            return
        if operation == "start" and self._state == "opening":
            self._deadline.stop()
            self._state = "recording"
            self._started = monotonic()
            self._clock.start()
            self.elapsedChanged.emit()
        warnings = [key for key, value in (event.get("warnings") or {}).items() if value]
        if event["error"] or len(warnings) > 1:
            self._error = "audio"
        elif warnings:
            self._error = warnings[0]
        elif self._error in ("audio", "microphone", "system_audio"):
            self._error = ""
        self.changed.emit()

    def _finish(self, error: str, *, publish: bool = False) -> None:
        self._clock.stop()
        self._started = 0
        self._deadline.stop()
        self._token = ""
        self._error = error
        reservation, self._reservation = self._reservation, None
        if not reservation:
            self._state = "idle"
            self._notify()
            return
        self._state = "finalizing"
        self.changed.emit()

        def finish(_):
            if publish:
                return str(self._files.publish(reservation))
            if error == "timeout":
                # A late writer may still own the file. Leave cleanup to recovery.
                return str(reservation.staging)
            path = self._files.interrupt(reservation)
            return str(path) if path else ""

        def done(result):
            if result is None:
                self._error = "finalize"
                self._path = str(reservation.staging)
            else:
                self._path = result
            self._state = "idle"
            self._notify()

        self.tasks.start(finish, done)

    @property
    def draining(self) -> bool:
        return self._retiring and (bool(self.busy) or self._saving)

    def retire(self, retiring: bool) -> None:
        self._retiring = retiring
        if retiring:
            self._capture.cancel()
        if retiring and self._state == "starting":
            # The profile controller is still entering its drain phase.
            self._state = "idle"
            self._token = ""
            self.changed.emit()
        elif retiring and self.busy:
            self.stop()

    def _notify(self) -> None:
        self.changed.emit()
        if self._retiring and not self.draining:
            self.drained.emit(True)

    def close(self) -> None:
        self._closed = True
        self._capture.cancel()
        self._clock.stop()
        self._deadline.stop()
