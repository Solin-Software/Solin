"""Coalesce producer images before crossing into the playback supervisor thread."""

import sys
from threading import Lock

from PySide6.QtGui import QImage

from .frame_channel import FrameWriter, frame_size


class FrameInbox:
    """The producer wakes the worker only on the empty-to-full transition."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._epoch: int | None = None
        self._pending: QImage | None = None

    def reset(self, epoch: int | None = None) -> None:
        with self._lock:
            self._epoch = epoch
            self._pending = None

    def submit(self, epoch: int, image: QImage) -> bool:
        with self._lock:
            if type(epoch) is not int or self._epoch != epoch or image.isNull():
                return False
            wake = self._pending is None
            self._pending = QImage(image)
            return wake

    def take(self, epoch: int) -> QImage | None:
        with self._lock:
            if self._epoch != epoch:
                return None
            image, self._pending = self._pending, None
            return image


class FramePublisher:
    """Worker-owned conversion and transport. The GUI never maps or converts pixels."""

    def __init__(self, inbox: FrameInbox) -> None:
        self._inbox = inbox
        self._writer = FrameWriter()
        self._epoch: int | None = None
        self._inflight: int | None = None

    def reset(self, epoch: int | None = None) -> None:
        self._epoch = epoch
        # A queued descriptor still needs its mapping, even after another open or stop.
        if self._inflight is None:
            self._writer.close()

    def acknowledge(self, epoch: int) -> None:
        if type(epoch) is not int or self._inflight != epoch:
            raise ValueError("Unexpected content acknowledgement")
        self._inflight = None
        if self._epoch != epoch:
            self._writer.close()

    def publish(self) -> dict | None:
        if self._epoch is None or self._inflight is not None:
            return None
        image = self._inbox.take(self._epoch)
        if image is None:
            return None
        width, height = image.width(), image.height()
        frame_size(width, height)
        if sys.byteorder == "little":
            bgra = image.convertToFormat(QImage.Format.Format_ARGB32)
        else:
            bgra = image.convertToFormat(QImage.Format.Format_RGBA8888).rgbSwapped()
        if bgra.bytesPerLine() != width * 4:
            # An already compatible QImage can wrap externally padded rows.
            bgra = bgra.copy()
        if bgra.isNull():
            raise MemoryError("Cannot convert content frame")
        descriptor = self._writer.write(bgra.constBits(), width, height)
        self._inflight = self._epoch
        return dict(type="frame", epoch=self._epoch, **descriptor)

    def close(self) -> None:
        self._inflight = None
        self.reset()
