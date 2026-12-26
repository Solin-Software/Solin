"""Resolve one canonical image per source, independently of playback and view size."""

from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import partial
from hashlib import sha256
from logging import getLogger
from os import stat
from os.path import normcase, normpath
from pathlib import Path
from stat import S_ISREG
from threading import Event, Lock
from uuid import uuid4
from weakref import WeakValueDictionary

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QImage

from ..probe import read_artwork
from ..remote import is_remote, valid_url
from .cache import DiskCache
from .web import fetch_picture

_LOG = getLogger(__name__)
# Local files cost decoding. Web pictures mostly wait for the network and must not queue behind them.
_LOCAL_WORKERS = 2
_WEB_WORKERS = 6


def revision(path: str) -> str | None:
    """Called only by file-check and artwork workers. No content reads."""
    if is_remote(path):
        return "web-v1" if valid_url(path) else None
    try:
        info = stat(path)
    except (OSError, ValueError):
        return None
    if not S_ISREG(info.st_mode):
        return None
    return f"1-{info.st_size:x}-{info.st_mtime_ns:x}"


@dataclass(frozen=True, slots=True)
class _Source:
    key: str
    path: str
    kind: str
    frame: QImage | None = None


@dataclass(slots=True)
class _Job:
    source: _Source
    consumers: dict[Future[QImage], int] = field(default_factory=dict)
    cancelled: Event = field(default_factory=Event)


@dataclass(eq=False, slots=True)
class _Lane:
    limit: int
    waiting: OrderedDict[str, _Job] = field(default_factory=OrderedDict)
    workers: int = 0


class _Memory:
    """Share implicitly shared QImage storage. Charge empty artwork a minimum cost."""

    def __init__(self, limit: int):
        self.limit = limit
        self._entries: OrderedDict[str, tuple[str, QImage]] = OrderedDict()
        self._bytes = 0
        self._lock = Lock()

    @staticmethod
    def _cost(image: QImage) -> int:
        return max(4096, image.sizeInBytes())

    def find(self, key: str, version: str | None) -> QImage | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None or (version is not None and entry[0] != version):
                return None
            self._entries.move_to_end(key)
            return QImage(entry[1])

    def store(self, key: str, version: str, image: QImage) -> None:
        with self._lock:
            old = self._entries.pop(key, None)
            if old:
                self._bytes -= self._cost(old[1])
            self._entries[key] = version, QImage(image)
            self._bytes += self._cost(image)
            while self._bytes > self.limit and self._entries:
                _, (_, dropped) = self._entries.popitem(last=False)
                self._bytes -= self._cost(dropped)


