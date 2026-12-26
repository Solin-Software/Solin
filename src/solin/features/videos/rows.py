"""List projection that keeps existing rows while sections arrive."""

from bisect import bisect_left

from PySide6.QtCore import (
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

from .catalog import Entry

type Index = QModelIndex | QPersistentModelIndex
_ROOT = QModelIndex()
_FIRST = Qt.ItemDataRole.UserRole.value + 1
_KEY, _TITLE, _ART, _DURATION, _PUBLISHED = range(_FIRST, _FIRST + 5)


class VideoRows(QAbstractListModel):
    # A grid reflows around new rows, so the view needs both ends of an edition to hold its position.
    rearranging = Signal()
    rearranged = Signal()

    def __init__(self, assets: MediaAssetService, parent: QObject):
        super().__init__(parent)
        self._assets = assets
        self._items: list[Entry] = []

    def roleNames(self) -> dict[int, QByteArray]:
        return {
            _KEY: QByteArray(b"videoKey"),
            _TITLE: QByteArray(b"videoTitle"),
            _ART: QByteArray(b"artwork"),
            _DURATION: QByteArray(b"durationMs"),
            _PUBLISHED: QByteArray(b"publishedMs"),
        }

    def rowCount(self, parent: Index = _ROOT) -> int:
        return 0 if parent.isValid() else len(self._items)

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if not index.isValid() or not 0 <= index.row() < len(self._items):
            return None
        video = self._items[index.row()].video
        if role == _KEY:
            return video.key
        if role in (_TITLE, Qt.ItemDataRole.DisplayRole):
            return video.title
        if role == _ART:
            return self._assets.url("", "video", artwork=video.thumbnail_url)
        if role == _DURATION:
            return video.duration_ms
        if role == _PUBLISHED:
            # Milliseconds exceed a C++ int, which PySide would otherwise choose.
            return float(video.published * 1000)
        return None

    @Slot(str, result=int)
    def rowOf(self, key: str) -> int:
        return next((row for row, entry in enumerate(self._items) if entry.video.key == key), -1)

    def replace(self, items: tuple[Entry, ...]) -> None:
        """Start over at the first row for another search or category."""
        self.beginResetModel()
        self._items = list(items)
        self.endResetModel()

    def update(self, items: tuple[Entry, ...]) -> None:
        """Apply a newer edition in the same order as contiguous changes."""
        orders = [entry.order for entry in items]
        moves = orders != [entry.order for entry in self._items]
        if moves:
            self.rearranging.emit()
        wanted = set(orders)
        end = len(self._items)
        while end:
            if self._items[end - 1].order in wanted:
                end -= 1
                continue
            start = end - 1
            while start and self._items[start - 1].order not in wanted:
                start -= 1
            self.beginRemoveRows(_ROOT, start, end - 1)
            del self._items[start:end]
            self.endRemoveRows()
            end = start

        row = 0
        while row < len(items):
            if row == len(self._items):
                stop = len(items)
            elif self._items[row].order == orders[row]:
                if self._items[row] != items[row]:
                    self._items[row] = items[row]
                    self.dataChanged.emit(self.index(row), self.index(row))
                row += 1
                continue
            else:
                stop = bisect_left(orders, self._items[row].order, row)
            self.beginInsertRows(_ROOT, row, stop - 1)
            self._items[row:row] = items[row:stop]
            self.endInsertRows()
            row = stop
        if moves:
            self.rearranged.emit()
