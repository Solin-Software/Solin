"""Supervised libobs process. Only the control thread writes protocol messages."""

import logging
import sys
from dataclasses import dataclass
from queue import Empty, SimpleQueue
from threading import Thread
from time import monotonic
from typing import BinaryIO

from solin.core.media import protocol
from solin.platform.scheduling import prefer_deadlines

from .background import IdleChannel, IdleFailure, Prepared
from .background_audio import BackgroundAudio, BackgroundReply
from .meeting_output import MeetingCommands, MeetingReply
from .player import POSITION_INTERVAL, Player
from .recording_commands import RecordingCommands, RecordingReply
from .runtime import Runtime
from .scene_commands import SceneCommands, SceneReply
from .surface import Surface
from .trim import TrimPreview, TrimReply
from .virtual_camera import VirtualCamera
from .window_capture import discover


@dataclass(frozen=True)
class _SurfaceError:
    target: str
    binding: int
    reason: str


@dataclass(frozen=True)
class _Released:
    epoch: int


type _Inbox = SimpleQueue[
    dict
    | _Released
    | BackgroundReply
    | TrimReply
    | _SurfaceError
    | MeetingReply
    | RecordingReply
    | SceneReply
    | Prepared
    | IdleFailure
    | None
]


def _read(stream: BinaryIO, inbox: _Inbox) -> None:
    try:
        while message := protocol.read_message(stream):
            if message["type"] == "shutdown":
                break
            inbox.put(message)
    except (EOFError, OSError, ValueError, RecursionError):
        logging.exception("Invalid control stream")
    finally:
        inbox.put(None)


