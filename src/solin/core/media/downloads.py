"""Shared offline media with profile-scoped requests. Only the worker touches the network and the filesystem."""

import re
import sqlite3
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from enum import IntEnum
from logging import getLogger
from pathlib import Path
from time import monotonic

from PySide6.QtCore import (
    QCoreApplication,
    QCryptographicHash,
    QIODevice,
    QObject,
    QSaveFile,
    QThread,
    QUrl,
    Signal,
    SignalInstance,
    Slot,
)
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from .catalog import MediaCatalog, download_path
from .remote import valid_url

_LIMIT = 3
_BUFFER = 256 * 1024


@dataclass(frozen=True, slots=True)
class DownloadItem:
    url: str
    title: str = ""
    checksum: str = ""


@dataclass(frozen=True, slots=True)
class DownloadSummary:
    """One unit of progress per distinct URL, including failures and cancellations."""

    total: int
    ready: int
    failed: int
    cancelled: int
    progress: float

    @property
    def finished(self) -> bool:
        return self.ready + self.failed + self.cancelled == self.total


@dataclass(slots=True)
class _Batch:
    total: int
    ready: int = 0
    failed: int = 0
    cancelled: int = 0
    partial: float = 0.0
    pending: set[str] = field(default_factory=set)

    def update(self, url: str, previous: float, state: str, fraction: float) -> None:
        self.partial -= previous
        if state == "downloading":
            self.partial += fraction
        else:
            self.pending.remove(url)
            if state == "ready":
                self.ready += 1
            else:
                self.failed += 1

    def summary(self) -> DownloadSummary:
        done = self.ready + self.failed + self.cancelled
        progress = 1.0 if done == self.total else min(1.0, (done + self.partial) / self.total)
        return DownloadSummary(self.total, self.ready, self.failed, self.cancelled, progress)


class _Priority(IntEnum):
    MANUAL = 0
    BATCH = 1
    AUTOMATIC = 2


@dataclass(eq=False, slots=True)
class _Job:
    # Only immutable item snapshots cross into worker code. The GUI owns interests and progress.
    item: DownloadItem
    owners: dict[str, _Priority] = field(default_factory=dict)
    progress: float | None = None

    @property
    def priority(self) -> _Priority:
        return min(self.owners.values())


@dataclass(slots=True)
class _Transfer:
    job: _Job
    file: QSaveFile
    received: int = 0
    next_update: float = 0
    failed: bool = False
    digest: QCryptographicHash = field(
        default_factory=lambda: QCryptographicHash(QCryptographicHash.Algorithm.Md5)
    )

    def write(self, reply: QNetworkReply) -> bool:
        if reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute) != 200:
            return False
        content_type = str(reply.header(QNetworkRequest.KnownHeaders.ContentTypeHeader)).lower()
        if content_type.startswith(("text/", "application/json", "application/xml")):
            return False
        while reply.bytesAvailable():
            chunk = reply.read(_BUFFER)
            if chunk.isEmpty() or self.file.write(chunk) != chunk.size():
                return False
            self.digest.addData(chunk)
            self.received += chunk.size()
        return True


