"""Single-slot BGRA transport. The control pipe transfers ownership in both directions."""

import os
import sys
from collections.abc import Buffer
from multiprocessing.shared_memory import SharedMemory

_TRANSPORT = "shared_memory_bgra"


def frame_size(width: int, height: int) -> int:
    if any(type(n) is not int or not 0 < n <= 16384 for n in (width, height)):
        raise ValueError("Invalid frame dimensions")
    return width * height * 4


class FrameWriter:
    """The supervisor owns the mapping and may overwrite it only after acknowledgement."""

    def __init__(self) -> None:
        self._memory: SharedMemory | None = None

    def write(self, pixels: Buffer, width: int, height: int) -> dict:
        size = frame_size(width, height)
        if self._memory is None or self._memory.size < size:
            self.close()
            self._memory = SharedMemory(create=True, size=size)
            if sys.platform == "linux":
                # ftruncate alone reserves no tmpfs space. Fail here instead of receiving
                # SIGBUS during the copy. CPython 3.13 exposes no public mapping fileno.
                os.posix_fallocate(getattr(self._memory, "_fd", -1), 0, size)
        buffer = self._memory.buf
        if buffer is None:
            raise RuntimeError("Closed frame writer")
        buffer[:size] = pixels
        return dict(transport=_TRANSPORT, name=self._memory.name, width=width, height=height)

    def close(self) -> None:
        memory, self._memory = self._memory, None
        if memory is not None:
            try:
                memory.close()
            finally:
                memory.unlink()


class FrameReader:
    """Borrow pixels until libobs has copied them. Only the writer unlinks the mapping."""

    def __init__(self) -> None:
        self._memory: SharedMemory | None = None

    def read(self, descriptor: dict) -> memoryview:
        size = frame_size(descriptor["width"], descriptor["height"])
        name = descriptor["name"]
        if descriptor["transport"] != _TRANSPORT or not isinstance(name, str) or not name:
            raise ValueError("Invalid frame transport")
        if self._memory is None or self._memory.name != name:
            self.close()
            self._memory = SharedMemory(name=name, track=False)
        buffer = self._memory.buf
        if buffer is None or self._memory.size < size:
            raise ValueError("Truncated frame")
        return buffer[:size]

    def close(self) -> None:
        if self._memory is not None:
            self._memory.close()
            self._memory = None
