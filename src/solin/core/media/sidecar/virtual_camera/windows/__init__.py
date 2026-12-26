"""Publish borrowed main-mix NV12 planes to a per-session DirectShow ring."""

import logging
import os
import sys
from contextlib import ExitStack
from secrets import randbits
from threading import Lock
from time import monotonic
from typing import Any

from ...runtime import CANVAS, OUTPUT_DIVISOR, OUTPUT_FPS, Runtime
from ..health import Observe, OutputFailure, Progress
from .transport import Endpoint, Layout, Ring, pipe_name


class Publisher:
    """One callback per ring. Retired callbacks cannot reach another generation."""

    def __init__(self, runtime: Runtime, ring: Ring) -> None:
        self._ffi = runtime.ffi
        self._ring: Ring | None = ring
        self._lock = Lock()
        self._progress = Progress()
        self._error = ""

    def ready(self, now: float) -> bool:
        with self._lock:
            return self._progress.ready(now, self._error)

    def retire(self) -> None:
        with self._lock:
            self._ring = None

    def publish(self, _param: Any, frame: Any) -> None:
        with self._lock:
            if self._ring is None:
                return
            try:
                ffi = self._ffi
                if frame.data[0] == ffi.NULL or frame.data[1] == ffi.NULL:
                    raise ValueError("Missing NV12 plane")
                y_stride, uv_stride = frame.linesize[0], frame.linesize[1]
                height = CANVAS[1]
                y = memoryview(ffi.buffer(frame.data[0], y_stride * height))
                uv = memoryview(ffi.buffer(frame.data[1], uv_stride * (height // 2)))
                self._ring.write(y, y_stride, uv, uv_stride, frame.timestamp)
                self._progress.delivered(monotonic())
                self._error = ""
            except Exception:  # noqa: BLE001 - never unwind through a native video callback
                if not self._error:
                    logging.exception("Cannot publish virtual camera frame")
                self._error = "output_frame_write_failed"


def open_windows(runtime: Runtime, stack: ExitStack) -> Observe:
    if sys.platform != "win32":
        raise RuntimeError("The DirectShow producer requires Windows")
    from .broker import serve
    from .win32 import mapping, session_id, user_sid

    sid, session = user_sid(), session_id(os.getpid())
    layout = Layout(*CANVAS)
    generation = randbits(62) or 1
    path, buffer = stack.enter_context(mapping(sid, layout.size))
    publisher = Publisher(runtime, Ring(buffer, layout, generation))
    endpoint = Endpoint(path, layout, generation, OUTPUT_FPS)
    workers = stack.enter_context(serve(pipe_name(sid, session), sid, session, endpoint))

    # The mix already has the required format. A null conversion borrows it
    # unchanged and avoids the binding's intermediate Python bytes per plane.
    ffi, lib = runtime.ffi, runtime.lib
    callback = ffi.callback("raw_video_callback_t", publisher.publish)
    lib.obs_add_raw_video_callback2(ffi.NULL, OUTPUT_DIVISOR, callback, ffi.NULL)
    stack.callback(lib.obs_remove_raw_video_callback, callback, ffi.NULL)
    # Drain in-flight writes before removal, which can wait on the video thread.
    stack.callback(publisher.retire)

    def observe(now: float) -> bool:
        if not all(worker.is_alive() for worker in workers):
            raise OutputFailure("output_broker_unavailable")
        return publisher.ready(now)

    return observe
