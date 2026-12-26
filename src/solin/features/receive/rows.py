"""Received items in arrival order."""

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import (
    QAbstractListModel,
    QByteArray,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    Qt,
    Slot,
)

from solin.core.media.assets.service import MediaAssetService

from ..media_tree.domain import Node

type Index = QModelIndex | QPersistentModelIndex
_ROOT = QModelIndex()
_FIRST = Qt.ItemDataRole.UserRole.value + 1
_KEY, _TITLE, _ART, _KIND, _DURATION, _ADDED = range(_FIRST, _FIRST + 6)


@dataclass(frozen=True, slots=True)
class Received:
    title: str
    node: Node | None = None
    # A publication stays closed until its media are chosen.
    publication: Path | None = None
    added: bool = False
    key: str = field(default_factory=lambda: uuid4().hex)


class ReceivedRows(QAbstractListModel):
    def __init__(self, assets: MediaAssetService, parent: QObject):
        super().__init__(parent)
        self._assets = assets
        self.items: list[Received] = []

    def roleNames(self) -> dict[int, QByteArray]:
        return {
            _KEY: QByteArray(b"itemKey"),
            _TITLE: QByteArray(b"itemTitle"),
            _ART: QByteArray(b"artwork"),
            _KIND: QByteArray(b"kind"),
            _DURATION: QByteArray(b"durationMs"),
            _ADDED: QByteArray(b"added"),
        }

    def rowCount(self, parent: Index = _ROOT) -> int:
        return 0 if parent.isValid() else len(self.items)

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if not index.isValid() or not 0 <= index.row() < len(self.items):
            return None
        item = self.items[index.row()]
        node = item.node
        if role == _KEY:
            return item.key
        if role in (_TITLE, Qt.ItemDataRole.DisplayRole):
            return item.title
        if role == _ART:
            return self._assets.url(node.path, node.media_type, artwork=node.artwork) if node else ""
        if role == _KIND:
            return node.media_type if node else "publication"
        if role == _DURATION:
            return node.duration if node else 0
        return item.added if role == _ADDED else None

    @Slot(str, result=int)
    def rowOf(self, key: str) -> int:
        return next((row for row, item in enumerate(self.items) if item.key == key), -1)

    def insert(self, row: int, items: Iterable[Received]) -> None:
        values = list(items)
        if values:
            self.beginInsertRows(_ROOT, row, row + len(values) - 1)
            self.items[row:row] = values
            self.endInsertRows()

    def take(self, row: int) -> Received:
        self.beginRemoveRows(_ROOT, row, row)
        item = self.items.pop(row)
        self.endRemoveRows()
        return item

    def mark_added(self, keys: frozenset[str]) -> None:
        for row, item in enumerate(self.items):
            if item.key in keys and not item.added:
                self.items[row] = replace(item, added=True)
                self.dataChanged.emit(self.index(row), self.index(row), [_ADDED])
