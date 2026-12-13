"""Presentation data and asynchronous cover loading for the playlist catalog."""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import IntEnum

from PySide6.QtCore import QAbstractListModel, QModelIndex, QObject, Property, Qt, Signal, Slot
from solin.core.i18n.strings import tr_item_count
from solin.ui.text_search import normalize_search

from .covers import CatalogCover, PlaylistCoverLoader


@dataclass(frozen=True, slots=True)
class CatalogEntry:
    key: str
    playlist_id: str
    name: str
    count: int
    cover: CatalogCover | None
    enabled: bool = True
    cover_key: str = ""

    def matches(self, terms: list[str]) -> bool:
        if not terms:
            return True
        name = normalize_search(self.name)
        return all(term in name for term in terms)


_ROOT_INDEX = QModelIndex()


class CatalogRole(IntEnum):
    KEY = Qt.ItemDataRole.UserRole + 1
    TITLE = Qt.ItemDataRole.UserRole + 2
    COUNT = Qt.ItemDataRole.UserRole + 3
    COUNT_LABEL = Qt.ItemDataRole.UserRole + 4
    COVER = Qt.ItemDataRole.UserRole + 5
    AVAILABLE = Qt.ItemDataRole.UserRole + 6


class PlaylistCatalogModel(QAbstractListModel):
    """Stable catalog entries with an in-memory, accent-insensitive name filter."""

    def __init__(self, covers: PlaylistCoverLoader, parent: QObject):
        super().__init__(parent)
        self._covers = covers
        self._entries: dict[str, CatalogEntry] = {}
        self._visible: list[str] = []
        self._terms: list[str] = []

    def roleNames(self):
        return {
            CatalogRole.KEY: b"entryKey",
            CatalogRole.TITLE: b"entryTitle",
            CatalogRole.COUNT: b"itemCount",
            CatalogRole.COUNT_LABEL: b"countLabel",
            CatalogRole.COVER: b"coverKey",
            CatalogRole.AVAILABLE: b"entryAvailable",
        }

    def rowCount(self, parent=_ROOT_INDEX):
        return 0 if parent.isValid() else len(self._visible)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self._visible):
            return None
        entry = self._entries[self._visible[index.row()]]
        match role:
            case CatalogRole.KEY:
                return entry.key
            case CatalogRole.TITLE | Qt.ItemDataRole.DisplayRole:
                return entry.name
            case CatalogRole.COUNT:
                return entry.count
            case CatalogRole.COUNT_LABEL:
                return tr_item_count(entry.count)
            case CatalogRole.COVER:
                return entry.cover_key
            case CatalogRole.AVAILABLE:
                return entry.enabled
        return None

    @Slot(int, result=bool)
    def isAvailable(self, row: int) -> bool:
        return 0 <= row < len(self._visible) and self._entries[self._visible[row]].enabled

    def entry(self, key: str) -> CatalogEntry | None:
        return self._entries.get(key)

    def set_entries(self, entries: list[CatalogEntry], *, refresh_covers: bool = False) -> None:
        updated = {}
        for entry in entries:
            previous = self._entries.get(entry.key)
            updated[entry.key] = self._with_cover_key(entry, previous, refresh_cover=refresh_covers)
        for key in self._entries.keys() - updated.keys():
            self._covers.discard(self._entries[key].cover_key)
        self._publish(updated)

    def update_entry(self, entry: CatalogEntry, *, refresh_cover: bool = False) -> None:
        previous = self._entries.get(entry.key)
        updated = self._with_cover_key(entry, previous, refresh_cover=refresh_cover)
        self._publish({**self._entries, entry.key: updated})

    def set_enabled(self, key: str, enabled: bool) -> None:
        entry = self._entries.get(key)
        if entry is not None and entry.enabled != enabled:
            self.update_entry(replace(entry, enabled=enabled))

    def set_filter(self, query: str) -> None:
        terms = normalize_search(query).split()
        if terms != self._terms:
            self._terms = terms
            self._publish(self._entries)

    def refresh_language(self) -> None:
        if self._visible:
            self.dataChanged.emit(self.index(0), self.index(len(self._visible) - 1),
                                  [CatalogRole.COUNT_LABEL])

    def invalidate_cover(self, playlist_id: str, media_id: str) -> None:
        for key, entry in self._entries.items():
            if entry.playlist_id == playlist_id and entry.cover and entry.cover.media_id == media_id:
                self._covers.discard(entry.cover_key)
                self._publish({
                    **self._entries, key: replace(entry, cover_key=self._covers.add(entry.cover)),
                })
                return

    def _with_cover_key(
        self, entry: CatalogEntry, previous: CatalogEntry | None, *, refresh_cover: bool,
    ) -> CatalogEntry:
        if previous is not None:
            if entry.cover == previous.cover:
                if refresh_cover:
                    self._covers.refresh(previous.cover_key)
                return replace(entry, cover_key=previous.cover_key)
            self._covers.discard(previous.cover_key)
        return replace(entry, cover_key=self._covers.add(entry.cover))

    def _publish(self, entries: dict[str, CatalogEntry]) -> None:
        visible = [
            key for key, entry in entries.items()
            if entry.matches(self._terms)
        ]
        if visible != self._visible:
            self.beginResetModel()
            self._entries = entries
            self._visible = visible
            self.endResetModel()
            return
        previous, self._entries = self._entries, entries
        for row, key in enumerate(visible):
            if entries[key] != previous[key]:
                index = self.index(row)
                self.dataChanged.emit(index, index)


