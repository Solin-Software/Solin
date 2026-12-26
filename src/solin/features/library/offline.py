"""Filtered, selectable local downloads. File ownership stays with SharedDownloads."""

from bisect import bisect_left
from collections import Counter
from typing import TYPE_CHECKING
from uuid import uuid4

from PySide6.QtCore import (
    Property,
    QAbstractItemModel,
    QAbstractListModel,
    QByteArray,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    Qt,
    Signal,
    Slot,
)

from solin.core.media.assets.service import MediaAssetService
from solin.core.media.downloads import DownloadService

from ..media_tree.details import MediaDetails
from ..media_tree.domain import Node
from ..playback.queue import Track
from ..profiles.preferences import Preferences
from .downloads import Download, Inventory, SharedDownloads
from .matching import NameKey, search_key

if TYPE_CHECKING:
    from ..playback.presenter import Playback

type Index = QModelIndex | QPersistentModelIndex
_ROOT = QModelIndex()
_FIRST = Qt.ItemDataRole.UserRole.value + 1
_KEY, _TITLE, _KIND, _SIZE, _SELECTED, _ART, _MODIFIED = range(_FIRST, _FIRST + 7)


class _Rows(QAbstractListModel):
    def __init__(self, assets: MediaAssetService, order: str, parent: QObject):
        super().__init__(parent)
        self._assets = assets
        self.items: Inventory = {}
        self.visible: list[Download] = []
        self.counts: Counter[str] = Counter()
        self.size = 0
        self.selected: Inventory = {}
        self.selected_size = 0
        self.query = ""
        self.kind = "all"
        self.order = order

    def _sort_key(self, item: Download) -> tuple[int, NameKey, str]:
        field = self.order.lstrip("-")
        value = item.size if field == "size" else item.modified if field == "date" else 0
        return value, *item.order

    def _row(self, position: int) -> int:
        # Keep the index ascending for bisect, even when presentation is reversed.
        return len(self.visible) - position - 1 if self.order.startswith("-") else position

    def reorder(self, value: str) -> None:
        self.beginResetModel()
        self.order = value
        self.visible.sort(key=self._sort_key)
        self.endResetModel()

    def roleNames(self) -> dict[int, QByteArray]:
        return {
            _KEY: QByteArray(b"key"),
            _TITLE: QByteArray(b"title"),
            _KIND: QByteArray(b"mediaKind"),
            _SIZE: QByteArray(b"fileSize"),
            _SELECTED: QByteArray(b"selected"),
            _ART: QByteArray(b"artwork"),
            _MODIFIED: QByteArray(b"modifiedMs"),
        }

    def rowCount(self, parent: Index = _ROOT) -> int:
        return 0 if parent.isValid() else len(self.visible)

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if not index.isValid() or not 0 <= index.row() < len(self.visible):
            return None
        item = self.visible[self._row(index.row())]
        if role == _KEY:
            return item.key
        if role in (_TITLE, Qt.ItemDataRole.DisplayRole):
            return item.title
        if role == _KIND:
            return item.kind
        if role == _SIZE:
            return item.size
        if role == _SELECTED:
            return item.key in self.selected
        if role == _MODIFIED:
            return item.modified // 1_000_000
        if role == _ART:
            generation = item.cached.modified if item.cached else 0
            return self._assets.url(item.path, item.kind, generation=generation)
        return None

    def _matches(self, item: Download) -> bool:
        return (self.kind == "all" or self.kind == item.kind) and (
            not self.query or self.query in item.title_key or self.query in item.filename_key
        )

    def find(self, key: str) -> Download | None:
        item = self.items.get(key)
        return item if item and self._matches(item) else None

    def replace(self, items: Inventory) -> None:
        self.beginResetModel()
        self.items = items.copy()
        self.counts = Counter(item.kind for item in items.values())
        self.size = sum(item.size for item in items.values())
        self.visible = sorted(filter(self._matches, items.values()), key=self._sort_key)
        self.selected = {key: item for key, item in self.selected.items() if items.get(key) == item}
        self.selected_size = sum(item.size for item in self.selected.values())
        self.endResetModel()

    def filter(self, query: str, kind: str) -> None:
        self.beginResetModel()
        self.query = search_key(query)
        self.kind = kind
        self.visible = sorted(filter(self._matches, self.items.values()), key=self._sort_key)
        self.selected.clear()
        self.selected_size = 0
        self.endResetModel()

    def publish(self, item: Download) -> None:
        # Locate by the same total ordering as the initial scan. No positions to
        # rebuild, even when a completed batch inserts near the top of the list.
        if old := self.items.get(item.key):
            self.counts[old.kind] -= 1
            self.size -= old.size
            if self._matches(old):
                position = bisect_left(self.visible, self._sort_key(old), key=self._sort_key)
                row = self._row(position)
                self.beginRemoveRows(_ROOT, row, row)
                self.visible.pop(position)
                self.endRemoveRows()
            if self.selected.pop(old.key, None):
                self.selected_size -= old.size
        self.items[item.key] = item
        self.counts[item.kind] += 1
        self.size += item.size
        if self._matches(item):
            position = bisect_left(self.visible, self._sort_key(item), key=self._sort_key)
            row = len(self.visible) - position if self.order.startswith("-") else position
            self.beginInsertRows(_ROOT, row, row)
            self.visible.insert(position, item)
            self.endInsertRows()

    def toggle(self, item: Download) -> None:
        if self.selected.pop(item.key, None):
            self.selected_size -= item.size
        else:
            self.selected[item.key] = item
            self.selected_size += item.size
        index = self.index(self._row(bisect_left(self.visible, self._sort_key(item), key=self._sort_key)))
        self.dataChanged.emit(index, index, [_SELECTED])

    def select_visible(self, select: bool) -> None:
        self.selected = {item.key: item for item in self.visible} if select else {}
        self.selected_size = sum(item.size for item in self.selected.values())
        if self.visible:
            self.dataChanged.emit(self.index(0), self.index(len(self.visible) - 1), [_SELECTED])


