"""An untimed libobs input. Uploads complete even when no preview is attached."""

from contextlib import ExitStack
from time import monotonic_ns
from typing import Any

from ..frame_channel import FrameReader
from .runtime import Runtime, presentation_input


class ContentSource:
    def __init__(self, runtime: Runtime):
        self._runtime = runtime
        self._reader = FrameReader()
        ob = runtime.ob
        if not ob.register_frame_source():
            raise RuntimeError("Cannot register the content source")
        self._lifetime = ExitStack()
        self.native = self._lifetime.enter_context(
            presentation_input(runtime, ob.FRAME_SOURCE_ID, "solin-content", {})
        )

    def upload(self, descriptor: dict) -> tuple[int, int]:
        width, height = descriptor["width"], descriptor["height"]
        with self._reader.read(descriptor) as pixels:
            _upload(self._runtime, self.native, pixels, width * 4, width, height)
        return width, height

    def close(self) -> None:
        try:
            self._lifetime.close()
        finally:
            self._reader.close()


def _upload(
    runtime: Runtime,
    source: Any,
    pixels: bytes | bytearray | memoryview,
    stride: int,
    width: int,
    height: int,
) -> None:
    ffi, lib = runtime.ffi, runtime.lib
    frame = ffi.new("struct obs_source_frame *")
    with ffi.from_buffer(pixels) as buffer:
        frame.data[0] = ffi.cast("uint8_t *", buffer)
        frame.width, frame.height = width, height
        frame.linesize[0] = stride
        frame.format = int(runtime.ob.VideoFormat.BGRA)
        frame.full_range = True
        frame.timestamp = monotonic_ns()
        # Preload copies pixels outside graphics. Show promotes that exact frame,
        # even for a single still with no subsequent tick from a decoder.
        lib.obs_source_preload_video(source._ptr, frame)
    lib.obs_source_show_preloaded_video(source._ptr)
    if (source.width, source.height) != (width, height):
        raise RuntimeError("Content upload failed")


def still_source(
    runtime: Runtime, name: str, pixels: bytes | bytearray, stride: int, width: int, height: int
) -> Any:
    """Upload a single BGRA picture synchronously, before publishing the scene."""
    ob = runtime.ob
    if not ob.register_frame_source():
        raise RuntimeError("Cannot register the still source")
    still = ob.Source.create_private(ob.FRAME_SOURCE_ID, name, {})
    try:
        _upload(runtime, still, pixels, stride, width, height)
        return still
    except BaseException:
        still.release()
        raise
