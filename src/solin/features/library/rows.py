"""Search and transfer projection over one ordered, immutable music edition."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from PySide6.QtCore import QAbstractListModel, QByteArray, QModelIndex, QObject, QPersistentModelIndex, Qt

from solin.core.jw.music import MusicCollection, MusicTrack
from solin.core.media.assets.service import MediaAssetService
from solin.core.media.downloads import DownloadItem

from ..music.catalog import download_item
from ..playback.queue import Track
from .matching import search_key

type Index = QModelIndex | QPersistentModelIndex
_ROOT = QModelIndex()
_FIRST = Qt.ItemDataRole.UserRole.value + 1
_KEY, _TITLE, _KIND, _ART, _DURATION, _STATE, _PROGRESS, _CANCEL = range(_FIRST, _FIRST + 8)
_TRANSFER = [_STATE, _PROGRESS, _ART, _CANCEL]
_ACTIVE = {"queued", "downloading"}


@dataclass(frozen=True, slots=True)
class Entry:
    track: MusicTrack
    item: DownloadItem
    kind: str
    search: str
    song: bool


def entries(collection: MusicCollection, quality: int) -> Iterator[Entry]:
    kind = "video" if collection.key.video else "audio"
    for track in collection.tracks:
        yield Entry(
            track,
            download_item(track, quality),
            kind,
            search_key(track.title),
            collection.key.kind == "songs",
        )


def playlist(items: tuple[Entry, ...]) -> Iterator[Track]:
    """Materialize on the queue worker without reading mutable presenter state."""
    for entry in items:
        t = entry.track
        yield Track(
            t.key,
            entry.item.url,
            entry.item.title,
            t.duration_ms,
            entry.kind,
            t.thumbnail_url,
            song=entry.song,
        )


class CatalogRows(QAbstractListModel):
    def __init__(self, assets: MediaAssetService, parent: QObject):
        super().__init__(parent)
        self._assets = assets
        self.items: tuple[Entry, ...] = ()
        self._visible: list[Entry] = []
        self._positions: dict[str, list[int]] = {}
        self._status: dict[str, tuple[str, float, str]] = {}
        self._cancellable: set[str] = set()
        self._dirty: dict[str, set[int]] | None = None
        self.urls: set[str] = set()
        self.pending: set[str] = set()

    def roleNames(self) -> dict[int, QByteArray]:
        return {
            _KEY: QByteArray(b"trackKey"),
            _TITLE: QByteArray(b"trackTitle"),
            _KIND: QByteArray(b"mediaKind"),
            _ART: QByteArray(b"artwork"),
            _DURATION: QByteArray(b"durationMs"),
            _STATE: QByteArray(b"downloadState"),
            _PROGRESS: QByteArray(b"downloadProgress"),
            _CANCEL: QByteArray(b"cancellable"),
        }

    def rowCount(self, parent: Index = _ROOT) -> int:
        return 0 if parent.isValid() else len(self._visible)

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if not index.isValid() or not 0 <= index.row() < len(self._visible):
            return None
        entry = self._visible[index.row()]
        track = entry.track
        url = entry.item.url
        state, progress, local = self._status[url]
        if role == _KEY:
            return track.key
        if role in (_TITLE, Qt.ItemDataRole.DisplayRole):
            return entry.item.title
        if role == _KIND:
            return entry.kind
        if role == _ART:
            return self._assets.url(local, entry.kind, artwork=track.thumbnail_url)
        if role == _DURATION:
            return track.duration_ms
        if role == _STATE:
            return state
        if role == _PROGRESS:
            return progress
        if role == _CANCEL:
            return url in self._cancellable and state in _ACTIVE
        return None

    def replace(self, items: tuple[Entry, ...], query: str) -> None:
        self.beginResetModel()
        self.items = items
        self.urls = {entry.item.url for entry in items}
        self._status = {url: info for url, info in self._status.items() if info[0] in _ACTIVE}
        self._check()
        self._filter(query)
        self.endResetModel()

    def search(self, query: str) -> None:
        self.beginResetModel()
        self._filter(query)
        self.endResetModel()

    def _filter(self, query: str) -> None:
        needle = search_key(query)
        self._visible = []
        self._positions = {}
        numeric = needle.isdecimal()
        for entry in self.items:
            if numeric and entry.track.number:
                if needle.lstrip("0") != str(entry.track.number):
                    continue
            elif needle not in entry.search:
                continue
            self._positions.setdefault(entry.item.url, []).append(len(self._visible))
            self._visible.append(entry)

    def _check(self) -> None:
        self.pending.clear()
        for url in self.urls:
            if url not in self._status or self._status[url][0] not in _ACTIVE:
                self._status[url] = ("checking", 0.0, "")

    def recheck(self) -> None:
        self._check()
        self._notify_all()

    def checked(self, paths: dict[str, str]) -> None:
        # Transfer events arriving after submission outrank the worker's disk snapshot.
        for url in self.urls:
            if self._status[url][0] == "checking":
                if local := paths.get(url):
                    self._status[url] = ("ready", 1.0, local)
                else:
                    self._status[url] = ("remote", 0.0, "")
                    self.pending.add(url)
        self._notify_all()

    def _notify_all(self) -> None:
        if self._visible:
            self.dataChanged.emit(self.index(0), self.index(len(self._visible) - 1), _TRANSFER)

    @contextmanager
    def transfer_batch(self) -> Iterator[None]:
        """Publish synchronous enqueue/cancel bursts together, including reentrant requests."""
        if self._dirty is not None:
            yield
            return
        self._dirty = {}
        try:
            yield
        finally:
            changes, self._dirty = self._dirty, None
            # A filter or section may have changed while the scheduler delivered events.
            rows = [i for url in changes for i in self._positions.get(url, ())]
            if rows:
                roles = set().union(*changes.values())
                self.dataChanged.emit(self.index(min(rows)), self.index(max(rows)), list(roles))

    def _notify(self, url: str, roles: list[int]) -> None:
        if self._dirty is not None:
            self._dirty.setdefault(url, set()).update(roles)
            return
        for i in self._positions.get(url, ()):
            index = self.index(i)
            self.dataChanged.emit(index, index, roles)

    def cancellable(self, url: str, enabled: bool) -> None:
        if enabled:
            self._cancellable.add(url)
        else:
            self._cancellable.discard(url)
        self._notify(url, [_CANCEL])

    def transfer(self, url: str, state: str, progress: float, path: str) -> None:
        # Remember active transfers across sections, including other owners' jobs.
        if url not in self.urls and state not in _ACTIVE:
            self._status.pop(url, None)
            return
        previous = self._status.get(url)
        self._status[url] = (state, progress, path)
        if state in ("remote", "error"):
            self.pending.add(url)
        else:
            self.pending.discard(url)
        if previous is None or url not in self.urls:
            return
        old_state, old_progress, old_path = previous
        roles = []
        if old_state != state:
            roles.append(_STATE)
            if url in self._cancellable and (state in _ACTIVE) != (old_state in _ACTIVE):
                roles.append(_CANCEL)
        if old_progress != progress:
            roles.append(_PROGRESS)
        if old_path != path:
            roles.append(_ART)
        if roles:
            self._notify(url, roles)