class OfflineLibrary(QObject):
    sendRequested = Signal(object, arguments=["nodes"])
    changed = Signal()
    deletionFinished = Signal(int, int, arguments=["removed", "failed"])

    def __init__(
        self,
        shared: SharedDownloads,
        downloads: DownloadService,
        assets: MediaAssetService,
        player: "Playback",
        settings: Preferences,
        parent: QObject,
    ):
        super().__init__(parent)
        self._shared = shared
        self._player = player
        self._settings = settings
        self._rows = _Rows(assets, settings.data.options.download_sort, self)
        self._active = False
        self._closed = False
        self._deleting = False
        self._query = ""
        self._confirmation: tuple[Download, ...] = ()
        downloads.changed.connect(self._transfer)
        shared.changed.connect(self._changed)
        shared.reloaded.connect(self._reload)
        shared.published.connect(self._publish)

    @Property(QAbstractItemModel, constant=True)
    def model(self) -> _Rows:
        return self._rows

    @Property(str, notify=changed)
    def sortOrder(self) -> str:
        return self._rows.order

    @Slot(str)
    def setSortOrder(self, value: str) -> None:
        if not self._closed and not self._deleting and self._settings.set_download_sort(value):
            self._rows.reorder(value)
            self.changed.emit()

    @Property(bool, constant=True)
    def includesImages(self) -> bool:
        return self._shared.includes_images

    @Property(bool, notify=changed)
    def busy(self) -> bool:
        return bool(self._shared.busy)

    @Property(bool, notify=changed)
    def failed(self) -> bool:
        return bool(self._shared.failed)

    @Property(bool, notify=changed)
    def deleting(self) -> bool:
        return self._deleting

    @Property(str, notify=changed)
    def query(self) -> str:
        return self._query

    @Property(str, notify=changed)
    def mediaFilter(self) -> str:
        return self._rows.kind

    @Property(int, notify=changed)
    def totalCount(self) -> int:
        return len(self._rows.items)

    @Property(float, notify=changed)
    def totalSize(self) -> int:
        return self._rows.size

    @Property(int, notify=changed)
    def videoCount(self) -> int:
        return self._rows.counts["video"]

    @Property(int, notify=changed)
    def audioCount(self) -> int:
        return self._rows.counts["audio"]

    @Property(int, notify=changed)
    def imageCount(self) -> int:
        return self._rows.counts["image"]

    @Property(int, notify=changed)
    def visibleCount(self) -> int:
        return len(self._rows.visible)

    @Property(int, notify=changed)
    def selectedCount(self) -> int:
        return len(self._rows.selected)

    @Property(float, notify=changed)
    def selectedSize(self) -> int:
        return self._rows.selected_size

    @Property(bool, notify=changed)
    def allVisibleSelected(self) -> bool:
        return bool(self._rows.visible) and len(self._rows.selected) == len(self._rows.visible)

    def close(self) -> None:
        self.setActive(False)
        self._closed = True

    @Slot(bool)
    def setActive(self, active: bool) -> None:
        if self._closed or self._active == active:
            return
        self._active = active
        if active:
            self.refresh()
        else:
            self.cancelDelete()
            self.clearSelection()

    @Slot()
    def refresh(self) -> None:
        if not self._closed:
            self.cancelDelete()
            self._shared.reload()

    @Slot(str, str, float, str)
    def _transfer(self, _url: str, state: str, _fraction: float, path: str) -> None:
        if self._active and state == "ready" and path:
            self._shared.ready(path)

    @Slot()
    def _changed(self) -> None:
        if not self._closed:
            self.changed.emit()

    @Slot(object)
    def _reload(self, items: Inventory) -> None:
        if not self._closed:
            self.cancelDelete()
            self._rows.replace(items)

    @Slot(object)
    def _publish(self, items: Inventory) -> None:
        if not self._closed:
            for item in items.values():
                self._rows.publish(item)

    @Slot(str)
    def setQuery(self, query: str) -> None:
        if not self._closed and not self._deleting and query != self._query:
            self._query = query
            self._filter(self._rows.kind)

    @Slot(str)
    def setFilter(self, kind: str) -> None:
        if self._closed or self._deleting or kind == self._rows.kind:
            return
        if kind in ("all", "audio", "video") or (kind == "image" and self.includesImages):
            self._filter(kind)

    def _filter(self, kind: str) -> None:
        self.cancelDelete()
        self._rows.filter(self._query.strip(), kind)
        self.changed.emit()

    @Slot(str)
    def send(self, key: str) -> None:
        if self._active and not self.busy and not self._deleting and (item := self._rows.find(key)):
            details = MediaDetails(
                original_filename=item.filename, source_url=item.cached.url if item.cached else ""
            )
            node = Node(
                uuid4().hex, "media", item.title, path=item.path, media_type=item.kind, details=details
            )
            self.sendRequested.emit((node,))

    @Slot(str)
    def play(self, key: str) -> None:
        if self._active and not self._deleting and (item := self._rows.find(key)):
            self._player.request((Track(key, item.path, item.title, 0, item.kind, context="downloads"),), key)

    @Slot(str)
    def toggle(self, key: str) -> None:
        if self._active and not self._deleting and (item := self._rows.find(key)):
            self.cancelDelete()
            self._rows.toggle(item)
            self.changed.emit()

    @Slot()
    def toggleVisible(self) -> None:
        if self._active and not self._deleting and self._rows.visible:
            self.cancelDelete()
            self._rows.select_visible(not self.allVisibleSelected)
            self.changed.emit()

    @Slot()
    def clearSelection(self) -> None:
        # Leaving the view ends selection. An in-flight operation owns its own immutable targets.
        if not self._closed and (not self._deleting or not self._active) and self._rows.selected:
            self.cancelDelete()
            self._rows.select_visible(False)
            self.changed.emit()

    @Slot(str, result=int)
    def prepareSingleDelete(self, key: str) -> int:
        self.cancelDelete()
        if self._active and not self.busy and (item := self._rows.find(key)):
            self._confirmation = (item,)
        return len(self._confirmation)

    @Slot(result=int)
    def prepareDelete(self) -> int:
        self.cancelDelete()
        if self._active and not self.busy:
            self._confirmation = tuple(self._rows.selected.values())
        return len(self._confirmation)

    @Slot()
    def cancelDelete(self) -> None:
        self._confirmation = ()

    @Slot()
    def confirmDelete(self) -> None:
        targets, self._confirmation = self._confirmation, ()
        if not targets or not self._active or self.busy:
            return
        if any(self._rows.find(item.key) != item for item in targets):
            self.deletionFinished.emit(0, len(targets))
            return
        self._deleting = True
        self._shared.remove_many(targets, self._deleted)

    def _deleted(self, removed: int, failed: int) -> None:
        self._deleting = False
        if not self._closed:
            self.deletionFinished.emit(removed, failed)
