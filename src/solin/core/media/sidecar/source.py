"""One fresh decoder per play, shared by monitoring and all video surfaces."""

from contextlib import ExitStack
from enum import IntEnum
from pathlib import Path
from threading import Event
from typing import Any

from ..remote import is_remote, valid_url
from .runtime import MEDIA_SOURCE_ID, Runtime, hardware_decode, presentation_input

# Progressive HTTP uses the finite file lifecycle for seeking and terminal EOF.
# Recover interrupted reads within that input, never reconnect after natural EOF.
_PROGRESSIVE_OPTIONS = (
    "reconnect=1 reconnect_streamed=1 reconnect_on_network_error=1 reconnect_delay_max=4 rw_timeout=10000000"
)


def playback_path(path: str) -> str:
    if is_remote(path):
        if not valid_url(path):
            raise ValueError("Invalid media URL")
        return path
    if not path or not Path(path).is_file():
        raise ValueError("Local file unavailable")
    return str(Path(path).absolute())


class State(IntEnum):
    NONE = 0
    PLAYING = 1
    OPENING = 2
    BUFFERING = 3
    PAUSED = 4
    STOPPED = 5
    ENDED = 6
    ERROR = 7


class _MediaProcedures:
    """Reuse fixed storage on the control thread for this decoder's native queries."""

    def __init__(self, runtime: Runtime, source: Any):
        ffi, self.lib = runtime.ffi, runtime.lib
        # The generated binding declares this accessor with a placeholder signature.
        get_handler = ffi.cast(
            "proc_handler_t *(*)(obs_source_t *)",
            ffi.addressof(self.lib, "obs_source_get_proc_handler"),
        )
        self.handler = get_handler(source._ptr)
        if self.handler == ffi.NULL:
            raise RuntimeError("Missing media procedure handler")
        self.buffer = ffi.new("uint8_t[128]")
        self.call = ffi.new(
            "calldata_t *",
            {
                "size": ffi.sizeof("size_t"),
                "fixed_size": ffi.sizeof(self.buffer),
                "dynamic_size": True,  # libobs fixed storage flag
            },
        )
        self.call.stack = self.buffer
        self.result = ffi.new("int64_t *")
        self.size = ffi.sizeof("int64_t")

    def read(self, name: bytes, field: bytes) -> int:
        if not self.lib.proc_handler_call(self.handler, name, self.call) or not self.lib.calldata_get_data(
            self.call, field, self.result, self.size
        ):
            raise RuntimeError("Incompatible Solin media module")
        return int(self.result[0])

    def audio_only(self) -> bool:
        return self.read(b"get_track_selection", b"selection") == 1

    def begin_seek(self) -> None:
        if not self.lib.proc_handler_call(self.handler, b"begin_time_change", self.call):
            raise RuntimeError("Missing presentation clock")

    def presentation_us(self) -> int:
        return self.read(b"get_presentation_time", b"time_us")

    def presented(self) -> bool:
        return self.presentation_us() >= 0


class Source:
    """Observe the first frame before assigning input. Never reuse a previous decoder's texture."""

    def __init__(
        self,
        runtime: Runtime,
        path: str,
        volume: float,
        speed: int,
        *,
        offset: int = 0,
        audio_only: bool = False,
    ):
        self.offset = offset
        self._runtime = runtime
        self._uploaded = Event()
        self._watch = ExitStack()
        self._observing = False
        self._pending = runtime.ffi.NULL
        self._failure: Exception | None = None
        self._speed = speed
        settings = {
            "local_file": "",
            "is_local_file": True,
            "hw_decode": hardware_decode(),
            "restart_on_activate": False,
            "clear_on_media_end": False,
            "speed_percent": speed,
        }
        if is_remote(path):
            settings["ffmpeg_options"] = _PROGRESSIVE_OPTIONS
        with ExitStack() as stack:
            native = self.native = stack.enter_context(
                presentation_input(
                    runtime, MEDIA_SOURCE_ID, "solin-background" if audio_only else "solin-playback", settings
                )
            )
            self.procedures = _MediaProcedures(runtime, native)
            native.volume = volume
            runtime.monitor(native)
            # Monitor backends discard audio without an active reference. No output channel is needed.
            runtime.lib.obs_source_inc_active(native._ptr)
            stack.callback(runtime.lib.obs_source_dec_active, native._ptr)
            runtime.lib.obs_source_inc_showing(native._ptr)
            stack.callback(runtime.lib.obs_source_dec_showing, native._ptr)
            stack.callback(self._unload)
            stack.callback(self._release_pending)
            stack.callback(self._watch.close)
            if not audio_only:
                self.observe(True)
            native.update({"local_file": path, "start_offset_ms": offset})
            self._lifetime = stack.pop_all()

    def observe(self, enabled: bool) -> None:
        """Keep one selected frame while hidden, then yield consumption to the scene."""
        if self._observing == enabled:
            return
        if enabled:
            ob = self._runtime.ob
            handle = ob.add_main_render_callback(self._prepare)
            self._watch.callback(ob.remove_main_render_callback, handle)
        else:
            # Unregistration drains the render callback before transferring its frame.
            self._watch.close()
            if self._pending != self._runtime.ffi.NULL:
                try:
                    self._runtime.lib.obs_source_set_video_frame(self.native._ptr, self._pending)
                finally:
                    self._release_pending()
        self._observing = enabled

    def _release_pending(self) -> None:
        if self._pending != self._runtime.ffi.NULL:
            self._runtime.lib.obs_source_release_frame(self.native._ptr, self._pending)
            self._pending = self._runtime.ffi.NULL

    def _prepare(self, _width: int, _height: int) -> None:
        # Async frames are selected during tick and discarded at the next tick.
        if self._failure:
            return
        lib, ptr = self._runtime.lib, self.native._ptr
        try:
            frame = lib.obs_source_get_frame(ptr)
            if frame == self._runtime.ffi.NULL:
                return
            if self._uploaded.is_set():
                self._release_pending()
                self._pending = frame
            else:
                try:
                    lib.obs_source_set_video_frame(ptr, frame)
                    lib.obs_source_show_preloaded_video(ptr)
                    self._uploaded.set()
                finally:
                    lib.obs_source_release_frame(ptr, frame)
        except Exception as exc:  # noqa: BLE001 - transfer native callback failures to the control thread
            self._failure = exc

    def ready(self, position: int) -> bool:
        if self._failure:
            raise self._failure
        if self.has_video or (position > 0 and self.procedures.audio_only()):
            if not self.has_video:
                self.observe(False)
            return True
        return False

    @property
    def has_video(self) -> bool:
        return self._uploaded.is_set()

    def set_speed(self, speed: int) -> None:
        if speed != self._speed:
            self.native.update({"speed_percent": speed})
            self._speed = speed

    def seek(self, target: int) -> None:
        self.procedures.begin_seek()
        self.native.media_time = target

    def _unload(self) -> None:
        # Outgoing scenes own a native reference to the last texture. Release the
        # decoder and network input immediately without clearing that texture.
        if self.has_video:
            self.native.media_play_pause(True)
            self.native.update({"is_local_file": True, "local_file": "", "input": ""})
        else:
            self.native.media_stop()

    def close(self) -> None:
        try:
            self.native.volume = 0.0
        finally:
            self._lifetime.close()