class _Worker(QObject):
    progress = Signal(object, float)
    completed = Signal(object, object, str)

    def __init__(self, catalog: MediaCatalog):
        super().__init__()
        self.catalog = catalog
        self.root = catalog.downloads
        self.network: QNetworkAccessManager | None = None
        self.active: dict[QNetworkReply, _Transfer] = {}

    def _record(self, transfer: _Transfer, item: DownloadItem) -> bool:
        checksum = bytes(transfer.digest.result().data()).hex()
        if item.checksum and checksum != item.checksum:
            return False
        try:
            self.catalog.record_download(
                Path(transfer.file.fileName()),
                transfer.received,
                item.url,
                title=item.title,
                checksum=checksum,
            )
            return True
        except (OSError, sqlite3.Error, ValueError):
            getLogger(__name__).warning("Could not register offline media", exc_info=True)
            return False

    @Slot(object)
    def start(self, job: _Job) -> None:
        item = job.item
        try:
            if path := self.catalog.resolve_download(item.url, item.checksum, item.title):
                self.completed.emit(job, item, path)
                return
            self.root.mkdir(parents=True, exist_ok=True)
            if self.root.is_symlink() or self.root.is_junction():
                raise ValueError("Invalid offline media directory")
            target = download_path(self.root, item.url)
        except (OSError, sqlite3.Error, ValueError):
            self.completed.emit(job, item, "")
            return
        file = QSaveFile(str(target))
        if not file.open(QIODevice.OpenModeFlag.WriteOnly):
            self.completed.emit(job, item, "")
            return
        request = QNetworkRequest(QUrl(item.url))
        request.setTransferTimeout(15000)
        request.setRawHeader(b"Accept-Encoding", b"identity")
        if self.network is None:
            self.network = QNetworkAccessManager(self)
        reply = self.network.get(request)
        reply.setReadBufferSize(_BUFFER)
        self.active[reply] = _Transfer(job, file)
        reply.readyRead.connect(self.read)
        reply.finished.connect(self.finish)
        self.progress.emit(job, 0.0)

    @Slot()
    def read(self) -> None:
        reply = self.sender()
        if not isinstance(reply, QNetworkReply) or reply not in self.active:
            return
        transfer = self.active[reply]
        if not transfer.write(reply):
            transfer.failed = True
            reply.abort()
            return
        size = reply.header(QNetworkRequest.KnownHeaders.ContentLengthHeader)
        now = monotonic()
        if size and now >= transfer.next_update and 0 < transfer.received < size:
            self.progress.emit(transfer.job, transfer.received / size)
            transfer.next_update = now + 0.1

    @Slot()
    def finish(self) -> None:
        reply = self.sender()
        if not isinstance(reply, QNetworkReply) or reply not in self.active:
            return
        transfer = self.active.pop(reply)
        reply.deleteLater()
        item = transfer.job.item
        size = reply.header(QNetworkRequest.KnownHeaders.ContentLengthHeader)
        if (
            not transfer.failed
            and reply.error() == QNetworkReply.NetworkError.NoError
            and transfer.write(reply)
            and transfer.received > 0
            and (size is None or size == transfer.received)
            # Persist the identity before atomic publication. A crash can leave
            # an unavailable row, never a newly published anonymous download.
            and self._record(transfer, item)
            and transfer.file.commit()
        ):
            self.completed.emit(transfer.job, item, transfer.file.fileName())
        else:
            transfer.file.cancelWriting()
            self.completed.emit(transfer.job, item, "")

    @Slot(object)
    def abort(self, job: _Job) -> None:
        for reply, transfer in self.active.items():
            if transfer.job is job:
                reply.abort()
                return

    @Slot()
    def close(self) -> None:
        for reply in tuple(self.active):
            reply.abort()
        self.thread().quit()


