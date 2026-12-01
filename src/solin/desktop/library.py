"""Qt Quick adapter for Solin's JW catalogs and persistent media cache.

Pass the application-owned cache and songs store to the page model. The host
owns the model and calls close() before deleting it or releasing those services.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Property, Qt, QTimer, Signal, Slot

from solin.core.foundation.qt_threads import stop_owned_qthread
from solin.core.foundation.runtime_paths import RuntimePaths
from solin.core.jw.clip_fetch import ClipFetchThread, ClipFetchThreadFactory
from solin.core.jw.language_context import jw_media_language_context
from solin.core.media.cache_delete import CacheDeletionSession, CacheDeletionSessionFactory
from solin.core.media.cache_listing import CachedMediaItem
from solin.core.media.cache_scan import CacheScanSession, CacheScanSessionFactory
from solin.ui.qml.library import DownloadedMediaModel, DownloadedMediaProxyModel, MediaCatalogModel

if TYPE_CHECKING:
    from solin.core.i18n.manager import LanguageManager
    from solin.core.jw.songs import JWSongsStore
    from solin.core.media.cache import MediaCacheManager

log = logging.getLogger(__name__)
_DOWNLOAD_FILTERS = ("all", "video", "audio", "image")


def create_library_page_model(
    language: LanguageManager,
    paths: RuntimePaths,
    *,
    parent: QObject,
    cache_manager: MediaCacheManager,
    songs_store: JWSongsStore,
    scan_factory: CacheScanSessionFactory | None = None,
    deletion_factory: CacheDeletionSessionFactory | None = None,
    play_catalog: Callable[[str, str, str], None] | None = None,
    play_cached: Callable[[str, str, str, str], None] | None = None,
) -> LibraryPageModel:
    """Build a lazy Library using the services supplied by the composition root.

    Optional playback callbacks receive (section, url, title) or
    (path, media_type, original_url, display_title). Their presence enables the
    corresponding control. The model never starts a projection session itself.
    """
    return LibraryPageModel(
        language,
        paths,
        parent=parent,
        cache_manager=cache_manager,
        songs_store=songs_store,
        scan_factory=scan_factory,
        deletion_factory=deletion_factory,
        play_catalog=play_catalog,
        play_cached=play_cached,
    )


@dataclass(slots=True)
class _Catalog:
    items: list[dict] = field(default_factory=list)
    status: str = "idle"


class _CatalogRows(MediaCatalogModel):
    """Expose a stable URL for delegate actions across filter/refresh changes."""

    UrlRole = MediaCatalogModel.CloudQueuedRole + 1

    def roleNames(self):  # noqa: N802
        return {**super().roleNames(), self.UrlRole: b"sourceUrl"}

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if role == self.UrlRole:
            item = self.item_at(index.row())
            return str(item.get("url") or "") if item else ""
        return super().data(index, role)

    def item_for_url(self, url: str) -> dict | None:
        rows = self._url_rows.get(url)
        return self.item_at(rows[0]) if rows else None


class _DownloadRows(DownloadedMediaModel):
    def visible_item(self, path: str, proxy: DownloadedMediaProxyModel) -> CachedMediaItem | None:
        row = self._path_rows.get(path)
        if row is not None and proxy.mapFromSource(self.index(row, 0)).isValid():
            return self.item_at(row)
        return None


class LibraryPageModel(QObject):
    viewChanged = Signal()
    queryChanged = Signal()
    downloadsChanged = Signal()
    feedbackChanged = Signal()

    def __init__(
        self,
        language: LanguageManager,
        paths: RuntimePaths,
        *,
        parent: QObject,
        cache_manager: MediaCacheManager,
        songs_store: JWSongsStore,
        scan_factory: CacheScanSessionFactory | None,
        deletion_factory: CacheDeletionSessionFactory | None,
        play_catalog: Callable[[str, str, str], None] | None,
        play_cached: Callable[[str, str, str, str], None] | None,
    ) -> None:
        super().__init__(parent)
        self._language = language
        self._context = jw_media_language_context(language)
        self._jw_cache_dir: Path = paths.cache_dir
        self._cache = cache_manager
        self._songs = songs_store
        self._clip_factory = ClipFetchThreadFactory()
        self._scan_factory = scan_factory or CacheScanSessionFactory()
        self._deletion_factory = deletion_factory or CacheDeletionSessionFactory()
        self._play_catalog = play_catalog
        self._play_cached = play_cached

        self._catalog_rows = _CatalogRows(self._cache, self)
        self._download_rows = _DownloadRows(self)
        self._download_proxy = DownloadedMediaProxyModel(self)
        self._download_proxy.setSourceModel(self._download_rows)
        self._catalogs = {"songs": _Catalog(), "clips": _Catalog()}
        self._queries = {"songs": "", "clips": "", "downloads": ""}
        self._section = "songs"
        self._audio = False
        self._song_key = ""
        self._clip_generation = 0
        self._clip_thread: ClipFetchThread | None = None
        self._clip_pending: bool | None = None
        self._refresh_timer = QTimer(self, singleShot=True, interval=150)
        self._refresh_timer.timeout.connect(self._refresh_downloads_if_dirty)
        self._scan: CacheScanSession | None = None
        self._deletion: CacheDeletionSession | None = None
        self._downloads_status = "idle"
        self._downloads_dirty = True
        self._filter = "all"
        self._selected: set[str] = set()
        self._confirmation: frozenset[str] = frozenset()
        self._requested_downloads: set[str] = set()
        self._feedback = ""
        self._closed = False
        self._connections = [
            (self._songs.songs_ready, self._songs_ready),
            (self._songs.songs_failed, self._songs_failed),
            (self._cache.cache_changed, self._cache_changed),
            (self._cache.cache_removed, self._cache_removed),
            (self._cache.prefetch_error, self._download_failed),
            (language.language_changed, self._language_changed),
            (language.jw_lang_service.media_language_changed, self._language_changed),
        ]
        for signal, handler in self._connections:
            signal.connect(handler)

    @Property(QObject, constant=True)
    def catalogRows(self) -> QObject:
        return self._catalog_rows

    @Property(QObject, constant=True)
    def downloadRows(self) -> QObject:
        return self._download_proxy

    @Property(str, notify=viewChanged)
    def section(self) -> str:
        return self._section

    @Property(str, notify=queryChanged)
    def query(self) -> str:
        return self._queries[self._section]

    @Property(bool, notify=viewChanged)
    def audioAvailable(self) -> bool:
        return not self._context.is_sign_language

    @Property(bool, notify=viewChanged)
    def audioMode(self) -> bool:
        return self._audio

    @Property(str, notify=viewChanged)
    def status(self) -> str:
        if self._section == "downloads":
            return self._downloads_status
        return self._catalogs[self._section].status

    @Property(str, notify=downloadsChanged)
    def mediaFilter(self) -> str:
        return self._filter

    @Property(int, notify=downloadsChanged)
    def selectedCount(self) -> int:
        return len(self._selected)

    @Property(bool, notify=downloadsChanged)
    def deleting(self) -> bool:
        return self._deletion is not None

    @Property(int, notify=downloadsChanged)
    def confirmationCount(self) -> int:
        return len(self._confirmation)

    @Property(str, notify=feedbackChanged)
    def feedback(self) -> str:
        return self._feedback

    @Property(bool, constant=True)
    def catalogPlaybackAvailable(self) -> bool:
        return self._play_catalog is not None

    @Property(bool, constant=True)
    def cachedPlaybackAvailable(self) -> bool:
        return self._play_cached is not None

    @Slot()
    def activate(self) -> None:
        if self._closed:
            return
        if self._section == "downloads":
            self._refresh_downloads_if_dirty()
        elif self.status == "idle":
            self._load_catalog()

    @Slot(str)
    def selectSection(self, section: str) -> None:
        if self._closed or section not in self._queries or section == self._section:
            return
        self._set_selection(set())
        self._set_feedback("")
        self._section = section
        if section in self._catalogs:
            self._publish_catalog()
        self.viewChanged.emit()
        self.queryChanged.emit()
        self.activate()

    @Slot(str)
    def setQuery(self, query: str) -> None:
        if self._closed or query == self.query or (self._section == "downloads" and self.deleting):
            return
        self._queries[self._section] = query
        if self._section == "downloads":
            self._set_selection(set())
            self._download_proxy.set_query(query)
        else:
            self._publish_catalog()
        self.queryChanged.emit()

    @Slot(bool)
    def setAudioMode(self, audio: bool) -> None:
        if self._closed or self._section != "songs" or audio == self._audio:
            return
        if audio and not self.audioAvailable:
            return
        self._audio = audio
        self._load_catalog()

    @Slot()
    def refresh(self) -> None:
        if (
            self._closed
            or self.status == "loading"
            or (self._section == "downloads" and self.deleting)
        ):
            return
        self._set_feedback("")
        if self._section == "downloads":
            self._downloads_dirty = True
            self._refresh_downloads_if_dirty()
        else:
            self._load_catalog(force=True)

    def _load_catalog(self, *, force: bool = False) -> None:
        section = self._section
        self._catalogs[section] = _Catalog(status="loading")
        self._publish_catalog()
        self.viewChanged.emit()
        context = self._context
        if section == "songs":
            request = self._songs.request_for(
                api_code=context.api_code,
                fallback_code=context.fallback_code,
                is_sign_language=context.is_sign_language,
                audio_mode=self._audio,
            )
            self._song_key = request.key
            self._songs.ensure_loaded(request, force=force)
        elif self._clip_thread is None:
            self._start_clips(force)
        else:
            self._clip_pending = force

    def _start_clips(self, force: bool) -> None:
        self._clip_generation += 1
        context = self._context
        thread = self._clip_factory.create(
            self._clip_generation,
            api_code=context.api_code,
            fallback_code=context.fallback_code,
            is_sign_language=context.is_sign_language,
            force=force,
            cache_dir=self._jw_cache_dir,
            parent=self,
        )
        self._clip_thread = thread
        thread.items_ready.connect(self._clips_ready)
        thread.failed.connect(self._clips_failed)
        thread.finished.connect(self._clips_finished)
        thread.finished.connect(thread.deleteLater)
        thread.start()

    @Slot()
    def _clips_finished(self) -> None:
        self._clip_thread = None
        pending, self._clip_pending = self._clip_pending, None
        if not self._closed and pending is not None:
            self._start_clips(pending)

    @Slot(str)
    def _songs_ready(self, key: str) -> None:
        if self._closed or key != self._song_key:
            return
        # Cached notifications are queued by the shared store. A different
        # consumer may already have refreshed this request before they arrive.
        snapshot = self._songs.snapshot(key)
        if not snapshot.is_loading and not snapshot.error:
            self._catalog_result("songs", snapshot.items)

    @Slot(str, str)
    def _songs_failed(self, key: str, message: str) -> None:
        if key == self._song_key:
            self._catalog_result("songs", [], error=message or "Song catalog failed")

    @Slot(int, list, float, bool)
    def _clips_ready(self, generation: int, items: list, _time: float, _cached: bool) -> None:
        if generation == self._clip_generation:
            self._catalog_result("clips", items)

    @Slot(int, str)
    def _clips_failed(self, generation: int, message: str) -> None:
        if generation == self._clip_generation:
            self._catalog_result("clips", [], error=message or "Clip catalog failed")

    def _catalog_result(self, section: str, items: list, *, error: str = "") -> None:
        if self._closed:
            return
        if error:
            log.warning("Library %s catalog: %s", section, error)
        self._catalogs[section] = _Catalog(items, "error" if error else "ready")
        if self._section == section:
            self._publish_catalog()
            self.viewChanged.emit()

    def _publish_catalog(self) -> None:
        section = self._section
        query = self.query.strip().casefold()
        items = self._catalogs[section].items
        self._catalog_rows.set_items(
            (
                item
                for item in items
                if not query
                or query in str(item.get("title", "")).casefold()
                or (section == "songs" and query == str(item.get("number", "")))
            ),
            audio_mode=section == "songs" and self._audio,
        )

    @Slot(str)
    def _language_changed(self, _code: str) -> None:
        context = jw_media_language_context(self._language)
        if self._closed or context == self._context:
            return
        was_activated = self._section in self._catalogs and self.status != "idle"
        self._context = context
        self._song_key = ""
        self._audio = self._audio and not context.is_sign_language
        self._clip_generation += 1
        self._clip_pending = None
        if self._clip_thread is not None:
            self._clip_thread.requestInterruption()
        self._catalogs = {"songs": _Catalog(), "clips": _Catalog()}
        if was_activated:
            self.activate()
        else:
            self.viewChanged.emit()

    def _visible_catalog_item(self, url: str) -> dict | None:
        if self._closed or not url or self._section not in self._catalogs or self.status != "ready":
            return None
        return self._catalog_rows.item_for_url(url)

    @Slot(str)
    def downloadCatalogItem(self, url: str) -> None:
        if self._visible_catalog_item(url) is None or not self._cache.is_remote(url):
            return
        if (
            self._cache.is_cached(url)
            or self._cache.is_prefetching(url)
            or self._cache.is_queued(url)
        ):
            return
        self._set_feedback("")
        self._requested_downloads.add(url)
        self._cache.prefetch(url, priority=True)

    @Slot(str)
    def playCatalogItem(self, url: str) -> None:
        item = self._visible_catalog_item(url)
        if item is not None and self._play_catalog is not None:
            title = str(item.get("title", ""))
            if self._section == "songs" and item.get("number") is not None:
                title = f"{item['number']}. {title}"
            self._play_catalog(self._section, url, title)

    @Slot(str)
    def playDownloadedItem(self, path: str) -> None:
        if self._play_cached is None or not self._can_manage_downloads():
            return
        item = self._download_rows.visible_item(path, self._download_proxy)
        if item is None:
            return
        if Path(item.path).is_file():
            self._play_cached(item.path, item.media_type, item.original_url, item.display_title)
        else:
            self.refresh()

    @Slot(str)
    def _cache_changed(self, url: str) -> None:
        self._requested_downloads.discard(url)
        self._cache_removed("")

    @Slot(str)
    def _cache_removed(self, _path: str) -> None:
        if not self._closed:
            self._downloads_dirty = True
            if self._section == "downloads":
                self._refresh_timer.start()

    @Slot(str, str)
    def _download_failed(self, url: str, message: str) -> None:
        if not self._closed and url in self._requested_downloads:
            self._requested_downloads.discard(url)
            log.warning("Library download failed: %s", message)
            self._set_feedback("downloadError")

    @Slot()
    def _refresh_downloads_if_dirty(self) -> None:
        if (
            self._closed
            or self._section != "downloads"
            or not self._downloads_dirty
            or self._scan is not None
            or self._deletion is not None
            or self._confirmation
        ):
            return
        self._refresh_timer.stop()
        self._downloads_dirty = False
        self._downloads_status = "loading"
        session = self._scan_factory.create(self._cache.media_cache_dir, parent=self)
        self._scan = session
        session.results_ready.connect(self._downloads_ready)
        session.failed.connect(self._scan_failed)
        session.finished.connect(self._scan_finished)
        session.finished.connect(session.deleteLater)
        self.viewChanged.emit()
        session.start()

    @Slot(list)
    def _downloads_ready(self, items: list) -> None:
        if self._closed:
            return
        self._set_selection(self._selected.intersection(item.path for item in items))
        self._download_rows.set_items(items, self._selected)
        self._downloads_status = "ready"

    @Slot(str)
    def _scan_failed(self, message: str) -> None:
        if not self._closed:
            log.warning("Library cache scan failed: %s", message)
            self._downloads_status = "error"

    @Slot()
    def _scan_finished(self) -> None:
        self._scan = None
        if not self._closed:
            self.viewChanged.emit()
            self._refresh_downloads_if_dirty()

    def _can_manage_downloads(self) -> bool:
        return (
            not self._closed
            and self._section == "downloads"
            and self._deletion is None
            and self._scan is None
            and self.status == "ready"
        )

    @Slot(str)
    def setMediaFilter(self, value: str) -> None:
        if self._closed or self._section != "downloads" or self.deleting:
            return
        if value in _DOWNLOAD_FILTERS and value != self._filter:
            self._filter = value
            self._set_selection(set())
            self._download_proxy.set_media_filter(value)
            self.downloadsChanged.emit()

    @Slot(str)
    def toggleDownloadedSelection(self, path: str) -> None:
        if (
            self._can_manage_downloads()
            and self._download_rows.visible_item(path, self._download_proxy) is not None
        ):
            self._set_selection(self._selected.symmetric_difference({path}))

    @Slot()
    def toggleVisibleSelection(self) -> None:
        if self._can_manage_downloads():
            visible = {item.path for item in self._download_proxy.visible_items()}
            self._set_selection(set() if self._selected == visible else visible)

    def _set_selection(self, selected: set[str]) -> None:
        if selected != self._selected:
            self._selected = selected
            self._confirmation = frozenset()
            self._download_rows.set_selected_paths(selected)
            self.downloadsChanged.emit()

    @Slot()
    def requestDeletion(self) -> None:
        if self._can_manage_downloads() and self._selected:
            self._confirmation = frozenset(self._selected)
            self.downloadsChanged.emit()

    @Slot()
    def cancelDeletion(self) -> None:
        if self._confirmation:
            self._confirmation = frozenset()
            self.downloadsChanged.emit()
            if self._downloads_dirty and not self._closed:
                self._refresh_timer.start()

    @Slot()
    def confirmDeletion(self) -> None:
        if not self._confirmation or not self._can_manage_downloads():
            return
        paths = self._confirmation & {item.path for item in self._download_proxy.visible_items()}
        self.cancelDeletion()
        if not paths:
            return
        self._set_feedback("")
        session = self._deletion_factory.create(
            self._cache.media_cache_dir, sorted(paths), parent=self
        )
        self._deletion = session
        session.completed.connect(self._downloads_deleted)
        session.finished.connect(self._deletion_finished)
        session.finished.connect(session.deleteLater)
        self.downloadsChanged.emit()
        session.start()

    @Slot(list, list)
    def _downloads_deleted(self, paths: list, failures: list) -> None:
        for path in paths:
            self._cache.notify_cache_removed_threadsafe(path)
        if self._closed:
            return
        self._set_selection({path for path, _message in failures} & self._selected)
        if failures:
            log.warning("Library cache deletion failed: %s", failures)
            self._set_feedback("deleteError")

    @Slot()
    def _deletion_finished(self) -> None:
        self._deletion = None
        if not self._closed:
            self._downloads_dirty = True
            self.downloadsChanged.emit()
            self._refresh_downloads_if_dirty()

    def _set_feedback(self, value: str) -> None:
        if value != self._feedback:
            self._feedback = value
            self.feedbackChanged.emit()

    @Slot()
    def close(self) -> None:
        """Stop page work before destroying the QML engine and shared services."""
        if self._closed:
            return
        self._closed = True
        self._confirmation = frozenset()
        self._refresh_timer.stop()
        for signal, handler in self._connections:
            signal.disconnect(handler)
        self._connections.clear()
        self._catalog_rows.cleanup()
        if self._clip_thread is not None:
            stop_owned_qthread(self._clip_thread, wait_ms=3_000, logger=log, label="Clip catalog")
        if self._scan is not None:
            self._scan.cancel()
        if self._deletion is not None:
            self._deletion.cancel()
