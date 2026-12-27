"""Coalesce replacement requests and publish only the latest completed work."""

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from random import randrange
from uuid import uuid4

from PySide6.QtCore import QCryptographicHash, QFile, QIODevice, QObject, QSize, Qt, QThread, Signal, Slot
from PySide6.QtGui import QImage, QImageReader

from solin.core.media.deletion import MediaDeletionError, MediaLease
from solin.core.media.framing import ImageTransform
from solin.core.media.pages import ImagePages, SingleImage
from solin.core.media.probe import decode_picture
from solin.core.media.scan import MediaScan
from solin.core.projection import STILL_EDGE

from .queue import Order, Queue, Track

_THUMBNAIL_EDGE = 96  # TrackSummary requests this size for both the bar and queue.


def _fit(image: QImage, edge: int) -> QImage:
    if max(image.width(), image.height()) <= edge:
        return image
    return image.scaled(
        edge, edge, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
    )


@dataclass(frozen=True, slots=True)
class ImagePage:
    pages: ImagePages
    index: int

    def render(self, edge: int, cancelled: Callable[[], bool]) -> QImage:
        try:
            image = self.pages.render(self.index)
            return QImage() if cancelled() else _fit(image, edge)
        except (MemoryError, OSError, RuntimeError, ValueError):
            return QImage()

    def thumbnail(self, cancelled: Callable[[], bool]) -> QImage:
        return self.render(_THUMBNAIL_EDGE, cancelled)


@dataclass(frozen=True, slots=True, kw_only=True)
class RenderedStill(Track):
    """A captured frame or a reference to one page of a shared immutable source."""

    image: QImage | ImagePage = field(repr=False, compare=False)


def image_selection(pages: ImagePages, start: int) -> tuple[Iterator[RenderedStill], str]:
    """Create occurrence metadata on the queue worker, with a fresh identity per selection."""
    prefix = uuid4().hex

    def key(index: int) -> str:
        return f"{prefix}-{index}"

    def tracks() -> Iterator[RenderedStill]:
        for index in range(pages.count):
            image = pages.image if isinstance(pages, SingleImage) else ImagePage(pages, index)
            yield RenderedStill(key(index), "", pages.title(index), 0, "image", image=image)

    return tracks(), key(start)


class LatestScan[Worker: QThread](MediaScan[Worker]):
    """One executing job and at most one successor, sharing MediaScan's cancellation epoch."""

    def __init__(self, parent: QObject):
        super().__init__(parent)
        self._pending: Callable[[], Worker] | None = None
        self.busyChanged.connect(self._start_pending)

    def submit(self, create: Callable[[], Worker]) -> None:
        self.cancel()
        self._pending = create
        self._start_pending()

    def cancel(self) -> None:
        self._pending = None
        super().cancel()

    @Slot()
    def _start_pending(self) -> None:
        if self._pending and not self.busy:
            create, self._pending = self._pending, None
            self._begin(create)


def _digest(source: QIODevice, cancelled: Callable[[], bool]) -> bytes:
    digest = QCryptographicHash(QCryptographicHash.Algorithm.Sha256)
    while not source.atEnd():
        if cancelled() or not (block := source.read(256 * 1024)):
            return b""
        digest.addData(block)
    return bytes(digest.result().data())


@dataclass(frozen=True, slots=True)
class ActiveStill:
    epoch: int
    context: str
    key: str
    path: str
    digest: bytes
    applied: ImageTransform

    def matches(self, track: Track, cancelled: Callable[[], bool]) -> bool:
        if (
            track.media_type != "image"
            or self.context != track.context
            or self.key != track.key
            or self.path != track.path
            or self.applied.equivalent(track.framing)
        ):
            return False
        source = QFile(track.path)
        if not source.open(QIODevice.OpenModeFlag.ReadOnly):
            return False
        try:
            return _digest(source, cancelled) == self.digest
        finally:
            source.close()


class _DecodeStill(QThread):
    def __init__(self, epoch: int, source: str | ImagePage):
        super().__init__()
        self.epoch = epoch
        self.source = source
        self.lease = MediaLease() if isinstance(source, str) else None
        self.image = QImage()
        self.thumbnail = QImage()
        self.digest = b""

    def run(self) -> None:
        # Bound the longest edge and the shared BGRA frame to 64 MiB.
        if not self.source or self.isInterruptionRequested():
            return
        if isinstance(self.source, ImagePage):
            self.image = self.source.render(STILL_EDGE, self.isInterruptionRequested)
            if not self.image.isNull() and not self.isInterruptionRequested():
                self.thumbnail = _fit(self.image, _THUMBNAIL_EDGE)
            return
        assert self.lease
        try:
            self.lease.pin(Path(self.source))
        except MediaDeletionError:
            return
        # Keep the device native. Calling virtual QFile methods through a Python
        # wrapper inside an image plugin can contend with the GUI for the GIL.
        reader = QImageReader(self.source)
        source = reader.device()
        if source is None or not source.open(QIODevice.OpenModeFlag.ReadOnly):
            return
        try:
            # Fingerprint the same open file as the decoder, even if its path is replaced.
            self.digest = _digest(source, self.isInterruptionRequested)
            if self.digest and source.seek(0):
                self.image = decode_picture(
                    reader, self.isInterruptionRequested, bounds=QSize(STILL_EDGE, STILL_EDGE)
                )
        except (MemoryError, OSError, RuntimeError, ValueError):
            self.image = QImage()
        finally:
            source.close()


class StillLoader(LatestScan[_DecodeStill]):
    ready = Signal(int, QImage, bytes, QImage)

    def __init__(self, parent: QObject):
        super().__init__(parent)
        self._active: MediaLease | None = None

    def cancel(self) -> None:
        super().cancel()
        if self._active:
            self._active.release()
            self._active = None

    def shutdown(self) -> None:
        self.cancel()
        super().shutdown()

    def _commit(self, scan: _DecodeStill) -> None:
        if not scan.image.isNull():
            self._active = scan.lease

    def _set_idle(self) -> None:
        # Cancelled reads retain protection until the worker closes its file.
        if self._scan and self._scan.lease and self._scan.lease is not self._active:
            self._scan.lease.release()
        super()._set_idle()

    def request(self, epoch: int, source: str | ImagePage) -> None:
        self.submit(lambda: _DecodeStill(epoch, source))

    def _publish(self, scan: _DecodeStill) -> None:
        self.ready.emit(scan.epoch, scan.image, scan.digest, scan.thumbnail)


class _BuildQueue(QThread):
    def __init__(self, tracks: Iterable[Track], key: str, order: Order, active: ActiveStill | None):
        super().__init__()
        self._tracks = tracks
        self._key = key
        self._order = order
        self.queue: Queue | None = None
        self.active = active

    def run(self) -> None:
        items = []
        index = -1
        for track in self._tracks:
            if self.isInterruptionRequested():
                return
            if self._key and track.key == self._key:
                index = len(items)
            items.append(track)
        if items and not self._key and self._order == Order.RANDOM:
            index = randrange(len(items))
        if index >= 0:
            self.queue = Queue(tuple(items), index, self._order)
            if self.active and not self.active.matches(items[index], self.isInterruptionRequested):
                self.active = None


class QueueBuilder(LatestScan[_BuildQueue]):
    ready = Signal(object, object)

    def request(self, tracks: Iterable[Track], key: str, order: Order, active: ActiveStill | None) -> None:
        self.submit(lambda: _BuildQueue(tracks, key, order, active))

    def _publish(self, scan: _BuildQueue) -> None:
        if scan.queue:
            self.ready.emit(scan.queue, scan.active)
