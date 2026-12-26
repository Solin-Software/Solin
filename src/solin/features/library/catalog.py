"""Session-owned presentation of JW songs and original songs."""

import re
from dataclasses import dataclass
from uuid import uuid4

from PySide6.QtCore import Property, QAbstractItemModel, QObject, Signal, Slot

from solin.core.jw.meps import lang_to_meps
from solin.core.languages import media_language_label
from solin.core.media.assets.service import MediaAssetService
from solin.core.media.catalog import MediaCatalog
from solin.core.media.downloads import DownloadItem, DownloadService, DownloadSummary
from solin.core.tasks import Tasks

from ..media_tree.details import MediaDetails
from ..media_tree.domain import Node
from ..music.catalog import Section, Snapshot
from ..music.service import MusicLibrary
from ..playback.presenter import Playback
from ..playback.queue import Order
from ..profiles.preferences import Preferences
from .rows import CatalogRows, entries, playlist


@dataclass(frozen=True, slots=True)
class _Intent:
    token: str
    items: tuple[DownloadItem, ...]


class LibraryCatalog(QObject):
    sendRequested = Signal(object, arguments=["nodes"])
    changed = Signal()
    sectionChanged = Signal()
    queryChanged = Signal()
    pendingChanged = Signal()
    batchActiveChanged = Signal()
    batchProgressChanged = Signal()
    downloadFailed = Signal(str, arguments=["key"])
    batchConfirmation = Signal(str, str, str, int, arguments=["token", "section", "language", "count"])
    batchFinished = Signal(str, int, bool, arguments=["section", "failed", "cancelled"])

    def __init__(
        self,
        music: MusicLibrary,
        downloads: DownloadService,
        catalog: MediaCatalog,
        player: Playback,
        settings: Preferences,
        assets: MediaAssetService,
        parent: QObject,
    ):
        super().__init__(parent)
        self.tasks = Tasks(self, concurrency=1)
        self._music = music
        self._downloads = downloads
        self._catalog = catalog
        self._player = player
        self._settings = settings
        self._rows = CatalogRows(assets, self)
        self._section = Section.VIDEO
        self._query = ""
        self._snapshot: Snapshot | None = None
        self._quality = 0
        self._checking = False
        self._error = ""
        self._closed = False
        self._manual: dict[str, tuple[str, str]] = {}
        self._intent: _Intent | None = None
        self._batches: dict[Section, str] = {}
        self._summaries: dict[Section, DownloadSummary] = {}
        music.changed.connect(self._sync)
        music.tasks.idle.connect(self._settled)
        settings.videoQualityChanged.connect(self._sync)
        downloads.changed.connect(self._transfer)
        downloads.itemChanged.connect(self._item)
        downloads.batchChanged.connect(self._batch)
        self._sync()
        # A lazy view may have missed the idle edge after a failed language lookup.
        # The service coalesces an ongoing lookup and ignores requests before start.
        if music.language_unavailable:
            music.refresh(self._section)

    @Property(QAbstractItemModel, constant=True)
    def rows(self) -> CatalogRows:
        return self._rows

    @Slot(str)
    def setSection(self, value: str) -> None:
        if self._closed or value not in Section or value == self._section:
            return
        self._select(Section(value))

    section = Property(str, lambda self: self._section.value, setSection, notify=sectionChanged)

    @Slot(str)
    def setQuery(self, value: str) -> None:
        if not self._closed and self._query != value:
            self._query = value
            self._rows.search(value)
            self.queryChanged.emit()
            self.changed.emit()

    query = Property(str, lambda self: self._query, setQuery, notify=queryChanged)

    @Property(int, notify=changed)
    def count(self) -> int:
        return self._rows.rowCount()

    @Property(int, notify=changed)
    def totalCount(self) -> int:
        return len(self._rows.items)

    def _available(self, section: Section) -> bool:
        snapshot = self._music.snapshot(section)
        return bool(snapshot and (snapshot.collection or snapshot.refreshing))

    @Property(bool, notify=changed)
    def audioAvailable(self) -> bool:
        return self._available(Section.AUDIO)

    @Property(bool, notify=changed)
    def videoAvailable(self) -> bool:
        return self._available(Section.VIDEO)

    @Property(bool, notify=changed)
    def loading(self) -> bool:
        return not self._rows.items and not self._error and (not self._snapshot or self._snapshot.refreshing)

    @Property(bool, notify=changed)
    def refreshing(self) -> bool:
        return bool(self._snapshot and self._snapshot.refreshing)

    @Property(str, notify=changed)
    def error(self) -> str:
        return self._error or (self._snapshot.error if self._snapshot else "")

    @Property(bool, notify=changed)
    def fallback(self) -> bool:
        return bool(self._snapshot and self._snapshot.fallback)

    @Property(str, notify=changed)
    def requestedLanguage(self) -> str:
        return self._snapshot.requested.language if self._snapshot else self._settings.media_code

    @Property(str, notify=changed)
    def effectiveLanguage(self) -> str:
        if self._snapshot and self._snapshot.collection:
            return self._snapshot.collection.key.language
        return ""

    @Property(str, notify=changed)
    def fallbackLabel(self) -> str:
        # A fallback uses a shipped interface language. The full JW picker stays out of this view.
        snapshot = self._snapshot
        if snapshot and snapshot.fallback and snapshot.collection:
            return media_language_label(snapshot.collection.key.language)
        return ""

    @Slot()
    def _settled(self) -> None:
        if not self._closed and self._music.language_unavailable:
            self._error = "unavailable"
            self.changed.emit()

    @Slot()
    def _sync(self) -> None:
        if not self._closed:
            self._select(self._section)

    def _select(self, section: Section) -> None:
        if (
            section == Section.AUDIO
            and not self.audioAvailable
            and (self.videoAvailable or self._music.snapshot(Section.AUDIO) is None)
        ):
            section = Section.VIDEO
        elif section == Section.VIDEO and not self.videoAvailable:
            audio = self._music.snapshot(Section.AUDIO)
            if audio and audio.collection:
                section = Section.AUDIO
        previous, self._section = self._section, section
        old, self._snapshot = self._snapshot, self._music.snapshot(section)
        collection = self._snapshot.collection if self._snapshot else None
        quality = self._settings.data.options.video_quality if collection and collection.key.video else 0
        if self._snapshot is not None and self._error == "unavailable":
            self._error = ""
        if (
            previous != section
            or collection is not (old.collection if old else None)
            or quality != self._quality
        ):
            self._quality = quality
            if self._error == "storage":
                self._error = ""
            self._intent = None
            self._rows.replace(tuple(entries(collection, quality)) if collection else (), self._query)
            self._scan()
        if previous != section:
            self.sectionChanged.emit()
            self.batchActiveChanged.emit()
            self.batchProgressChanged.emit()
        self.changed.emit()

    @Slot()
    def refresh(self) -> None:
        if self._closed:
            return
        self._error = ""
        self._music.refresh(self._section)
        if self._section != Section.CLIPS:
            other = Section.AUDIO if self._section == Section.VIDEO else Section.VIDEO
            if self._music.snapshot(other) and not self._available(other):
                self._music.refresh(other)
        self.changed.emit()

    @Property(bool, notify=changed)
    def checking(self) -> bool:
        return self._checking

    @Slot()
    def invalidate(self) -> None:
        if not self._closed and self._rows.items:
            self._intent = None
            self._rows.recheck()
            self._scan()
            self.changed.emit()

    def _scan(self) -> None:
        self.tasks.close()
        self.pendingChanged.emit()
        self._checking = bool(self._rows.urls)
        if self._checking:
            catalog, urls = self._catalog, tuple(self._rows.urls)
            self.tasks.start(lambda _: catalog.cached_paths(urls), self._checked)

    def _checked(self, paths: dict[str, str] | None) -> None:
        self._checking = False
        self._error = "storage" if paths is None else ""
        self._rows.checked(paths or {})
        self.pendingChanged.emit()
        self.changed.emit()

    def node(self, key: str) -> Node | None:
        """Capture one new occurrence from the current edition and selected quality."""
        if self._closed or not self._snapshot or not (collection := self._snapshot.collection):
            return None
        entry = next((entry for entry in self._rows.items if entry.track.key == key), None)
        if not entry:
            return None
        track = entry.track
        language = collection.key.language
        # Original songs have no display number. Their natural key retains the publication track.
        identity = re.fullmatch(r"pub-([a-z0-9]+)_(.+)_([1-9][0-9]{0,8})_(AUDIO|VIDEO)", key)
        details = MediaDetails(
            key_symbol=identity[1] if identity else "",
            track=int(identity[3]) if identity else track.number or 0,
            language=language,
            meps_language=lang_to_meps(language),
            base_duration_ticks=track.duration_ms * 10_000,
            source_url=entry.item.url,
        )
        return Node(
            uuid4().hex,
            "media",
            entry.item.title,
            path=entry.item.url,
            media_type=entry.kind,
            duration=track.duration_ms,
            artwork=track.thumbnail_url,
            details=details,
        )

    @Slot(str)
    def send(self, key: str) -> None:
        if node := self.node(key):
            self.sendRequested.emit((node,))

    @Slot(str)
    def play(self, key: str) -> None:
        items = self._rows.items
        if not self._closed:
            for index, entry in enumerate(items):
                if entry.track.key == key:
                    self._player.request(playlist(items[index:] + items[:index]), key)
                    return

    @Slot()
    def playAll(self) -> None:
        if not self._closed and (items := self._rows.items):
            self._player.request(playlist(items), items[0].track.key, order=Order.NEXT)

    @Slot()
    def shuffle(self) -> None:
        if not self._closed and self._rows.items:
            self._player.request(playlist(self._rows.items), "", order=Order.RANDOM)

    @Slot(str)
    def download(self, key: str) -> None:
        if self._closed:
            return
        for entry in self._rows.items:
            if entry.track.key == key and entry.item.url in self._rows.pending:
                url = entry.item.url
                owner = uuid4().hex
                self._manual[url] = (owner, key)
                if not self._music.download(self._section, key, owner=owner):
                    del self._manual[url]
                    self.downloadFailed.emit(key)
                elif self._manual.get(url) == (owner, key):
                    self._rows.cancellable(url, True)
                return

    @Slot(str)
    def cancelDownload(self, key: str) -> None:
        for entry in self._rows.items:
            if entry.track.key == key and (manual := self._manual.get(entry.item.url)):
                self._downloads.cancel(manual[0])
                return

    @Slot(str, str, float, str)
    def _transfer(self, url: str, state: str, progress: float, path: str) -> None:
        if not self._closed:
            pending = bool(self._rows.pending)
            self._rows.transfer(url, state, progress, path)
            if pending != bool(self._rows.pending):
                self.pendingChanged.emit()

    @Slot(str, str, str, float, str)
    def _item(self, owner: str, url: str, state: str, progress: float, path: str) -> None:
        manual = self._manual.get(url)
        if manual and owner == manual[0] and state in ("ready", "cancelled", "error"):
            del self._manual[url]
            self._rows.cancellable(url, False)
            if state == "error":
                self.downloadFailed.emit(manual[1])

    @Property(bool, notify=pendingChanged)
    def hasPending(self) -> bool:
        return bool(self._rows.pending)

    @property
    def pendingCount(self) -> int:
        return len(self._rows.pending)

    @Property(bool, notify=batchActiveChanged)
    def batchActive(self) -> bool:
        return self._section in self._batches

    @Property(float, notify=batchProgressChanged)
    def batchProgress(self) -> float:
        return summary.progress if (summary := self._summaries.get(self._section)) else 0.0

    @Property(int, notify=batchProgressChanged)
    def batchTotal(self) -> int:
        return summary.total if (summary := self._summaries.get(self._section)) else 0

    @Property(int, notify=batchProgressChanged)
    def batchFailed(self) -> int:
        return summary.failed if (summary := self._summaries.get(self._section)) else 0

    @Slot()
    def requestBatch(self) -> None:
        if self._closed or self._checking or self.batchActive or not self._rows.pending:
            return
        items = tuple(entry.item for entry in self._rows.items if entry.item.url in self._rows.pending)
        self._intent = _Intent(uuid4().hex, items)
        self.batchConfirmation.emit(
            self._intent.token, self.section, self.effectiveLanguage, self.pendingCount
        )

    @Slot(str)
    def confirmBatch(self, token: str) -> None:
        if not self._intent or self._intent.token != token:
            return
        intent, self._intent = self._intent, None
        items = tuple(item for item in intent.items if item.url in self._rows.pending)
        if items:
            self._batches[self._section] = token
            self._summaries.pop(self._section, None)
            with self._rows.transfer_batch():
                self._downloads.request_batch(token, items)

    @Slot()
    def cancelBatch(self) -> None:
        if owner := self._batches.get(self._section):
            with self._rows.transfer_batch():
                self._downloads.cancel(owner)

    @Slot(str, object)
    def _batch(self, owner: str, summary: DownloadSummary) -> None:
        for section, token in self._batches.items():
            if owner != token:
                continue
            previous = self._summaries.get(section)
            if previous == summary:
                return
            self._summaries[section] = summary
            if summary.finished:
                del self._batches[section]
                self.batchFinished.emit(section.value, summary.failed, bool(summary.cancelled))
            if section == self._section:
                if previous is None or summary.finished:
                    self.batchActiveChanged.emit()
                self.batchProgressChanged.emit()
            return

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.tasks.close()
        self._intent = None
        owners = [owner for owner, _ in self._manual.values()] + list(self._batches.values())
        self._manual.clear()
        self._batches.clear()
        for owner in owners:
            self._downloads.cancel(owner)
