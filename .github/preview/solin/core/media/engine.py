"""Asynchronous transport for one profile. Only control messages cross the Qt boundary."""

import logging
import sys
from collections.abc import Sequence

from PySide6.QtCore import QCoreApplication, QObject, QProcess, QThread, QTimer, Signal, Slot

from . import protocol

_LOG = logging.getLogger(__name__)
_MAX_PENDING = 256 * 1024


def _launch() -> tuple[str, ...]:
    if "__compiled__" in globals() or getattr(sys, "frozen", False):
        return sys.executable, "--media-sidecar"
    return sys.executable, "-m", "solin.core.media.sidecar"


class _Supervisor(QObject):
    messageReceived = Signal(dict)

    def __init__(self, launch: Sequence[str]):
        super().__init__()
        self.process = QProcess(self)
        self.process.setProgram(launch[0])
        self.process.setArguments(list(launch[1:]))
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.ForwardedErrorChannel)
        self.process.readyReadStandardOutput.connect(self._receive)
        self.process.finished.connect(self._exited)
        self.process.errorOccurred.connect(self._process_error)
        self.timeout = QTimer(self, singleShot=True)
        self.timeout.timeout.connect(self._deadline)
        self.heartbeat = QTimer(self, interval=1000)
        self.heartbeat.timeout.connect(self._ping)
        self.buffer = bytearray()
        self.pending: list[dict] = []
        self.ready = False
        self.closing = False
        self.failed = False
        self.epoch = 0
        self.retry = QTimer(self, singleShot=True, interval=500)
        self.retry.timeout.connect(self._start)

    @Slot(dict)
    def send(self, command: dict) -> None:
        if self.closing:
            return
        action = command["type"]
        if action == "open":
            self.epoch = command["epoch"]
            self.pending.clear()
        elif self.epoch != command["epoch"]:
            return
        if self.ready:
            self._write(command)
        elif action == "stop":
            self.pending.clear()
        elif action == "open" or self.pending:
            if action in ("preview", "rate", "volume", "seek"):
                self.pending = [entry for entry in self.pending if entry["type"] != action]
            if len(self.pending) >= 128:
                self._fail("backpressure")
                return
            self.pending.append(command)
            if not self.retry.isActive() and self.process.state() == QProcess.ProcessState.NotRunning:
                self._start()

    @Slot()
    def _start(self) -> None:
        if self.closing or not self.pending:
            return
        self.failed = False
        self.buffer.clear()
        self.timeout.start(20000)
        self.process.start()

    def _write(self, command: dict) -> None:
        try:
            data = protocol.encode(command)
        except ValueError:
            self._fail("invalid_request")
            return
        if self.process.bytesToWrite() > _MAX_PENDING or self.process.write(data) != len(data):
            self._fail("backpressure")

    @Slot()
    def _ping(self) -> None:
        if self.ready:
            self._write({"type": "ping"})
            if self.ready and not self.timeout.isActive():
                self.timeout.start(10000)

    @Slot()
    def _receive(self) -> None:
        self.buffer.extend(bytes(self.process.readAllStandardOutput().data()))
        try:
            while len(self.buffer) >= 4:
                end = 4 + protocol.frame_size(self.buffer)
                if len(self.buffer) < end:
                    return
                message = protocol.decode(self.buffer[4:end])
                del self.buffer[:end]
                if not self.closing and not self.failed:
                    self._handle(message)
        except (ValueError, KeyError, TypeError, RecursionError):
            self._fail("protocol")

    def _handle(self, message: dict) -> None:
        kind = message["type"]
        if not self.ready:
            if kind != "hello" or message["version"] != protocol.VERSION:
                self._fail("protocol")
                return
            if message["available"] is not True:
                _LOG.warning("Media runtime unavailable: %s", message.get("error"))
                self._fail("runtime")
                return
            self.timeout.stop()
            self.ready = True
            self.heartbeat.start()
            pending, self.pending = self.pending, []
            for command in pending:
                if self.ready:
                    self._write(command)
        elif kind == "pong":
            self.timeout.stop()
        elif kind in ("state", "preview_error") and message["epoch"] == self.epoch:
            if kind == "state" and (
                message["state"]
                not in ("playing", "paused", "opening", "buffering", "ended", "stopped", "error")
                or not isinstance(message["error"], str)
                or type(message["hasVideo"]) is not bool
                or any(type(message[key]) is not int or message[key] < 0 for key in ("duration", "position"))
            ):
                raise ValueError("Invalid playback state")
            self.messageReceived.emit(message)

    @Slot()
    def _deadline(self) -> None:
        if self.closing:
            self.process.kill()
        else:
            self._fail("timeout")

    def _fail(self, reason: str) -> None:
        if self.closing or self.failed:
            return
        self.failed = True
        self.ready = False
        self.heartbeat.stop()
        self.timeout.stop()
        self.pending.clear()
        self.messageReceived.emit(
            dict(
                type="state",
                epoch=self.epoch,
                state="error",
                error=reason,
                hasVideo=False,
                position=0,
                duration=0,
            )
        )
        if self.process.state() != QProcess.ProcessState.NotRunning:
            self.process.kill()

    def _process_error(self, error: QProcess.ProcessError) -> None:
        if error == QProcess.ProcessError.FailedToStart:
            if self.closing:
                self.thread().quit()
            else:
                self._fail("launch")

    @Slot()
    def _exited(self) -> None:
        self.timeout.stop()
        if self.closing:
            self.thread().quit()
            return
        self._fail("disconnected")
        # Restart only for explicit user intent. A crash must never replay sound by itself.
        self.retry.start()

    @Slot()
    def close(self) -> None:
        self.closing = True
        self.heartbeat.stop()
        self.retry.stop()
        if self.process.state() == QProcess.ProcessState.NotRunning:
            self.thread().quit()
            return
        self.timeout.start(2500)
        if self.ready:
            self._write({"type": "shutdown"})
        self.process.closeWriteChannel()


