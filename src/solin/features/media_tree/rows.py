"""Incremental Qt projection. Transient drag rows never enter the storage snapshot."""

from bisect import bisect_left
from os.path import splitext

from PySide6.QtCore import (
    QAbstractListModel,
    QByteArray,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    Qt,
    QUrl,
    Signal,
    Slot,
)

from solin.core.media.assets.service import MediaAssetService
from solin.core.media.framing import ImageTransform

from .domain import Node, Tree
from .projection import Drag, RowChange, Target
from .scanner import FileRevision
from .transfers import REMOTE, Transfer

type Index = QModelIndex | QPersistentModelIndex
_ENTRY = Qt.ItemDataRole.UserRole.value + 1
_TRANSFER = _ENTRY + 1
_FRAMING = _TRANSFER + 1
_ROOT = QModelIndex()
_GAP = ""


def bands(tree: Tree, parent: str) -> list[dict[str, str]]:
    """Describe the groups that enclose a row, outermost first."""
    result = []
    while parent:
        node = tree.by_id[parent]
        result.append(dict(key=parent, tone=node.color))
        parent = node.parent
    return result[::-1]


class TreeRows(QAbstractListModel):
    # Reordering and reparenting can resize adjacent groups even at the same index.
    # Bracket the complete projection change, including any role notifications.
    reflowAboutToStart = Signal()
    reflowFinished = Signal()

    def __init__(self, tree: Tree, parent: QObject, assets: MediaAssetService):
        super().__init__(parent)
        self._assets = assets
        self.tree = tree
        self.drafts: dict[str, ImageTransform] = {}
        self.missing: set[str] = set()
        self.versions: dict[str, FileRevision] = {}
        self.drag: Drag | None = None
        self._keys: list[str] = []
        self._transfers: dict[str, Transfer] = {}

    def roleNames(self) -> dict[int, QByteArray]:
        return {
            _ENTRY: QByteArray(b"entry"),
            _TRANSFER: QByteArray(b"transferInfo"),
            _FRAMING: QByteArray(b"framing"),
        }

    def rowCount(self, parent: Index = _ROOT) -> int:
        return 0 if parent.isValid() else len(self._keys)

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if not index.isValid() or not 0 <= index.row() < len(self._keys):
            return None
        key = self._keys[index.row()]
        if role == _ENTRY:
            return self._entry(self._keys, index.row())
        if role == _FRAMING:
            return self._framing(key)
        if role == _TRANSFER:
            return self._transfer_info(key)
        if role == Qt.ItemDataRole.DisplayRole and key:
            return self.tree.by_id[key].title
        return None

    def _framing(self, key: str) -> dict:
        if not key or (node := self.tree.by_id[key]).media_type != "image":
            return {}
        value = self.drafts.get(key, node.framing)
        return dict(zoom=value.zoom, x=value.norm_x, y=value.norm_y)

    def stage(self, index: int, key: str, value: ImageTransform) -> None:
        if not 0 <= index < len(self._keys) or self._keys[index] != key:
            return
        self.drafts[key] = value
        row = self.index(index)
        self.dataChanged.emit(row, row, [_FRAMING])

    def settle(self, submitted: dict[str, ImageTransform], *, failed: bool) -> None:
        if failed and self.drafts:
            self.drafts.clear()
            if self._keys:
                self.dataChanged.emit(self.index(0), self.index(len(self._keys) - 1), [_FRAMING])
            return
        # An input arriving during this write takes precedence over its acknowledgement.
        for key, value in submitted.items():
            if self.drafts.get(key) == value:
                del self.drafts[key]

    def _transfer_info(self, key: str) -> dict:
        if not key or not (node := self.tree.by_id[key]).remote:
            return {}
        transfer = self._transfers.get(node.path, REMOTE)
        state = transfer.state_for(node.details.checksum)
        progress = 1.0 if state == "ready" else 0.0 if state == "remote" else transfer.progress
        return dict(state=state, progress=progress)

    def downloadable(self, key: str) -> str:
        node = self.tree.by_id.get(key)
        if node and node.remote and self._transfer_info(key)["state"] in ("remote", "error"):
            return node.path
        return ""

    def transfer(self, url: str, transfer: Transfer) -> None:
        if self._transfers.get(url, REMOTE) == transfer:
            return
        if transfer.state == "remote":
            self._transfers.pop(url, None)
        else:
            self._transfers[url] = transfer
        # Visible keys stay in preorder, except for the transient drag gap.
        # Notify just the matching occurrences without rebuilding thumbnail roles.
        drag = self.drag
        keys = drag.keys if drag else self._keys
        for key in self.tree.remote_keys.get(url, ()):
            row = bisect_left(keys, self.tree.start[key], key=self.tree.start.__getitem__)
            if row == len(keys) or keys[row] != key:
                continue
            if drag and drag.target and row >= drag.target.row:
                row += drag.span
            index = self.index(row)
            self.dataChanged.emit(index, index, [_TRANSFER])

    def _entry(
        self, keys: list[str] | tuple[str, ...], row: int, base: int = 0, limit: int | None = None
    ) -> dict:
        tree = self.tree
        key = keys[row]
        drag = self.drag
        following = row + 1
        end = len(keys) if limit is None else limit
        next_depth = 0
        if following < end:
            next_key = keys[following]
            if next_key:
                next_depth = tree.depth[next_key]
            elif drag and drag.target:
                next_depth = drag.target.depth
        if not key:
            assert drag and drag.target
            offset = row - drag.target.row
            kind = "media"
            media_type = ""
            nested_ends = 0
            empty = False
            if drag.origin:
                original = drag.origin.row + offset
                source = drag.original[original]
                node = tree.by_id[source]
                kind, media_type = node.kind, node.media_type
                following_depth = (
                    tree.depth[drag.original[original + 1]] if original + 1 < drag.stop else drag.origin.depth
                )
                nested_ends = max(0, tree.depth[source] - following_depth)
                empty = self._empty(source, following_depth)
            return dict(
                key="",
                kind=kind,
                mediaType=media_type,
                depth=drag.target.depth,
                title="",
                gap=True,
                first=offset == 0,
                last=offset == drag.span - 1,
                offset=offset,
                nestedEnds=nested_ends,
                empty=empty,
                bands=bands(tree, drag.target.slot.parent),
                nextDepth=next_depth,
            )
        node = tree.by_id[key]
        return self.describe(node) | dict(
            depth=tree.depth[key] - base,
            bands=bands(tree, node.parent)[base:],
            gap=False,
            nextDepth=max(0, next_depth - base),
            count=tree.end[key] - tree.start[key] - 1,
            collapsed=node.collapsed,
            empty=self._empty(key, next_depth),
        )

    def describe(self, node: Node) -> dict:
        """Describe a node regardless of where a view places it."""
        if node.remote:
            filename = QUrl(node.path).fileName()
            thumbnail = self._assets.url(node.path, node.media_type, artwork=node.artwork)
        elif node.pending or node.unsupported:
            filename = ""
            thumbnail = QUrl()
        else:
            filename = node.path
            revision = self.versions.get(node.path)
            thumbnail = self._assets.url(
                node.path, node.media_type, generation=revision.generation if revision else 0
            )
        return dict(
            key=node.id,
            kind=node.kind,
            title=node.title,
            parentKey=node.parent,
            tone=node.color,
            mediaType=node.media_type,
            format=splitext(filename)[1][1:].upper(),
            thumbnail=thumbnail,
            pending=node.pending,
            unsupported=node.unsupported,
            duration=node.details.duration(node.duration),
            trimmed=node.details.trimmed,
            missing=node.path in self.missing,
        )

    def _empty(self, key: str, next_depth: int) -> bool:
        # A gap inside the group replaces the empty drop surface.
        return (
            key in self.tree.children
            and not self.tree.by_id[key].collapsed
            and next_depth <= self.tree.depth[key]
        )

    @Slot(int, result="QVariantMap")
    def ghostEntry(self, offset: int) -> dict:
        drag = self.drag
        if not drag or not drag.origin or not 0 <= offset < drag.span:
            return {}
        entry = self._entry(drag.original, drag.origin.row + offset, drag.origin.depth, drag.stop)
        entry["transferInfo"] = self._transfer_info(entry["key"])
        entry["framing"] = self._framing(entry["key"])
        return entry

    @Slot(str, result=int)
    def position(self, key: str) -> int:
        try:
            return self._keys.index(key)
        except ValueError:
            return -1

    def check_paths(self, missing: set[str], versions: dict[str, FileRevision] | None = None) -> None:
        if versions is not None or self.missing != missing:
            if versions is not None:
                self.versions = versions
            self.missing = missing
            if self._keys:
                self.dataChanged.emit(self.index(0), self.index(len(self._keys) - 1), [_ENTRY])

    def snapshot(self) -> tuple[str, ...]:
        return tuple(self._keys)

    def _changed(self, first: int, count: int = 1) -> None:
        if count and 0 <= first < len(self._keys):
            self.dataChanged.emit(
                self.index(first),
                self.index(first + count - 1),
                [_ENTRY, _TRANSFER, _FRAMING, Qt.ItemDataRole.DisplayRole.value],
            )

    def publish(self, tree: Tree, delta: RowChange, drag: Drag | None = None) -> None:
        # A pointer drop already displaced the rows while moving the gap.
        reflow = delta.rearranged and self.drag is None
        if reflow:
            self.reflowAboutToStart.emit()
        # Keep the overlapping slots alive in a mixed reorder. Removing and
        # reinserting the whole interval would recycle even the surviving rows.
        start = delta.first
        shared = min(delta.removed, delta.inserted) if reflow or delta.removed == delta.inserted else 0
        boundary = start + shared
        if delta.removed > shared:
            stop = start + delta.removed
            self.beginRemoveRows(_ROOT, boundary, stop - 1)
            del self._keys[boundary:stop]
            self.endRemoveRows()
        self.tree, self.drag = tree, drag
        if shared:
            self._keys[start:boundary] = delta.keys[start:boundary]
        if delta.inserted > shared:
            stop = start + delta.inserted
            self.beginInsertRows(_ROOT, boundary, stop - 1)
            self._keys[boundary:boundary] = delta.keys[boundary:stop]
            self.endInsertRows()
        if shared:
            self._changed(start, shared)
        if delta.inserted or delta.removed:
            self._changed(start - 1)
        for rows in delta.refresh:
            self._changed(rows.start, len(rows))
        if reflow:
            self.reflowFinished.emit()

    def begin(self, key: str) -> int:
        drag = Drag(self.tree, key, self.snapshot())
        self.drag = drag
        if drag.origin:
            first = drag.origin.row
            # One slot per visible source row preserves variable heights and the scroll estimate.
            self._keys[first : drag.stop] = [_GAP] * drag.span
            self._changed(first, drag.span)
        return drag.span

    def cancel(self) -> None:
        drag = self.drag
        if not drag:
            return
        if drag.origin:
            self.place(drag.origin)
            start = drag.origin.row
            self.publish(self.tree, RowChange(drag.original, start, drag.span, drag.span))
        else:
            self.place(None)
            self.drag = None

    def place(self, target: Target | None) -> None:
        drag = self.drag
        if not drag:
            return
        drag.valid = target is not None
        if drag.target == target or (not target and drag.origin):
            return
        self.reflowAboutToStart.emit()
        self._relocate(drag, target)
        self.reflowFinished.emit()

    def _relocate(self, drag: Drag, target: Target | None) -> None:
        prev = drag.target
        span = drag.span
        if not prev:
            if target:
                self.beginInsertRows(_ROOT, target.row, target.row)
                drag.target = target
                self._keys.insert(target.row, _GAP)
                self.endInsertRows()
                self._changed(target.row - 1)
            return
        if not target:
            self.beginRemoveRows(_ROOT, prev.row, prev.row)
            self._keys.pop(prev.row)
            drag.target = None
            self.endRemoveRows()
            self._changed(prev.row - 1)
            return
        if prev.row != target.row:
            destination = target.row + (span if target.row > prev.row else 0)
            self.beginMoveRows(_ROOT, prev.row, prev.row + span - 1, _ROOT, destination)
            del self._keys[prev.row : prev.row + span]
            self._keys[target.row : target.row] = [_GAP] * span
            drag.target = target
            self.endMoveRows()
            self._changed(prev.row - 1 + (span if target.row < prev.row else 0))
        else:
            drag.target = target
        self._changed(target.row - 1)
        if prev.slot.parent != target.slot.parent:
            self._changed(target.row, span)
        else:
            self._changed(target.row + span - 1)
