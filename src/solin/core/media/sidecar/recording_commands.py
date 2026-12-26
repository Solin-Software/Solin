"""Serialize device queries, capture and muxer finalization outside transport control."""

import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from time import monotonic

from .recording import Recorder
from .runtime import Runtime


@dataclass(frozen=True)
class RecordingReply:
    message: dict


class RecordingCommands:
    def __init__(self, runtime: Runtime, deliver: Callable[[RecordingReply], None]):
        self._recorder = Recorder(runtime)
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="program-recording")
        self._deliver = deliver
        self._session = ""
        self._watch = ""
        self.due: float | None = None

    def submit(self, request: dict, ready: bool) -> None:
        self._pool.submit(self._apply, request, ready)

    def check(self) -> None:
        # Only one liveness probe can be in flight, regardless of native latency.
        self.due = None
        self.submit(dict(operation="poll", token=self._watch), True)

    def received(self, message: dict) -> bool:
        if message["operation"] not in ("devices", "audio"):
            self._watch = message["active"]
            self.due = monotonic() + 1 if self._watch else None
        return message["operation"] != "poll" or bool(message["error"] or message.get("warnings"))

    def _apply(self, request: dict, ready: bool) -> None:
        operation = request["operation"]
        token = request["token"]
        result: dict = dict(type="recording", operation=operation, token=token, error="")
        try:
            if operation == "devices":
                result["devices"] = self._recorder.devices()
            elif operation == "start":
                if not ready or self._session:
                    result["error"] = "unavailable"
                else:
                    self._recorder.start(
                        request["path"], request["resolution"], request["microphone"], request["system_audio"]
                    )
                    result["warnings"] = self._recorder.warnings
                    self._session = token
            elif token != self._session or not token:
                result["error"] = "inactive"
            elif operation == "stop":
                self._recorder.stop()
                self._session = ""
            elif operation == "audio":
                result["warnings"] = self._recorder.set_audio(request["microphone"], request["system_audio"])
            elif operation == "poll":
                result["warnings"] = self._recorder.poll()
        except Exception:
            logging.exception("Recording %s failed", operation)
            result["error"] = operation
            if operation in ("poll", "stop", "start"):
                self._session = ""
                self._cleanup()
        self._deliver(RecordingReply(result | {"active": self._session}))

    def _cleanup(self) -> None:
        try:
            self._recorder.close()
        except Exception:
            logging.exception("Could not release the recorder")

    def close(self) -> None:
        self._pool.submit(self._cleanup)
        self._pool.shutdown()