class PlaybackEngine(QObject):
    """Lazy sidecar. The supervisor owns all pipes, timeouts and native process cleanup."""

    stateChanged = Signal(dict)
    previewFailed = Signal(int, str)
    finished = Signal()
    _dispatch = Signal(dict)
    _stop = Signal()

    def __init__(self, parent: QObject | None = None, *, launch: Sequence[str] | None = None):
        super().__init__(parent)
        self._launch = tuple(launch or _launch())
        self._worker: QThread | None = None
        self._closed = False
        self._epoch = 0
        self._binding = 0

    @property
    def running(self) -> bool:
        return self._worker is not None

    def open(self, epoch: int, path: str, volume: float, rate: float) -> None:
        if self._closed:
            return
        if self._worker is None:
            app = QCoreApplication.instance()
            if not app:
                raise RuntimeError("Playback requires a Qt application")
            thread = QThread(app)
            thread.setObjectName("media-supervisor")
            self._worker = thread
            self._supervisor = _Supervisor(self._launch)
            self._supervisor.moveToThread(thread)
            self._supervisor.messageReceived.connect(self._receive)
            self._dispatch.connect(self._supervisor.send)
            self._stop.connect(self._supervisor.close)
            self.destroyed.connect(self._supervisor.close)
            thread.finished.connect(self._supervisor.deleteLater)
            thread.finished.connect(self._finished)
            thread.finished.connect(thread.deleteLater)
            app.aboutToQuit.connect(self.shutdown)
            thread.start()
        self._epoch = epoch
        self.command(epoch, "open", path=path, volume=volume, rate=rate)

    def command(self, epoch: int, action: str, **fields: object) -> None:
        if self.running and not self._closed and epoch == self._epoch:
            if action == "preview":
                self._binding += 1
                fields["binding"] = self._binding
            self._dispatch.emit(dict(type=action, epoch=epoch, **fields))

    @Slot(dict)
    def _receive(self, message: dict) -> None:
        if self._closed or message["epoch"] != self._epoch:
            return
        if message["type"] == "preview_error":
            if message.get("binding") == self._binding:
                self.previewFailed.emit(self._epoch, str(message.get("error", "preview")))
        else:
            self.stateChanged.emit(message)

    @Slot()
    def shutdown(self) -> None:
        if not self._closed:
            self._closed = True
            if self.running:
                self._stop.emit()
            else:
                self.finished.emit()

    def wait_for_shutdown(self) -> None:
        """Drain on final application teardown, even after Qt event delivery has ended."""
        self.shutdown()
        if self._worker:
            self._worker.wait()

    @Slot()
    def _finished(self) -> None:
        self._worker = None
        self.finished.emit()