class DownloadService(QObject):
    """Schedule one transfer per URL or known checksum, reserving one interactive slot."""

    changed = Signal(str, str, float, str, str)
    itemChanged = Signal(str, str, str, float, str)
    batchChanged = Signal(str, object)
    idle = Signal()
    _start = Signal(object)
    _abort = Signal(object)
    _stop = Signal()

    def __init__(self, database: Path, parent: QObject):
        super().__init__(parent)
        self._catalog = MediaCatalog(database)
        self._jobs: dict[str, _Job] = {}
        self._waiting: dict[_Priority, OrderedDict[str, _Job]] = {p: OrderedDict() for p in _Priority}
        self._batches: dict[str, _Batch] = {}
        self._events: deque[tuple[SignalInstance, tuple[object, ...]]] = deque()
        self._notifying = False
        self._active: dict[str, _Job] = {}
        self._cancelling: set[_Job] = set()
        self._thread: QThread | None = None
        self._closed = False

    @property
    def running(self) -> bool:
        if self._closed:
            return self._thread is not None
        return bool(self._jobs or self._cancelling)

    @Slot(str)
    def request(
        self, url: str, *, automatic: bool = False, owner: str = "manual", title: str = "", checksum: str = ""
    ) -> None:
        if self._closed:
            return
        priority = _Priority.AUTOMATIC if automatic else _Priority.MANUAL
        if not self._add(owner, DownloadItem(url, title, checksum), priority):
            self._reject(owner, url)
        self._dispatch()

    def request_batch(self, owner: str, items: tuple[DownloadItem, ...]) -> None:
        """Use a distinct owner per live batch. Repeated submissions are idempotent."""
        if self._closed or owner in self._batches:
            return
        unique: dict[str, DownloadItem | None] = {}
        for item in items:
            if item.url not in unique:
                unique[item.url] = item
            elif previous := unique[item.url]:
                unique[item.url] = self._merge(previous, item)
        batch = self._batches[owner] = _Batch(len(unique))
        for url, item in unique.items():
            if item and self._add(owner, item, _Priority.BATCH):
                batch.pending.add(url)
                batch.partial += self._jobs[url].progress or 0.0
            else:
                self._reject(owner, url)
                batch.failed += 1
        self._report(owner, batch)
        self._dispatch()

    @staticmethod
    def _merge(previous: DownloadItem, item: DownloadItem) -> DownloadItem | None:
        checksum = previous.checksum or item.checksum
        if item.checksum and checksum.lower() != item.checksum.lower():
            return None
        return DownloadItem(item.url, previous.title or item.title, checksum.lower())

    def _reject(self, owner: str, url: str) -> None:
        if url not in self._jobs:
            self._events.append((self.changed, (url, "error", 0.0, "", "")))
        self._events.append((self.itemChanged, (owner, url, "error", 0.0, "")))

    def _add(self, owner: str, item: DownloadItem, priority: _Priority) -> bool:
        url = item.url
        if not valid_url(url) or (item.checksum and not re.fullmatch("[a-fA-F0-9]{32}", item.checksum)):
            return False
        job = self._jobs.get(url)
        if job is None:
            job = self._jobs[url] = _Job(DownloadItem(url, item.title, item.checksum.lower()))
            self._events.append((self.changed, (url, "queued", 0.0, "", job.item.checksum)))
        elif merged := self._merge(job.item, item):
            job.item = merged
        else:
            return False
        old = job.priority if job.owners else None
        if owner not in job.owners:
            state = "queued" if job.progress is None else "downloading"
            self._events.append((self.itemChanged, (owner, url, state, job.progress or 0.0, "")))
        job.owners[owner] = min(priority, job.owners.get(owner, priority))
        self._reorder(job, old)
        return True

    def _reorder(self, job: _Job, old: _Priority | None) -> None:
        url = job.item.url
        if url in self._active or (job.owners and old == job.priority):
            return
        if old is not None:
            del self._waiting[old][url]
        if job.owners:
            self._waiting[job.priority][url] = job

    def _report(self, owner: str, batch: _Batch) -> None:
        summary = batch.summary()
        if summary.finished:
            del self._batches[owner]
        self._events.append((self.batchChanged, (owner, summary)))

    def _dispatch(self) -> None:
        # Observers may synchronously cancel or resubmit. Finish delivering the
        # current change to all owners before reporting the next one.
        if self._notifying:
            return
        self._notifying = True
        try:
            while self._events:
                signal, args = self._events.popleft()
                signal.emit(*args)
        finally:
            self._notifying = False
        # Leave aliases queued until publication. The worker verifies the bytes before
        # reusing them, or tries the next URL if the first transfer failed.
        active = {job.item.checksum for job in self._active.values() if job.item.checksum}
        for priority, waiting in self._waiting.items():
            capacity = _LIMIT if priority == _Priority.MANUAL else _LIMIT - 1
            while waiting and len(self._active) < capacity:
                url = next((key for key, job in waiting.items() if job.item.checksum not in active), None)
                if url is None:
                    break
                job = waiting.pop(url)
                if job.item.checksum:
                    active.add(job.item.checksum)
                if not self._thread:
                    self._launch()
                self._active[url] = job
                self._start.emit(job)

    def _launch(self) -> None:
        thread = self._thread = QThread(QCoreApplication.instance())
        thread.setObjectName("media-downloads")
        worker = self._worker = _Worker(self._catalog)
        worker.moveToThread(thread)
        worker.progress.connect(self._progress)
        worker.completed.connect(self._completed)
        self._start.connect(worker.start)
        self._abort.connect(worker.abort)
        self._stop.connect(worker.close)
        self.destroyed.connect(worker.close)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._finished)
        thread.finished.connect(thread.deleteLater)
        thread.start()

    def _notify(self, job: _Job, state: str, fraction: float, path: str = "") -> None:
        url = job.item.url
        event = (url, state, fraction, path)
        self._events.append((self.changed, (*event, job.item.checksum)))
        for owner in job.owners:
            self._events.append((self.itemChanged, (owner, *event)))
            batch = self._batches.get(owner)
            if batch and url in batch.pending:
                batch.update(url, job.progress or 0.0, state, fraction)
                self._report(owner, batch)
        job.progress = fraction
        self._dispatch()

    @Slot(object, float)
    def _progress(self, job: _Job, fraction: float) -> None:
        if self._active.get(job.item.url) is job:
            self._notify(job, "downloading", fraction)

    @Slot(object, object, str)
    def _completed(self, job: _Job, item: DownloadItem, path: str) -> None:
        url = item.url
        if job in self._cancelling:
            self._cancelling.remove(job)
            # Publication may have won the race with abort. A newer request
            # for the same URL will resolve its own result from disk.
            if path and url not in self._jobs:
                self.changed.emit(url, "ready", 1.0, path, item.checksum)
        elif self._active.get(url) is job:
            if path and item != job.item:
                # An owner supplied metadata while the worker was resolving or committing.
                self._start.emit(job)
                return
            del self._active[url]
            del self._jobs[url]
            self._notify(job, "ready" if path else "error", 1.0 if path else 0.0, path)
        else:
            return
        if not self.running:
            self.idle.emit()

    @Slot(str)
    def cancel(self, owner: str) -> None:
        """Release only this owner's interests, including any pending batch."""
        for url, job in tuple(self._jobs.items()):
            if owner not in job.owners:
                continue
            previous = job.priority
            del job.owners[owner]
            self._events.append((self.itemChanged, (owner, url, "cancelled", 0.0, "")))
            self._reorder(job, previous)
            if job.owners:
                continue
            del self._jobs[url]
            if self._active.pop(url, None):
                self._cancelling.add(job)
                self._abort.emit(job)
            self._events.append((self.changed, (url, "remote", 0.0, "", job.item.checksum)))
        if batch := self._batches.get(owner):
            batch.cancelled = len(batch.pending)
            self._report(owner, batch)
        self._dispatch()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for url, job in self._jobs.items():
            for owner in job.owners:
                self._events.append((self.itemChanged, (owner, url, "cancelled", 0.0, "")))
        self._jobs.clear()
        self._active.clear()
        self._cancelling.clear()
        for waiting in self._waiting.values():
            waiting.clear()
        for owner, batch in tuple(self._batches.items()):
            batch.cancelled = len(batch.pending)
            self._report(owner, batch)
        if self._thread:
            self._stop.emit()
        else:
            self._events.append((self.idle, ()))
        self._dispatch()

    def shutdown(self) -> None:
        """Final teardown only, after the GUI event loop stops."""
        self.close()
        if self._thread:
            self._thread.wait()
            self._thread = None

    @Slot()
    def _finished(self) -> None:
        self._thread = None
        self.idle.emit()