class Control:
    def __init__(self, runtime: Runtime, output: BinaryIO):
        self._output = output
        self._inbox: _Inbox = SimpleQueue()
        self._meeting = MeetingCommands(runtime, self._inbox.put)
        self._player = Player(
            runtime,
            meeting=self._meeting.foreground,
            on_release=lambda epoch: self._inbox.put(_Released(epoch)),
        )
        self._surfaces: dict[str, tuple[int, Surface]] = {}
        self._trim = TrimPreview(runtime, self._inbox.put)
        self._music = BackgroundAudio(runtime, self._inbox.put, self._meeting.background)
        self._idle = IdleChannel(runtime, self._player.graph, self._inbox.put, self._send)
        self._scenes = SceneCommands(self._player.graph, self._inbox.put, windows=lambda: discover(runtime))
        self._camera = VirtualCamera(runtime)
        self._recording = RecordingCommands(runtime, self._inbox.put)
        self._camera_enabled = False
        self._camera_due: float | None = None
        self._health: tuple[str, str] = ("off", "")
        self._epoch = -1
        self._last: dict | None = None
        self._position_due = 0.0

    def _send(self, message: dict) -> None:
        protocol.write_message(self._output, message)

    def _check_camera(self) -> None:
        state = self._camera.poll(), self._camera.error
        self._camera_due = None if state[0] in ("off", "failed") else monotonic() + 0.5
        if state != self._health:
            self._health = state
            self._send(dict(type="program_status", state=state[0], error=state[1]))

    def _camera_enabled_changed(self, enabled: bool) -> None:
        if enabled == self._camera_enabled:
            return
        self._camera_enabled = enabled
        if enabled:
            self._camera.start()
        else:
            self._camera.stop()
        self._check_camera()

    def _detach(self, target: str) -> None:
        current = self._surfaces.pop(target, None)
        if current is not None:
            current[1].close()
            self._player.set_rendering(self._player.graph.rendering)

    def _detach_all(self) -> None:
        for target in tuple(self._surfaces):
            self._detach(target)

    def _report(self, event: _SurfaceError) -> None:
        self._send(
            dict(
                type="surface_error",
                epoch=self._epoch,
                target=event.target,
                binding=event.binding,
                error=event.reason,
            )
        )

    def _bind(self, message: dict) -> None:
        try:
            target = protocol.surface_target(message)
        except ValueError:
            logging.warning("Ignoring invalid output identifier")
            return
        endpoint = message.get("endpoint")
        if endpoint == "":
            self._detach(target)
            return
        binding = message.get("binding")
        if type(binding) is not int or binding <= 0:
            return
        self._detach(target)
        feed = target.startswith(protocol.FEED_PREFIX)
        audience = not feed and target not in ("", protocol.EDITOR)
        targets = self._surfaces.keys() - {"", protocol.EDITOR}
        feeds = sum(key.startswith(protocol.FEED_PREFIX) for key in targets)
        if (feed and feeds >= protocol.MAX_FEEDS) or (
            audience and len(targets) - feeds >= protocol.MAX_OUTPUTS
        ):
            self._report(_SurfaceError(target, binding, "output_limit"))
            return
        try:
            width, height = message["width"], message["height"]
            surface = Surface(
                self._player.runtime,
                self._player.graph,
                message["endpoint"],
                width,
                height,
                lambda error: self._inbox.put(_SurfaceError(target, binding, error)),
                audience=audience,
                feed=target if feed else "",
                editor=target == protocol.EDITOR,
                awaiting_scene=audience and message.get("composed") is True,
            )
            self._surfaces[target] = binding, surface
            self._player.set_rendering(self._player.graph.rendering)
        except Exception:  # noqa: BLE001 - a publisher failure must not interrupt audio
            logging.exception("Cannot configure surface")
            self._report(_SurfaceError(target, binding, "surface_unavailable"))

    def _dispatch(self, message: dict) -> None:
        action = message["type"]
        if action == "ping":
            self._send({"type": "pong"})
            return
        if action == "meeting":
            self._meeting.submit(message)
            return
        if action == "recording":
            self._recording.submit(message, self._camera_enabled and self._health[0] == "ready")
            return
        if action == "idle":
            self._idle.request(message)
            return
        if action in protocol.SCENE_COMMANDS:
            if type(message.get("serial")) is int:
                self._scenes.submit(message)
            return
        if action in protocol.PERSISTENT_SURFACES:
            self._bind(message)
            return
        epoch = message.get("epoch")
        if type(epoch) is not int or epoch < 0:
            return
        if action in protocol.OPEN_COMMANDS and epoch > self._epoch:
            self._detach("")
            self._epoch = epoch
        elif action in protocol.OPEN_COMMANDS or epoch != self._epoch:
            return
        if action in protocol.SURFACE_COMMANDS:
            self._bind(message)
            return
        try:
            self._player.command(message)
        except Exception:  # noqa: BLE001 - reject failed commands without poisoning subsequent opens
            logging.exception("Media command failed")
            self._player.fail()
        if action == "frame":
            self._send(dict(type="frame_done", epoch=epoch))

    def _publish(self, *, periodic: bool) -> None:
        if self._epoch < 0:
            self._idle.reconcile()
            return
        self._player.report_meeting()
        state = self._player.snapshot(self._epoch)
        if state["state"] in ("stopped", "ended", "error"):
            self._detach("")
        if state["state"] not in ("opening", "buffering") or state["videoWidth"]:
            self._player.graph.route(not state["videoWidth"])
            if state["videoWidth"] and (
                not self._last or not self._last["videoWidth"] or state["epoch"] != self._last["epoch"]
            ):
                self._player.set_rendering(self._player.graph.rendering)
        self._idle.reconcile()
        if state != self._last:
            # Faster audio sampling should only increase IPC traffic on an activity edge.
            now = monotonic()
            if (
                periodic
                and self._player.monitoring
                and self._last
                and now < self._position_due
                and state == self._last | {"position": state["position"]}
            ):
                return
            self._send(state)
            self._last = state
            self._position_due = now + POSITION_INTERVAL

    def run(self, stream: BinaryIO) -> None:
        reader = Thread(target=_read, args=(stream, self._inbox), name="media-input", daemon=True)
        reader.start()
        due: float | None = None
        try:
            while True:
                # A continuous stream of controls must not postpone native acknowledgements or EOF.
                interval = self._player.interval
                now = monotonic()
                if self._camera_due is not None and now >= self._camera_due:
                    self._check_camera()
                    now = monotonic()
                if self._recording.due is not None and now >= self._recording.due:
                    self._recording.check()
                if interval is None:
                    due = None
                else:
                    if now < self._position_due and self._player.monitoring:
                        interval = min(interval, self._position_due - now)
                    due = min(due, now + interval) if due is not None else now + interval
                # Health checks must not wake a paused decoder or depend on IPC traffic.
                wake = min(
                    (t for t in (due, self._camera_due, self._recording.due) if t is not None), default=None
                )
                timeout = wake - now if wake is not None else None
                try:
                    if timeout is not None and timeout <= 0:
                        raise Empty
                    event = self._inbox.get(timeout=timeout)
                except Empty:
                    if due is None or monotonic() < due:
                        continue
                    due = None
                    periodic = True
                    try:
                        self._player.sample()
                    except Exception:  # noqa: BLE001 - decoder errors are terminal for this input
                        logging.exception("Playback failed")
                        self._player.fail()
                else:
                    if event is None:
                        break
                    if isinstance(event, _Released):
                        self._send(dict(type="released", epoch=event.epoch))
                        continue
                    if isinstance(event, MeetingReply):
                        self._send(event.message)
                        continue
                    if isinstance(event, RecordingReply):
                        if self._recording.received(event.message):
                            self._send(event.message)
                        continue
                    if isinstance(event, SceneReply):
                        if event.message["type"] == "retire_captures":
                            self._scenes.retire()
                            continue
                        if "preview" in event.message:
                            self._send(event.message)
                            continue
                        if event.message["type"] == "scene_status":
                            event.message.update(self._player.graph.status())
                        if "programId" in event.message and not event.message.get("error"):
                            self._camera_enabled_changed(
                                event.message.get("virtualCamera", bool(event.message["programId"]))
                            )
                            self._player.set_rendering(self._player.graph.rendering)
                        self._send(event.message)
                        self._idle.reconcile()
                        continue
                    if isinstance(event, IdleFailure):
                        self._idle.failed(event)
                        continue
                    if isinstance(event, Prepared):
                        self._idle.finish(event)
                        continue
                    if isinstance(event, _SurfaceError):
                        current = self._surfaces.get(event.target)
                        if current and current[0] == event.binding:
                            self._detach(event.target)
                            self._report(event)
                            self._idle.reconcile()
                        continue
                    if isinstance(event, TrimReply):
                        self._send(event.message)
                        continue
                    if isinstance(event, BackgroundReply):
                        self._send(dict(type="background_state", serial=event.serial, state=event.state))
                        continue
                    if event["type"] == "trim":
                        self._trim.submit(event)
                        continue
                    if event["type"] in protocol.BACKGROUND_COMMANDS:
                        self._music.submit(event)
                        continue
                    self._dispatch(event)
                    periodic = False
                self._publish(periodic=periodic)
        finally:
            try:
                self._meeting.close()
                self._trim.close()
                self._music.close()
                self._recording.close()
                self._camera.close()
                self._scenes.close()
                self._detach_all()
            finally:
                self._idle.close()
                self._player.shutdown()
                self._player.graph.shutdown()


def main() -> int:
    with protocol.reserve_protocol_stream() as output:
        prefer_deadlines()
        try:
            runtime = Runtime()
            runtime.start()
        except Exception as exc:  # noqa: BLE001 - report missing or incompatible runtimes to the supervisor
            logging.exception("Cannot start media runtime")
            protocol.write_message(
                output, dict(type="hello", version=protocol.VERSION, available=False, error=str(exc))
            )
            return 1
        try:
            protocol.write_message(
                output, dict(type="hello", version=protocol.VERSION, available=True, error="")
            )
            Control(runtime, output).run(sys.stdin.buffer)
        finally:
            runtime.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
