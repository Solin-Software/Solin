"""Worker-owned native idle inputs. A decoder is never reused after playback."""

from concurrent.futures import CancelledError
from pathlib import Path
from threading import Event
from time import monotonic
from typing import Any

from .content import still_source
from .runtime import Runtime, hardware_decode
from .source import State


class Preparation:
    """Share one budget across native updates, preload and scene creation."""

    def __init__(self, closed: Event, cancelled: Event | None = None):
        self._deadline = monotonic() + 5
        self._closed = closed
        self._cancelled = cancelled

    def check(self) -> float:
        if self._closed.is_set() or (self._cancelled and self._cancelled.is_set()):
            raise CancelledError
        remaining = self._deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("Idle media preparation timed out")
        return remaining

    def check_file(self, path: str) -> None:
        self.check()
        if not Path(path).is_file():
            raise FileNotFoundError(path)
        self.check()

    def wait(self, event: Event | None = None) -> None:
        # The native preload has no completion signal. Bound cancellation latency
        # during preparation only, even when no consumer is rendering.
        (event or self._closed).wait(min(self.check(), 1 / 60))


class Decoder:
    def __init__(self, runtime: Runtime):
        self._runtime = runtime
        self.native: Any = None
        self._callback: Any = None
        self._signal = b""
        self._showing = False

    def _observe(self, signal: bytes, event: Event) -> None:
        ffi, lib = self._runtime.ffi, self._runtime.lib

        @ffi.callback("void(void *, calldata_t *)")
        def notify(_data: Any, _params: Any) -> None:
            event.set()

        lib.signal_handler_connect(self.native.get_signal_handler(), signal, notify, ffi.NULL)
        self._signal, self._callback = signal, notify

    def open(self, path: str, request: Preparation) -> None:
        request.check_file(path)
        runtime = self._runtime
        source = self.native = runtime.ob.Source.create_private(
            "ffmpeg_source",
            "solin-idle-video",
            {
                "is_local_file": True,
                "local_file": "",
                "looping": True,
                "speed_percent": 100,
                "restart_on_activate": True,
                "close_when_inactive": False,
                "clear_on_media_end": False,
                "hw_decode": hardware_decode(),
            },
        )
        source.muted = True
        source.volume = 0.0
        runtime.monitor(source, enabled=False)
        updated = Event()
        self._observe(b"update", updated)

        def update(settings: dict) -> None:
            request.check()
            updated.clear()
            source.update(settings)
            while not updated.is_set():
                request.wait(updated)
            request.check()

        update({"local_file": path})
        # This source has never played. Only its initial preload can supply dimensions.
        while True:
            runtime.lib.obs_source_show_preloaded_video(source._ptr)
            if source.width and source.height:
                break
            if source.media_state in (State.ERROR, State.ENDED):
                raise ValueError("Cannot decode idle video")
            request.wait()
        # Changing this flag alone leaves the inactive decoder and its preload intact.
        update({"restart_on_activate": False})
        self._disconnect()
        source.media_play_pause(True)
        runtime.lib.obs_source_inc_showing(source._ptr)
        self._showing = True
        request.check()

    def restart(self, stop: Event) -> None:
        self._observe(b"media_ended", stop)
        self.native.media_restart()

    def _disconnect(self) -> None:
        if self._callback is not None:
            self._runtime.lib.signal_handler_disconnect(
                self.native.get_signal_handler(), self._signal, self._callback, self._runtime.ffi.NULL
            )
            self._callback = None

    def close(self) -> None:
        self._disconnect()
        if self._showing:
            self._runtime.lib.obs_source_dec_showing(self.native._ptr)
            self._showing = False
        if self.native is not None:
            self.native.release()
            self.native = None


def first_frame(runtime: Runtime, decoder: Any, request: Preparation) -> Any:
    """Cache just the inactive preload. All moving frames stay in the native scene."""
    ob = runtime.ob
    width, height = decoder.width, decoder.height
    snapshot = ob.render_source_to_bgra(decoder, width, height)
    request.check()
    if not snapshot:
        raise RuntimeError("Cannot capture the initial idle frame")
    pixels, stride = snapshot
    still = still_source(runtime, "solin-idle-frame", pixels, stride, width, height)
    try:
        request.check()
        return still
    except BaseException:
        still.release()
        raise
