"""Bounded, per-session transport to the local Program publisher."""

import json
import logging
import math
import struct
import subprocess
import sys
from array import array
from collections.abc import Callable
from queue import Full, Queue, ShutDown
from threading import Event, Lock, Thread
from typing import BinaryIO
from urllib.parse import urlsplit

from solin.core.hub.binaries import helper_environment
from solin.core.hub.processes import bind_to_windows_job

from ..protocol import MeetingOutputSettings

_VIDEO = 1
_PCM = 2
_ECHO_DELAY = 3
_HEADER = struct.Struct(">BqI")
_STATES = {"connecting": "starting", "connected": "live", "reconnecting": "reconnecting"}


def publish_command(request: MeetingOutputSettings) -> list[str]:
    request.audio()  # Validate capture settings before starting native resources.
    if not isinstance(request.whip_url, str):
        raise ValueError("Missing publisher endpoint")
    endpoint = urlsplit(request.whip_url)
    if (
        not all(
            isinstance(v, str) and v and "\0" not in v
            for v in (request.bridge, request.token, request.whip_url)
        )
        or endpoint.scheme != "http"
        or endpoint.hostname != "127.0.0.1"
        or endpoint.username is not None
        or not endpoint.port
        or type(request.fec) is not bool
        or type(request.audio_only) is not bool
        or request.hall_feed_mode not in ("none", "system_default", "device")
        or (request.hall_feed_mode == "device" and not request.hall_feed_device)
        or type(request.echo_ref_port) is not int
        or not 0 <= request.echo_ref_port <= 65535
    ):
        raise ValueError("Invalid local meeting publisher settings")
    if not request.audio_only and (
        any(type(n) is not int or n % 2 or not 16 <= n <= 1920 for n in (request.width, request.height))
        or type(request.video_kbps) is not int
        or not 1 <= request.video_kbps <= 20000
    ):
        raise ValueError("Invalid Program encoder settings")
    command = [request.bridge, "publish", "--whip", request.whip_url, "--token", request.token]
    if not request.fec:
        command.append("--no-fec")
    if request.echo_ref_port and request.hall_feed_mode != "none":
        command += [
            "--echo-ref-port",
            str(request.echo_ref_port),
            "--echo-delay-ms",
            str(request.hall_feed_delay_ms),
        ]
    return command


def interleave_stereo(planes: list[bytes], frames: int) -> array[float]:
    left = array("f", planes[0][: frames * 4])
    right = array("f", planes[1][: frames * 4]) if len(planes) > 1 and planes[1] else left
    out = array("f", bytes(8 * frames))
    out[0::2] = left
    out[1::2] = right
    return out


class Bridge:
    """Callbacks never wait for pipe I/O. Old queues cannot reach a replacement process."""

    def __init__(self, changed: Event, state: Callable[[str], None]) -> None:
        self._changed = changed
        self._state = state
        self._queue: Queue[tuple[int, int, bytes]] = Queue(maxsize=120)
        self._lock = Lock()
        self._power = 0.0
        self._samples = 0
        self.failed = False

    def start(self, command: list[str]) -> None:
        self._process = subprocess.Popen(
            command,
            env=helper_environment(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        assert self._process.stdin and self._process.stdout
        self._writer = Thread(target=self._write, args=(self._process.stdin,), name="meeting-writer")
        self._reader = Thread(target=self._read, args=(self._process.stdout,), name="meeting-reader")
        try:
            bind_to_windows_job(self._process)
            self._writer.start()
            self._reader.start()
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        self._queue.shutdown(immediate=True)
        process = self._process
        # Terminate before joining: a stalled reader can hold the stdin lock.
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=0.75)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        for thread in (self._reader, self._writer):
            if thread.ident is not None:
                thread.join()
        if process.stdin:
            process.stdin.close()
        if process.stdout:
            process.stdout.close()

    def set_echo_delay(self, delay_ms: int) -> None:
        self._enqueue(_ECHO_DELAY, 0, struct.pack(">I", delay_ms))

    def video(self, timestamp_ns: int, data: bytes) -> None:
        self._enqueue(_VIDEO, timestamp_ns, data)

    def audio(self, _mix: int, planes: list[bytes], frames: int, timestamp_ns: int) -> None:
        pcm = interleave_stereo(planes, frames)
        if sys.byteorder != "little":
            pcm.byteswap()
        self._enqueue(_PCM, timestamp_ns, pcm.tobytes())

    def _enqueue(self, kind: int, timestamp_ns: int, data: bytes) -> None:
        try:
            self._queue.put_nowait((kind, timestamp_ns, data))
        except Full:
            # Avoid replaying an unbounded backlog of delayed audio.
            self._fail()
        except ShutDown:
            return

    def _fail(self) -> None:
        self.failed = True
        self._changed.set()

    def level(self) -> float:
        with self._lock:
            power, samples = self._power, self._samples
            self._power, self._samples = 0.0, 0
        return 10 * math.log10(power / samples) if samples and power > 0 else float("-inf")

    def _write(self, stream: BinaryIO) -> None:
        try:
            with stream:
                while True:
                    kind, pts, data = self._queue.get()
                    stream.write(_HEADER.pack(kind, pts, len(data)) + data)
                    stream.flush()
                    if kind == _PCM:
                        pcm = array("f", data)
                        if sys.byteorder != "little":
                            pcm.byteswap()
                        power = sum(x * x for x in pcm)
                        with self._lock:
                            self._power += power
                            self._samples += len(pcm)
        except ShutDown:
            return
        except (OSError, ValueError):
            self._fail()

    def _read(self, stream: BinaryIO) -> None:
        try:
            with stream:
                for line in stream:
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(event, dict) or event.get("event") != "state":
                        continue
                    state = str(event.get("state"))
                    if state == "failed":
                        return
                    if state in _STATES:
                        self._state(_STATES[state])
        except OSError:
            logging.debug("Meeting bridge disconnected")
        finally:
            self._fail()
