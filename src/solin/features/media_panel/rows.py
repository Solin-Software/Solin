"""Read-only rows of a shared tree, expanded independently of the page that edits it."""

from PySide6.QtCore import (
    QAbstractListModel,
    QByteArray,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    Qt,
    Slot,
)

from ..media_tree.domain import Tree
from ..media_tree.projection import RowChange, visible
from ..media_tree.rows import TreeRows, bands

type Index = QModelIndex | QPersistentModelIndex
_ENTRY = Qt.ItemDataRole.UserRole.value + 1
_ROOT = QModelIndex()


class PanelRows(QAbstractListModel):
    def __init__(self, parent: QObject):
        super().__init__(parent)
        self._source: TreeRows | None = None
        self._tree = Tree()
        self._keys: tuple[str, ...] = ()
        self._collapsed: dict[str, bool] = {}

    @property
    def tree(self) -> Tree:
        return self._tree

    def roleNames(self) -> dict[int, QByteArray]:
        return {_ENTRY: QByteArray(b"entry")}

    def rowCount(self, parent: Index = _ROOT) -> int:
        return 0 if parent.isValid() else len(self._keys)

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if not self._source or not index.isValid() or not 0 <= index.row() < len(self._keys):
            return None
        tree, key = self._tree, self._keys[index.row()]
        node = tree.by_id[key]
        if role == Qt.ItemDataRole.DisplayRole:
            return node.title
        if role != _ENTRY:
            return None
        following = index.row() + 1
        return self._source.describe(node) | dict(
            depth=tree.depth[key],
            bands=bands(tree, node.parent),
            nextDepth=tree.depth[self._keys[following]] if following < len(self._keys) else 0,
            count=tree.end[key] - tree.start[key] - 1,
            collapsed=self._collapsed.get(key, False),
        )

    @Slot(str, result=int)
    def position(self, key: str) -> int:
        return self._keys.index(key) if key in self._keys else -1

    def show(self, source: TreeRows | None, collapsed: dict[str, bool]) -> None:
        """Replace the whole tree. An absent source empties the list."""
        self.beginResetModel()
        self._source = source
        self._tree = source.tree if source else Tree()
        self._collapsed = collapsed
        self._keys = tuple(visible(self._tree, collapsed))
        self.endResetModel()

    def synchronize(self) -> dict[str, bool]:
        """Follow an edit of the same tree. Return the groups that it added."""
        assert self._source
        tree = self._source.tree
        added = {
            key: tree.by_id[key].collapsed for key in tree.children if key and key not in self._collapsed
        }
        self._collapsed.update(added)
        self._publish(tree)
        self._refresh(0, len(self._keys))
        return added

    @Slot()
    def refresh_files(self) -> None:
        self._refresh(0, len(self._keys))

    def toggle(self, key: str) -> bool:
        """Expand or collapse a visible group and return its new state."""
        collapsed = self._collapsed[key] = not self._collapsed.get(key, False)
        row = self._keys.index(key)
        self._publish(self._tree)
        self._refresh(row, 1)
        return collapsed

    def _publish(self, tree: Tree) -> None:
        keys = tuple(visible(tree, self._collapsed))
        change = RowChange.between(self._keys, keys)
        first, stop = change.first, change.first + change.removed
        if change.removed:
            self.beginRemoveRows(_ROOT, first, stop - 1)
            self._keys = self._keys[:first] + self._keys[stop:]
            self.endRemoveRows()
        # Rows that survive the removal exist in both trees.
        self._tree = tree
        if change.inserted:
            self.beginInsertRows(_ROOT, first, first + change.inserted - 1)
            self._keys = keys
            self.endInsertRows()

    def _refresh(self, first: int, count: int) -> None:
        if count:
            self.dataChanged.emit(self.index(first), self.index(first + count - 1))