class PlaylistCatalogBridge(QObject):
    """Translate QML gestures into catalog commands and expose page status."""

    statusChanged = Signal()
    pageVisibleChanged = Signal()
    openRequested = Signal(bool, str)
    createRequested = Signal(bool)
    renameRequested = Signal(bool, str)
    deleteRequested = Signal(bool, str)
    resetSyncRequested = Signal(str)
    exportRequested = Signal(bool, str, str)
    importRequested = Signal(str)
    retryRequested = Signal()

    def __init__(self, covers: PlaylistCoverLoader, parent: QObject):
        super().__init__(parent)
        self.personal = PlaylistCatalogModel(covers, self)
        self.linked = PlaylistCatalogModel(covers, self)
        self._page_visible = False
        self._has_linked = False
        self._folder_status = "idle"
        self._can_create = False

    @Property(bool, notify=pageVisibleChanged)
    def pageVisible(self):
        return self._page_visible

    def set_page_visible(self, visible: bool) -> None:
        if visible != self._page_visible:
            self._page_visible = visible
            self.pageVisibleChanged.emit()

    @Property(bool, notify=statusChanged)
    def hasLinkedFolder(self):
        return self._has_linked

    @Property(str, notify=statusChanged)
    def linkedStatus(self):
        return self._folder_status

    @Property(bool, notify=statusChanged)
    def canCreateFolder(self):
        return self._can_create

    def set_status(self, configured: bool, status: str, can_create: bool) -> None:
        if (configured, status, can_create) != (self._has_linked, self._folder_status, self._can_create):
            self._has_linked, self._folder_status, self._can_create = configured, status, can_create
            self.statusChanged.emit()

    @Slot(str)
    def setQuery(self, query: str):
        self.personal.set_filter(query)
        self.linked.set_filter(query)

    @Slot(bool, str, str, str)
    def activate(self, linked: bool, key: str, action: str, file_format: str = ""):
        entry = (self.linked if linked else self.personal).entry(key)
        if entry is None or not entry.enabled:
            return
        if action == "open":
            self.openRequested.emit(linked, key)
        elif action == "rename":
            self.renameRequested.emit(linked, key)
        elif action == "delete":
            self.deleteRequested.emit(linked, key)
        elif action == "reset" and linked:
            self.resetSyncRequested.emit(key)
        elif action == "export" and file_format in {"solin", "jwl"}:
            self.exportRequested.emit(linked, key, file_format)

    @Slot(bool)
    def create(self, linked: bool):
        if not linked or self._can_create:
            self.createRequested.emit(linked)

    @Slot(str)
    def importFile(self, file_format: str):
        if file_format in {"solin", "jwl"}:
            self.importRequested.emit(file_format)

    @Slot()
    def retry(self):
        if self._has_linked and self._folder_status == "error":
            self.retryRequested.emit()
