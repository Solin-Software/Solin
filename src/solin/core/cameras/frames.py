"""Passive async-frame metadata observation at the public libobs filter boundary."""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import ExitStack
from threading import Lock
from time import monotonic
from typing import Any

from .diagnostics import CaptureIssue

log = logging.getLogger(__name__)
_SOURCE_ID = "solin_video_observer"


class Observers:
    """Own callbacks until the OBS context shuts down, and one filter per observer.

    The size-delimited obs_source_info prefix is the public ABI registration
    mechanism. Frames remain borrowed: the filter returns the identical pointer
    without copying pixels or consuming the source's selected render frame.
    """

    def __init__(self, runtime: Any) -> None:
        import cffi

        self._ob = runtime.ob
        ffi = self._ffi = runtime.ffi
        self._callbacks: dict[int, Callable[[int, int, int], None]] = {}
        head = self._head = cffi.FFI()
        head.cdef("""
            typedef struct obs_source obs_source_t;
            typedef struct obs_data obs_data_t;
            struct frame_head {
                uint8_t *data[8]; uint32_t linesize[8];
                uint32_t width; uint32_t height; uint64_t timestamp;
            };
            struct source_info_head {
                const char *id; int type; uint32_t output_flags;
                const char *(*get_name)(void *);
                void *(*create)(obs_data_t *, obs_source_t *);
                void (*destroy)(void *);
                void *get_width; void *get_height; void *get_defaults;
                void *get_properties; void *update;
                void *activate; void *deactivate; void *show; void *hide;
                void *video_tick; void *video_render;
                struct frame_head *(*filter_video)(void *, struct frame_head *);
            };
        """)
        identifier = head.new("char[]", _SOURCE_ID.encode())

        @head.callback("const char *(void *)")
        def get_name(_data):
            return identifier

        @head.callback("void *(obs_data_t *, obs_source_t *)")
        def create(_settings, source):
            return head.cast("void *", source)

        @head.callback("void (void *)")
        def destroy(data):
            self._callbacks.pop(int(head.cast("uintptr_t", data)), None)

        @head.callback("struct frame_head *(void *, struct frame_head *)")
        def filter_video(data, frame):
            callback = self._callbacks.get(int(head.cast("uintptr_t", data)))
            if callback is not None and frame != head.NULL:
                try:
                    callback(int(frame.width), int(frame.height), int(frame.timestamp))
                except Exception:  # noqa: BLE001 - never cross a C callback boundary
                    log.exception("Could not observe source video metadata")
            return frame

        info: Any = head.new("struct source_info_head *")
        info.id, info.type, info.output_flags = identifier, 1, 5
        info.get_name, info.create, info.destroy = get_name, create, destroy
        info.filter_video = filter_video
        self._owners = (identifier, info, get_name, create, destroy, filter_video)
        lib: Any = runtime.lib
        lib.obs_register_source_s(
            ffi.cast("struct obs_source_info *", int(head.cast("uintptr_t", info))),
            head.sizeof("struct source_info_head"),
        )

    def observe(self, source: Any, callback: Callable[[int, int, int], None]) -> Callable[[], None]:
        ffi = self._ffi

        observer = self._ob.Filter.create(_SOURCE_ID, "solin-frame-observer", {})
        key = int(ffi.cast("uintptr_t", observer._ptr))
        self._callbacks[key] = callback
        try:
            source.add_filter(observer)
        except BaseException:  # noqa: BLE001 - release filter before propagating attachment failure
            self._callbacks.pop(key, None)
            observer.release()
            raise
        closed = False

        def close() -> None:
            nonlocal closed
            if closed:
                return
            # Removal drains native filter callbacks; do not hold their locks.
            source.remove_filter(observer)
            self._callbacks.pop(key, None)
            observer.release()
            closed = True

        return close


FRAME_TIMEOUT = 5.0


class Frames:
    """Track fresh, matching frames during visible time without polling the renderer."""

    def __init__(self, runtime: Any, source: Any, size: tuple[int, int] | None):
        self._lock = Lock()
        self._size = size
        self._since: float | None = None
        self._elapsed = 0.0
        self._timestamp: int | None = None
        self._updating = False
        self._skip = False
        self._mismatch = False
        self._rejected = False
        self.sequence = 0
        with ExitStack() as stack:
            lib, ffi = runtime.lib, runtime.ffi
            handler = lib.obs_source_get_signal_handler(source._ptr)
            for event, callback in ((b"show", self._show), (b"hide", self._hide), (b"update", self._updated)):
                trampoline = ffi.callback("void(void *, calldata_t *)", callback)
                lib.signal_handler_connect(handler, event, trampoline, ffi.NULL)
                stack.callback(lib.signal_handler_disconnect, handler, event, trampoline, ffi.NULL)
            stack.callback(runtime.camera_observers.observe(source, self._receive))
            if source.showing:
                self._show(None, None)
            self._lifetime = stack.pop_all()

    def _show(self, _data, _args):
        with self._lock:
            if self._since is None:
                self._since = monotonic()

    def _hide(self, _data, _args):
        with self._lock:
            if self._since is not None:
                self._elapsed += monotonic() - self._since
                self._since = None

    def _updated(self, _data, _args):
        with self._lock:
            self._updating = False
            # A frame selected before the deferred native update can still arrive.
            self._skip = True

    def _receive(self, width: int, height: int, timestamp: int) -> None:
        with self._lock:
            if self._updating or self._rejected or self._timestamp == timestamp:
                return
            self._timestamp = timestamp
            if self._skip:
                self._skip = False
                return
            self._mismatch = self._size is not None and self._size != (width, height)
            if not self._mismatch:
                self.sequence += 1
                self._elapsed = 0
                if self._since is not None:
                    self._since = monotonic()

    def _failed(self) -> bool:
        duration = self._elapsed + (monotonic() - self._since if self._since is not None else 0)
        return self._rejected or duration >= FRAME_TIMEOUT

    def issue(self) -> CaptureIssue | None:
        with self._lock:
            if not self._failed():
                return None
            if self._rejected or self._updating:
                return CaptureIssue.UPDATE
            return CaptureIssue.MISMATCH if self._mismatch else CaptureIssue.NO_FRAMES

    def update(
        self, source: Any, settings: dict, size: tuple[int, int] | None, *, stalled: int | None = None
    ) -> bool:
        """Reserve a restart only for the same stalled stream, outside native callbacks."""
        with self._lock:
            if stalled is not None and (self.sequence != stalled or self._mismatch or not self._failed()):
                return False
            self._updating = True
            self._rejected = False
            self._mismatch = False
            self._size = size
            self._elapsed = 0
            if self._since is not None:
                self._since = monotonic()
        try:
            source.update(settings)
        except BaseException:
            with self._lock:
                self._rejected = True
            raise
        return True

    def close(self) -> None:
        self._lifetime.close()
