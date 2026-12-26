"""Bounded offscreen scene sampling. Only slot notifications use the control pipe."""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Callable
from multiprocessing.shared_memory import SharedMemory
from threading import Event, Thread
from time import monotonic

PREFIX = "@preview:"
SIZE = (256, 144)
BATCH_SIZE = 16
STRIDE = SIZE[0] * 4
CELL_BYTES = STRIDE * SIZE[1]
_INTERVAL = 0.5

type Render = Callable[[str, str], tuple[bytes, int] | None]


def public_scene(target: str, key: str) -> bool:
    """Only canonical application scene subscriptions may leave the local GPU."""
    return bool(key) and not key.startswith("@") and target == PREFIX + key


class PreviewSampler:
    """One writer and one reader per subscription. Never overwrite a borrowed slot."""

    def __init__(self, render: Render, notify: Callable[[dict], None]):
        self._render = render
        self._notify = notify
        self._token = ""
        self._ids: tuple[str, ...] = ()
        self._stop = Event()
        self._thread: Thread | None = None
        self._next = 0.0

    def configure(self, message: dict) -> None:
        token = message.get("previewToken", "")
        ids = tuple(key for target, key in message.get("feeds", {}).items() if public_scene(target, key))
        if (token, ids) == (self._token, self._ids):
            return
        self.close()
        if token and ids:
            self._token, self._ids = token, ids
            self._stop.clear()
            self._thread = Thread(target=self._run, args=(ids,), name="scene-previews")
            self._thread.start()

    def close(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join()
            self._thread = None
        self._token = ""
        self._ids = ()

    def _run(self, ids: tuple[str, ...]) -> None:
        size = 1 + min(BATCH_SIZE, len(ids)) * CELL_BYTES
        try:
            memory = SharedMemory(create=True, size=size)
            try:
                if sys.platform == "linux":
                    os.posix_fallocate(getattr(memory, "_fd", -1), 0, size)
                assert memory.buf is not None
                self._sample(ids, memory.name, memory.buf)
            finally:
                memory.close()
                memory.unlink()
        except (OSError, ValueError, RuntimeError):
            logging.exception("Scene preview transport unavailable")

    def _sample(self, ids: tuple[str, ...], name: str, buffer: memoryview) -> None:
        start = 0
        while not self._stop.wait(max(0, self._next - monotonic())):
            self._next = monotonic() + _INTERVAL
            # The reader clears the ownership byte after its last access.
            if buffer[0]:
                continue
            batch = ids[start : start + BATCH_SIZE]
            valid = []
            for index, key in enumerate(batch):
                if self._stop.is_set():
                    return
                try:
                    frame = self._render(self._token, key)
                    if frame:
                        _copy(buffer, index, *frame)
                    valid.append(bool(frame))
                except Exception:  # noqa: BLE001 - isolate a single failed native readback
                    logging.exception("Cannot render scene preview")
                    valid.append(False)
            if self._stop.is_set():
                return
            buffer[0] = 1
            self._notify(dict(name=name, token=self._token, ids=batch, valid=valid))
            start = (start + len(batch)) % len(ids)


def _copy(buffer: memoryview, index: int, pixels: bytes, stride: int) -> None:
    offset = 1 + index * CELL_BYTES
    if stride == STRIDE:
        buffer[offset : offset + CELL_BYTES] = pixels
    else:
        for row in range(SIZE[1]):
            begin = row * stride
            buffer[offset : offset + STRIDE] = pixels[begin : begin + STRIDE]
            offset += STRIDE