class MediaAssetService:
    """One activation. Only materialized views register paths. No source I/O on admission."""

    def __init__(self, root: Path | None, *, memory_limit: int = 64 * 1024 * 1024):
        self._token = uuid4().hex
        self._frames: WeakValueDictionary[str, QImage] = WeakValueDictionary()
        self._sources: dict[str, _Source] = {}
        self._disk = DiskCache(root) if root else None
        self._memory = _Memory(memory_limit)
        self._local = _Lane(_LOCAL_WORKERS)
        self._web = _Lane(_WEB_WORKERS)
        self._pool = ThreadPoolExecutor(
            max_workers=_LOCAL_WORKERS + _WEB_WORKERS, thread_name_prefix="media-art"
        )
        self._lock = Lock()
        self._jobs: dict[str, _Job] = {}
        self._closed = False
        self._on_drained: Callable[[], None] | None = None

    @property
    def running(self) -> bool:
        with self._lock:
            return self._local.workers + self._web.workers > 0

    def _lane(self, source: _Source) -> _Lane:
        return self._web if is_remote(source.path) else self._local

    def url(
        self, path: str, kind: str, *, current: bool = False, generation: int = 0, artwork: str = ""
    ) -> QUrl:
        if artwork and valid_url(artwork):
            path, kind = artwork, "image"
        if not path:
            return QUrl()
        if is_remote(path):
            # A signed URL is case-sensitive. Never probe a stream for a thumbnail.
            if kind != "image" or not valid_url(path):
                return QUrl()
            identity = path
        else:
            identity = normcase(normpath(path))
        key = sha256(identity.encode("utf-8", "surrogatepass")).hexdigest()
        with self._lock:
            if self._closed:
                return QUrl()
            self._sources[key] = _Source(key, path, kind)
        return self._url(key, generation, current)

    def frame_url(self, frame: QImage, *, current: bool = False) -> QUrl:
        """Borrow a rendered frame for thumbnail requests while its owner retains it."""
        key = f"frame-{frame.cacheKey():x}"
        with self._lock:
            if self._closed or frame.isNull():
                return QUrl()
            self._frames[key] = frame
        return self._url(key, 0, current)

    def _url(self, key: str, generation: int, current: bool) -> QUrl:
        priority = "current" if current else "list"
        return QUrl(f"image://media/{self._token}/{key}/{generation}/{priority}")

    def owns(self, url: QUrl) -> bool:
        return (
            not self._closed
            and url.scheme() == "image"
            and url.host() == "media"
            and url.path().startswith(f"/{self._token}/")
        )

    def request(self, url: QUrl, resolution: int = 640) -> Future[QImage]:
        """One cancellable ticket per consumer, one running job per shared source."""
        ticket: Future[QImage] = Future()
        parts = url.path().lstrip("/").split("/")
        with self._lock:
            key = parts[1] if len(parts) == 4 and self.owns(url) else ""
            source = self._sources.get(key)
            if source is None and (frame := self._frames.get(key)) is not None:
                source = _Source(key, "", "image", QImage(frame))
            if self._closed or source is None:
                ticket.cancel()
                return ticket
            lane = self._lane(source)
            job = self._jobs.get(key)
            if job is None:
                job = self._jobs[key] = lane.waiting[key] = _Job(source)
            job.consumers[ticket] = max(1, min(640, resolution))
            ticket.add_done_callback(partial(self._unsubscribe, key))
            if parts[-1] == "current" and key in lane.waiting:
                lane.waiting.move_to_end(key, last=False)
            if lane.waiting and lane.workers < lane.limit:
                lane.workers += 1
                self._pool.submit(self._drain, lane)
        return ticket

    def _unsubscribe(self, key: str, ticket: Future[QImage]) -> None:
        if not ticket.cancelled():
            return
        with self._lock:
            job = self._jobs.get(key)
            if job and ticket in job.consumers:
                del job.consumers[ticket]
                if not job.consumers:
                    job.cancelled.set()
                    self._lane(job.source).waiting.pop(key, None)
                    del self._jobs[key]

    def _drain(self, lane: _Lane) -> None:
        while True:
            with self._lock:
                if not lane.waiting:
                    lane.workers -= 1
                    drained = None
                    if not self._local.workers + self._web.workers:
                        drained, self._on_drained = self._on_drained, None
                    break
                key, job = lane.waiting.popitem(last=False)
            try:
                image = self._resolve(job.source, job.cancelled.is_set)
            except Exception:  # noqa: BLE001 - a failed optional image must always release every response
                _LOG.exception("Artwork worker failed")
                image = QImage()
            with self._lock:
                if self._jobs.get(key) is not job:
                    continue
                del self._jobs[key]
            variants: dict[int, QImage] = {}
            for consumer, edge in job.consumers.items():
                if not consumer.set_running_or_notify_cancel():
                    continue
                if edge not in variants:
                    variants[edge] = (
                        image.scaled(
                            edge,
                            edge,
                            Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation,
                        )
                        if max(image.width(), image.height()) > edge
                        else image
                    )
                consumer.set_result(QImage(variants[edge]))
        if drained:
            drained()

    def _resolve(self, source: _Source, cancelled: Callable[[], bool]) -> QImage:
        if source.frame is not None:
            return source.frame
        version = revision(source.path)
        cached = self._memory.find(source.key, version)
        if cached is not None:
            return cached
        image = self._disk.get(source.key, version) if self._disk else None
        if version is None or cancelled():
            return image if image is not None else QImage()
        if image is None:
            if is_remote(source.path):
                image = fetch_picture(source.path, cancelled)
                # A transient network failure must not become a negative cache entry.
                if image.isNull():
                    return image
            else:
                image = read_artwork(Path(source.path), source.kind, cancelled)
            if cancelled() or revision(source.path) != version:
                return QImage()
            if self._disk and not image.isNull():
                self._disk.put(source.key, version, image)
        self._memory.store(source.key, version, image)
        return image

    def close(self, on_drained: Callable[[], None] | None = None) -> None:
        """Cancel tickets now and notify the owner when outstanding I/O finishes."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if self._local.workers + self._web.workers:
                self._on_drained = on_drained
            self._sources.clear()
            jobs = list(self._jobs.values())
            self._jobs.clear()
            self._local.waiting.clear()
            self._web.waiting.clear()
        for job in jobs:
            job.cancelled.set()
            for ticket in job.consumers:
                ticket.cancel()
        self._pool.shutdown(wait=False)

    def shutdown(self) -> None:
        """Join cache writers during final teardown after the event loop stops."""
        self.close()
        self._pool.shutdown(wait=True)
