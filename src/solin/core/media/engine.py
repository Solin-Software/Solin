"""Asynchronous transport for one profile. Only control messages cross the Qt boundary."""

import logging
import math
import os
import sys
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from time import monotonic
from typing import LiteralString

from PySide6.QtCore import QCoreApplication, QObject, QProcess, QThread, QTimer, Signal, Slot
from PySide6.QtGui import QImage

from solin.core.cameras.diagnostics import CaptureIssue
from solin.core.diagnostics import report
from solin.core.releases.runtime import is_packaged

from . import protocol
from .cache import PlaybackLease
from .catalog import MediaCatalog
from .deletion import MediaDeletionError
from .diagnostics import MediaSource
from .frames import FrameInbox, FramePublisher
from .framing import ImageTransform

_LOG = logging.getLogger(__name__)
# One bounded scene snapshot can share the pipe with transport commands.
_MAX_PENDING = protocol.MAX_FRAME_BYTES + 256 * 1024


def _launch() -> tuple[str, ...]:
    if is_packaged():
        return sys.executable, protocol.SIDECAR_ARGUMENT
    return sys.executable, "-m", "solin.core.media.sidecar"


@dataclass(frozen=True, slots=True)
class _Dispatch:
    serial: int
    source: MediaSource


class _Supervisor(QObject):
    messageReceived = Signal(dict)

    def __init__(self, launch: Sequence[str], downloads: MediaCatalog | None, frames: FrameInbox):
        super().__init__()
        self._publisher = FramePublisher(frames)
        self._downloads = downloads
        self._leases: dict[tuple[str, int], PlaybackLease] = {}
        self._dispatched: dict[str, _Dispatch] = {}
        self._background: int | None = None
        self._meeting: int | None = None
        self._trim_epoch: int | None = None
        self._camera_issues: dict[str, CaptureIssue] = {}
        self.process = QProcess(self)
        self.process.setProgram(launch[0])
        self.process.setArguments(list(launch[1:]))
        # Native libraries can write full media paths and camera URLs directly to stderr.
        if os.environ.get("SOLIN_MEDIA_STDERR") == "1":
            self.process.setProcessChannelMode(QProcess.ProcessChannelMode.ForwardedErrorChannel)
        else:
            self.process.setStandardErrorFile(QProcess.nullDevice())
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
        self._targets: dict[str, dict] = {}
        self._idle: dict | None = None
        self._composition: dict | None = None
        self._proposal: dict | None = None
        self._preparing: dict[int, dict] = {}
        self.retry = QTimer(self, singleShot=True, interval=500)
        self.retry.timeout.connect(self._start)

    @Slot(object)
    def send(self, command: dict) -> None:
        if self.closing:
            return
        action = command["type"]
        persistent = action in protocol.PROGRAM_COMMANDS
        if action == "meeting" and command["operation"] == "audio":
            if self.ready and command["serial"] == self._meeting:
                self._write(command)
            return
        if action == "meeting":
            self.pending = [item for item in self.pending if item["type"] != "meeting"]
            self._meeting = command["serial"]
            if command["operation"] == "stop" and not self.ready:
                self._meeting = None
                self.messageReceived.emit(dict(type="meeting_state", serial=command["serial"], state="idle"))
                return
        elif action == "trim":
            epoch = command["epoch"]
            if command["operation"] == "open":
                self._trim_epoch = epoch
            elif self._trim_epoch != epoch:
                return
        elif action == "background_open":
            self._background = command["serial"]
            self.pending = [item for item in self.pending if item["type"] != "background_open"]
        elif action == "background_update":
            if self._background != command["serial"]:
                return
            if not self.ready:
                for item in self.pending:
                    if item["type"] == "background_open":
                        item.update(command | {"type": "background_open"})
                        if command.get("fadeMs") == 0:
                            self.pending.remove(item)
                            self._background_event(item["serial"], "stopped")
                        break
                return
        elif action in protocol.OPEN_COMMANDS:
            self.epoch = command["epoch"]
            self.pending = [item for item in self.pending if item["type"] in protocol.PROGRAM_COMMANDS]
        elif not persistent and self.epoch != command["epoch"]:
            return
        if action in protocol.PERSISTENT_SURFACES:
            target = protocol.surface_target(command)
            if command["endpoint"]:
                self._targets[target] = command
            else:
                self._targets.pop(target, None)
        if self.ready:
            self._write(command)
            if action == "open_content":
                self.publish()
            return
        if action == "stop":
            # A stopped upload still needs a matching terminal acknowledgement.
            was_content = any(item["type"] == "open_content" for item in self.pending)
            self.pending = [
                item
                for item in self.pending
                if item["type"] in protocol.PROGRAM_COMMANDS or item["type"] == "open_content"
            ]
            if was_content:
                self.pending.append(command)
            return
        if not (persistent or action in protocol.OPEN_COMMANDS or self.pending):
            return
        if action in protocol.SURFACE_COMMANDS:
            target = protocol.surface_target(command)
            self.pending = [
                item
                for item in self.pending
                if item["type"] != action or protocol.surface_target(item) != target
            ]
            if not command["endpoint"]:
                return
        elif action in ("rate", "volume", "seek", "monitor_audio"):
            self.pending = [item for item in self.pending if item["type"] != action]
        if action == "trim":
            if command["operation"] == "stop":
                self.pending = [item for item in self.pending if item["type"] != "trim"]
                self._trim_epoch = None
                return
            protocol.queue_trim(self.pending, command)
        else:
            self.pending.append(command)
        if len(self.pending) > 128:
            self._fail("backpressure")
            return
        if not self.retry.isActive() and self.process.state() == QProcess.ProcessState.NotRunning:
            self._start()

    @Slot()
    def publish(self) -> None:
        if self.closing or not self.ready:
            return
        try:
            command = self._publisher.publish()
        except (MemoryError, OSError, ValueError, RuntimeError):
            _LOG.exception("Cannot publish content frame")
            self._fail("frame")
            return
        if command:
            self._write(command)

    @Slot()
    def _start(self) -> None:
        if self.closing or not self.pending:
            return
        self.failed = False
        self.buffer.clear()
        self._camera_issues.clear()
        report("libobs.starting")
        self.timeout.start(20000)
        self.process.start()

    def _write(self, command: dict) -> None:
        # Resolve at dispatch, including opens queued during startup. Never replace a live decoder.
        if command["type"] == "idle":
            self._preparing[command["revision"]] = command
        elif command["type"] in ("open", "background_open") or (
            command["type"] == "trim" and command["operation"] == "open"
        ):
            foreground = command["type"] == "open"
            serial = command["serial"] if command["type"] == "background_open" else command["epoch"]
            if foreground:
                self._publisher.reset()
            lane = command["type"]
            lease = PlaybackLease()
            try:
                path = lease.acquire(self._downloads, command["path"], checksum=command.pop("checksum", ""))
            except MediaDeletionError as exc:
                MediaSource.classify(command["path"]).failed("media.open_rejected", reason=exc.reason)
                self._reject_open(lane, serial, exc.reason.value)
                return
            self._dispatched[lane] = _Dispatch(
                serial, MediaSource.classify(path, cached=path != command["path"])
            )
            if lease.pinned:
                self._leases[lane, serial] = lease
                command = command | {"path": path, "leased": True}
        elif command["type"] == "open_content":
            self._dispatched["open"] = _Dispatch(command["epoch"], MediaSource())
            self._publisher.reset(command["epoch"])
        try:
            data = protocol.encode(command)
        except ValueError:
            if command["type"] != "scenes":
                self._fail("invalid_request")
                return
            # Device hints are optional and outside the persisted document budget.
            command = command | {"automaticModes": {}}
            try:
                data = protocol.encode(command)
            except ValueError:
                self.messageReceived.emit(
                    dict(type="scene_result", serial=command["serial"], error="invalid_request")
                )
                return
        if command["type"] == "scenes":
            self._proposal = command
            if not protocol.has_composition(command) or (
                self._composition and self._composition.get("programId") and not command.get("programId")
            ):
                # Never restore retired captures, even if detachment was interrupted.
                self._composition = None
        if self.process.bytesToWrite() > _MAX_PENDING or self.process.write(data) != len(data):
            self._fail("backpressure")

    def _reject_open(self, lane: str, serial: int, reason: str) -> None:
        # A rejected replacement still owns the channel. Retire its previous decoder
        # without sending the reserved path or interrupting unrelated channels.
        previous = self._dispatched.pop(lane, None)
        if lane == "background_open":
            if previous is not None:
                self._write(
                    dict(
                        type="background_update",
                        epoch=0,
                        serial=previous.serial,
                        fadeMs=0,
                        fadeStart=monotonic(),
                    )
                )
            self._background_event(serial, "error")
            return
        trim = lane == "trim"
        if previous is not None:
            stop = dict(type="trim", operation="stop") if trim else dict(type="stop")
            self._write(stop | {"epoch": previous.serial})
        if trim:
            self._trim_epoch = None
        self.messageReceived.emit(
            dict(
                type="trim_state" if trim else "state",
                epoch=serial,
                state="error",
                error=reason,
                audioSilent=False,
                videoWidth=0,
                videoHeight=0,
                position=0,
                duration=0,
            )
        )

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

    def _background_event(self, serial: int, state: str) -> None:
        if type(serial) is not int or state not in ("playing", "stopped", "ended", "error"):
            raise ValueError("Invalid background audio state")
        terminal = state != "playing"
        if terminal and (lease := self._leases.pop(("background_open", serial), None)):
            lease.release()
        if serial == self._background:
            if state == "error" and (active := self._dispatched.get("background_open")):
                active.source.failed("background.failed")
            if terminal:
                self._background = None
            self.messageReceived.emit(dict(type="background_state", serial=serial, state=state))

    def _handle(self, message: dict) -> None:
        kind = message["type"]
        if not self.ready:
            if kind != "hello" or message["version"] != protocol.VERSION:
                self._fail("protocol")
                return
            if message["available"] is not True:
                self._fail("runtime")
                return
            self.timeout.stop()
            self.ready = True
            report("libobs.ready", pid=self.process.processId())
            self.heartbeat.start()
            pending, self.pending = self.pending, []
            # Rehydrate confirmed backgrounds and live windows after an explicit restart.
            if self._idle and not any(item["type"] == "idle" for item in pending):
                self._write(self._idle)
            for output in self._targets.values():
                if output not in pending:
                    self._write(output)
            if self._composition and not any(item["type"] == "scenes" for item in pending):
                self._write(self._composition)
            for command in pending:
                if self.ready:
                    self._write(command)
            self.publish()
        elif kind in ("scene_result", "scene_status", "program_status", "recording"):
            if kind in ("scene_result", "scene_status") and isinstance(message.get("errors"), dict):
                self._capture_status(message["errors"])
            if kind == "scene_result" and self._proposal and self._proposal["serial"] == message["serial"]:
                proposal, self._proposal = self._proposal, None
                if not message["error"] and protocol.has_composition(proposal):
                    # Private previews and room delivery require fresh session consent.
                    self._composition = (
                        None if proposal.get("roomId") or proposal.get("roomOutput") else proposal
                    )
            self.messageReceived.emit(message)
        elif kind in ("meeting_state", "meeting_levels"):
            if type(message["serial"]) is not int or message["serial"] != self._meeting:
                return
            if kind == "meeting_state":
                state = message["state"]
                if state not in ("starting", "live", "reconnecting", "failed", "idle"):
                    raise ValueError("Invalid meeting state")
                if state in ("failed", "idle"):
                    self._meeting = None
            elif not all(
                type(message[k]) in (int, float) and math.isfinite(message[k])
                for k in ("hall", "program", "gain")
            ):
                raise ValueError("Invalid meeting levels")
            self.messageReceived.emit(message)
        elif kind == "pong":
            self.timeout.stop()
        elif kind == "background_state":
            self._background_event(message["serial"], message["state"])
        elif kind in ("released", "trim_released"):
            # A cancelled analysis may finish after a new epoch starts.
            if type(message["epoch"]) is not int:
                raise ValueError("Invalid playback release")
            lane = "open" if kind == "released" else "trim"
            if lease := self._leases.pop((lane, message["epoch"]), None):
                lease.release()
        elif kind == "frame_done":
            self._publisher.acknowledge(message["epoch"])
            self.publish()
        elif kind == "idle_failed":
            if self._idle and message.get("revision") == self._idle["revision"]:
                self._idle = None
                self.messageReceived.emit(message)
        elif kind == "idle_applied":
            revision = message["revision"]
            if type(revision) is not int or not isinstance(message["error"], str):
                raise ValueError("Invalid idle acknowledgement")
            requested = self._preparing.pop(revision, None)
            if requested is not None:
                if not message["error"]:
                    self._idle = requested
                elif requested is self._idle:
                    # Rehydration failed after a restart. The GUI has no pending selection.
                    self._idle = None
                    message = message | {"type": "idle_failed"}
                self.messageReceived.emit(message)
        elif kind == "surface_error" and message.get("target"):
            target = message["target"]
            active = self._targets.get(target)
            if active and active["binding"] == message.get("binding"):
                del self._targets[target]
                self.messageReceived.emit(message)
        elif kind in ("state", "surface_error", "trim_state", "trim_surface_error"):
            trim = kind.startswith("trim_")
            if message["epoch"] != (self._trim_epoch if trim else self.epoch):
                return
            if kind in ("state", "trim_state") and (
                message["state"]
                not in ("playing", "paused", "opening", "buffering", "ended", "stopped", "error")
                or not isinstance(message["error"], str)
                or type(message["audioSilent"]) is not bool
                or (message["audioSilent"] and message["state"] != "playing")
                or any(
                    type(message[key]) is not int or not 0 <= message[key] <= 65535
                    for key in ("videoWidth", "videoHeight")
                )
                or bool(message["videoWidth"]) != bool(message["videoHeight"])
                or any(type(message[key]) is not int or message[key] < 0 for key in ("duration", "position"))
            ):
                raise ValueError("Invalid playback state")
            if kind in ("state", "trim_state") and message["state"] in ("stopped", "error", "ended"):
                if message["state"] == "error" and (
                    active := self._dispatched.get("trim" if trim else "open")
                ):
                    active.source.failed("trim.failed" if trim else "playback.failed")
                if trim:
                    self._trim_epoch = None
                else:
                    self._publisher.reset()
            self.messageReceived.emit(message)

    def _capture_status(self, errors: dict[str, object]) -> None:
        # Snapshots repeat on layout changes. Camera IDs are only used in memory.
        issues = {key: CaptureIssue.sanitize(value) for key, value in errors.items()}
        for key, issue in issues.items():
            if self._camera_issues.get(key) != issue:
                report("camera.issue", level=logging.WARNING, reason=issue)
        cleared = len(self._camera_issues.keys() - issues.keys())
        if cleared:
            report("camera.issues_cleared", count=cleared)
        self._camera_issues = issues

    @Slot()
    def _deadline(self) -> None:
        if self.closing:
            self.process.kill()
        else:
            self._fail("timeout")

    def _fail(self, reason: LiteralString) -> None:
        if self.closing or self.failed:
            return
        self.failed = True
        report(f"libobs.failed.{reason}", level=logging.ERROR)
        self._publisher.close()
        self.ready = False
        self.heartbeat.stop()
        self.timeout.stop()
        for item in [*self._preparing.values(), *self.pending]:
            if item["type"] == "idle":
                self.messageReceived.emit(dict(type="idle_applied", revision=item["revision"], error=reason))
        self._preparing.clear()
        self._proposal = None
        if self._meeting is not None:
            self.messageReceived.emit(dict(type="meeting_state", serial=self._meeting, state="failed"))
            self._meeting = None
        if self._background is not None:
            self.messageReceived.emit(dict(type="background_state", serial=self._background, state="offline"))
            self._background = None
        if self._trim_epoch is not None:
            self.messageReceived.emit(
                dict(type="trim_state", epoch=self._trim_epoch, state="error", error=reason)
            )
            self._trim_epoch = None
        self.messageReceived.emit(dict(type="scene_offline", error=reason))
        self.pending.clear()
        self.messageReceived.emit(
            dict(
                type="state",
                epoch=self.epoch,
                state="error",
                error=reason,
                audioSilent=False,
                videoWidth=0,
                videoHeight=0,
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
        code = self.process.exitCode()
        if self.closing and not code and self.process.exitStatus() == QProcess.ExitStatus.NormalExit:
            report("libobs.stopped")
        else:
            report("libobs.exited", level=logging.WARNING, exit_code=code)
        self._publisher.close()
        for lease in self._leases.values():
            lease.release()
        self._leases.clear()
        self._dispatched.clear()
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


class TrimChannel(QObject):
    """A private transport. It cannot select program outputs or own the shared process."""

    stateChanged = Signal(dict)
    previewFailed = Signal(int, str)

    requested = Signal(object)

    def __init__(self, parent: QObject):
        super().__init__(parent)
        self._epoch = -1
        self._binding = 0

    def open(
        self,
        epoch: int,
        path: str,
        *,
        start_trim_ticks: int,
        end_trim_ticks: int,
        base_duration_ticks: int = 0,
        checksum: str = "",
    ) -> None:
        if epoch <= self._epoch:
            return
        self._epoch = epoch
        self.requested.emit(
            dict(
                type="trim",
                epoch=epoch,
                operation="open",
                path=path,
                startTrimTicks=start_trim_ticks,
                endTrimTicks=end_trim_ticks,
                baseDurationTicks=base_duration_ticks,
                checksum=checksum,
            )
        )

    def command(self, epoch: int, action: str, **fields: object) -> None:
        if epoch != self._epoch or action not in protocol.TRIM_CONTROLS:
            return
        if action == "preview":
            self._binding += 1
            fields["binding"] = self._binding
        self.requested.emit(dict(type="trim", epoch=epoch, operation=action, **fields))

    def receive(self, message: dict) -> None:
        if message["epoch"] != self._epoch:
            return
        if message["type"] == "trim_state":
            self.stateChanged.emit(message)
        elif message.get("binding") == self._binding:
            self.previewFailed.emit(self._epoch, message["error"])


class PlaybackEngine(QObject):
    """Lazy sidecar. The supervisor owns all pipes, timeouts and native process cleanup."""

    stateChanged = Signal(dict)
    backgroundChanged = Signal(int, str)
    meetingOutputState = Signal(str)
    meetingLevels = Signal(float, float, float)
    sceneEvent = Signal(dict)
    editorFailed = Signal(str)
    idleApplied = Signal(int, str)
    idleFailed = Signal(int, str)
    previewFailed = Signal(int, str)
    outputFailed = Signal(int, str, str)
    finished = Signal()
    _dispatch = Signal(object)
    _framePending = Signal()
    _stop = Signal()

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        launch: Sequence[str] | None = None,
        downloads: MediaCatalog | None = None,
    ):
        super().__init__(parent)
        self._downloads = downloads
        self.trim = TrimChannel(self)
        self.trim.requested.connect(self._send_trim)
        self._launch = tuple(launch or _launch())
        self._worker: QThread | None = None
        self._closed = False
        self._epoch = -1
        self._meeting_serial = 0
        self._last_background = -1
        self._background: int | None = None
        self._frames = FrameInbox()
        self._binding = 0
        self._bindings: dict[str, int] = {}

    @property
    def running(self) -> bool:
        return self._worker is not None

    def open(
        self,
        epoch: int,
        path: str,
        volume: float,
        rate: float,
        *,
        start_paused: bool = False,
        monitor_audio: bool = False,
        start_trim_ticks: int = 0,
        end_trim_ticks: int = 0,
        base_duration_ticks: int = 0,
        checksum: str = "",
    ) -> None:
        """Open at the clip in point, optionally silent and paused until play.

        Trim offsets and the saved duration use 100 ns ticks. A nonzero end offset
        with a known base fixes the out point. Seek and state use clip-relative milliseconds.
        """
        self._open(
            epoch,
            "open",
            path=path,
            volume=volume,
            rate=rate,
            startPaused=start_paused,
            monitorAudio=monitor_audio,
            startTrimTicks=start_trim_ticks,
            endTrimTicks=end_trim_ticks,
            baseDurationTicks=base_duration_ticks,
            checksum=checksum,
        )

    @Slot(object)
    def start_meeting_output(self, settings: protocol.MeetingOutputSettings) -> None:
        self._meeting_serial += 1
        self.command(0, "meeting", operation="start", serial=self._meeting_serial, settings=asdict(settings))

    def adjust_meeting_audio(self, audio: protocol.HallAudio) -> None:
        self.command(0, "meeting", operation="audio", serial=self._meeting_serial, audio=asdict(audio))

    @Slot()
    def stop_meeting_output(self) -> None:
        if self._meeting_serial:
            self._meeting_serial += 1
            self.command(0, "meeting", operation="stop", serial=self._meeting_serial)

    def background_open(
        self, serial: int, path: str, volume: float, muted: bool, *, fade_ms: int | None = None
    ) -> None:
        """Replace only the music decoder. Include startup in any remaining stop budget."""
        if self._closed or type(serial) is not int or not self._last_background < serial < 2**31:
            return
        self._last_background = self._background = serial
        fade = {} if fade_ms is None else dict(fadeMs=fade_ms, fadeStart=monotonic())
        self.command(0, "background_open", serial=serial, path=path, volume=volume, muted=muted, **fade)

    def background_volume(self, serial: int, volume: float) -> None:
        self._background_update(serial, volume=volume)

    def background_mute(self, serial: int, muted: bool) -> None:
        self._background_update(serial, muted=muted)

    def background_stop(self, serial: int, fade_ms: int) -> None:
        self._background_update(serial, fadeMs=fade_ms, fadeStart=monotonic())

    def _background_update(self, serial: int, **changes: object) -> None:
        if type(serial) is int and serial == self._background:
            self.command(0, "background_update", serial=serial, **changes)

    def open_content(self, epoch: int, *, framing: ImageTransform | None = None) -> None:
        """Open a stream, or a still with its initial placement on the first upload."""
        self._open(epoch, "open_content", framing=protocol.encode_framing(framing))

    def submit_frame(self, epoch: int, image: QImage) -> None:
        """Keep the latest implicitly shared image for the active content epoch."""
        if self._frames.submit(epoch, image):
            self._framePending.emit()

    def _open(self, epoch: int, action: str, **fields: object) -> None:
        if self._closed or type(epoch) is not int or epoch <= self._epoch:
            return
        self._ensure_worker()
        self._epoch = epoch
        self._bindings.pop("", None)
        self._frames.reset(epoch if action == "open_content" else None)
        self.command(epoch, action, **fields)

    @Slot(object)
    def _send_trim(self, message: dict) -> None:
        if not self._closed:
            self._ensure_worker()
            self._dispatch.emit(message)

    def _ensure_worker(self) -> None:
        if self._worker is None:
            app = QCoreApplication.instance()
            if not app:
                raise RuntimeError("Playback requires a Qt application")
            thread = QThread(app)
            thread.setObjectName("media-supervisor")
            self._worker = thread
            self._supervisor = _Supervisor(self._launch, self._downloads, self._frames)
            self._supervisor.moveToThread(thread)
            self._supervisor.messageReceived.connect(self._receive)
            self._dispatch.connect(self._supervisor.send)
            self._framePending.connect(self._supervisor.publish)
            self._stop.connect(self._supervisor.close)
            self.destroyed.connect(self._supervisor.close)
            thread.finished.connect(self._supervisor.deleteLater)
            thread.finished.connect(self._finished)
            thread.finished.connect(thread.deleteLater)
            app.aboutToQuit.connect(self.shutdown)
            thread.start()

    def set_idle(self, revision: int, path: str, kind: str) -> None:
        self.command(0, "idle", revision=revision, path=path, kind=kind)

    def command(self, epoch: int, action: str, **fields: object) -> None:
        persistent = action in protocol.PROGRAM_COMMANDS
        if persistent and not self._closed:
            self._ensure_worker()
        if self.running and not self._closed and (persistent or epoch == self._epoch):
            command = dict(type=action, epoch=epoch, **fields)
            if action == "stop":
                self._frames.reset()
                self._bindings.pop("", None)
            if action in protocol.SURFACE_COMMANDS:
                target = protocol.surface_target(command)
                if command["endpoint"]:
                    self._binding += 1
                    self._bindings[target] = self._binding
                    command["binding"] = self._binding
                elif self._bindings.pop(target, None) is None:
                    return
            self._dispatch.emit(command)

    @Slot(dict)
    def _receive(self, message: dict) -> None:
        if self._closed:
            return
        if message["type"] in ("trim_state", "trim_surface_error"):
            self.trim.receive(message)
            return
        if message["type"] in ("meeting_state", "meeting_levels"):
            if message["serial"] == self._meeting_serial:
                if message["type"] == "meeting_state":
                    self.meetingOutputState.emit(message["state"])
                else:
                    self.meetingLevels.emit(message["hall"], message["program"], message["gain"])
            return
        if message["type"] == "background_state":
            if message["serial"] == self._background:
                if message["state"] != "playing":
                    self._background = None
                self.backgroundChanged.emit(message["serial"], message["state"])
            return
        if message["type"] in (
            "scene_result",
            "scene_offline",
            "scene_status",
            "program_status",
            "recording",
        ):
            self.sceneEvent.emit(message)
            return
        if message["type"] == "idle_failed":
            self.idleFailed.emit(message["revision"], message["error"])
            return
        if message["type"] == "idle_applied":
            self.idleApplied.emit(message["revision"], message["error"])
            return
        audience = message["type"] == "surface_error" and message.get("target")
        if not audience and message["epoch"] != self._epoch:
            return
        if message["type"] == "surface_error":
            target = message.get("target")
            if not isinstance(target, str) or target not in self._bindings:
                return
            if message.get("binding") != self._bindings[target]:
                return
            del self._bindings[target]
            reason = str(message.get("error", "surface_unavailable"))
            if target == protocol.EDITOR:
                self.editorFailed.emit(reason)
            elif target.startswith(protocol.FEED_PREFIX):
                self.sceneEvent.emit(dict(type="feed_failed", target=target, error=reason))
            elif target:
                self.outputFailed.emit(max(0, self._epoch), target, reason)
            else:
                self.previewFailed.emit(self._epoch, reason)
        else:
            if message["state"] in ("stopped", "error", "ended"):
                self._frames.reset()
                self._bindings.pop("", None)
            self.stateChanged.emit(message)

    @Slot()
    def shutdown(self) -> None:
        if not self._closed:
            self._closed = True
            self._frames.reset()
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
