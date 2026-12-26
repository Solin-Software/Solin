"""Visible preorder and transient insertion slots for the Qt view."""

from bisect import bisect_left
from collections.abc import Mapping
from dataclasses import dataclass

from .domain import Slot, Tree


def visible(tree: Tree, collapsed: Mapping[str, bool] | None = None) -> list[str]:
    """Project the tree without visiting collapsed descendants. A view can override the saved state."""
    state = collapsed or {}
    keys = []
    i = 0
    while i < len(tree.nodes):
        item = tree.nodes[i]
        keys.append(item.id)
        i = tree.end[item.id] if state.get(item.id, item.collapsed) else i + 1
    return keys


@dataclass(frozen=True, slots=True)
class Target:
    slot: Slot
    depth: int
    row: int


@dataclass(frozen=True, slots=True)
class RowChange:
    keys: tuple[str, ...]
    first: int
    removed: int
    inserted: int
    refresh: tuple[range, ...] = ()
    rearranged: bool = False

    @classmethod
    def between(
        cls,
        old: tuple[str, ...],
        keys: tuple[str, ...],
        refresh: tuple[range, ...] = (),
        *,
        rearranged: bool = False,
    ):
        start = 0
        length = min(len(keys), len(old))
        while start < length and old[start] == keys[start]:
            start += 1
        tail = 0
        while tail < length - start and old[-1 - tail] == keys[-1 - tail]:
            tail += 1
        return cls(keys, start, len(old) - tail - start, len(keys) - tail - start, refresh, rearranged)


class Drag:
    """Resolve the hovered boundary and its ancestors, never all possible drops."""

    def __init__(self, tree: Tree, source: str, displayed: tuple[str, ...]):
        self.tree = tree
        self.source = source
        self.kind = tree.by_id[source].kind if source else "media"
        self.original = displayed
        self.keys = displayed
        self.origin = self._beside(source, False) if source else None
        self.target = self.origin
        self.valid = True
        self.stop = 0
        if self.origin:
            self.stop = self._row(tree.end[source])
            self.keys = displayed[: self.origin.row] + displayed[self.stop :]

    @property
    def span(self) -> int:
        return self.stop - self.origin.row if self.origin else 1

    def _row(self, offset: int) -> int:
        return bisect_left(self.keys, offset, key=self.tree.start.__getitem__)

    def _beside(self, key: str, after: bool) -> Target:
        tree = self.tree
        parent = tree.by_id[key].parent
        index = tree.ordinal[key] + int(after)
        if self.source and tree.by_id[self.source].parent == parent:
            index -= int(tree.ordinal[self.source] < index)
        offset = tree.end[key] if after else tree.start[key]
        return Target(Slot(parent, index), tree.depth[key], self._row(offset))

    def can_enter(self, key: str) -> bool:
        return (
            bool(key)
            and self.tree.accepts(self.kind, key, self.source)
            and not self.tree.by_id[key].collapsed
        )

    def _inside(self, key: str) -> Target:
        return Target(Slot(key, 0), self.tree.depth[key] + 1, self._row(self.tree.start[key]) + 1)

    def locate(self, key: str, fraction: float, depth: int) -> Target | None:
        tree = self.tree
        if not key:
            if tree.accepts(self.kind, "", self.source):
                return Target(Slot("", tree.count("", self.source)), 0, len(self.keys))
            return None
        if key == self.source or key not in tree.by_id:
            return None
        item = tree.by_id[key]
        if 0.24 <= fraction < 0.76 and self.can_enter(key):
            return self._inside(key)
        # Before a row, use the list under the pointer. The same flat index
        # may also be the end of the preceding branch, even several levels deep.
        if fraction < 0.5 and tree.accepts(self.kind, item.parent, self.source):
            return self._beside(key, False)
        # A boundary may belong to multiple levels, e.g. after the last child.
        row = self._row(tree.start[key]) + int(fraction >= 0.5)
        boundary = self.boundary(row, depth)
        if boundary:
            return boundary
        # Groups can move across expanded branches whose children are not valid siblings.
        while not tree.accepts(self.kind, item.parent, self.source):
            if not item.parent:
                return None
            item = tree.by_id[item.parent]
        return self._beside(item.id, fraction >= 0.5)

    def boundary(self, row: int, depth: int) -> Target | None:
        tree = self.tree
        choices: list[Target] = []
        if row < len(self.keys):
            following = self.keys[row]
            if tree.accepts(self.kind, tree.by_id[following].parent, self.source):
                choices.append(self._beside(following, False))
        if row:
            previous = self.keys[row - 1]
            if self.can_enter(previous):
                choices.append(self._inside(previous))
            while previous:
                parent = tree.by_id[previous].parent
                if tree.accepts(self.kind, parent, self.source):
                    target = self._beside(previous, True)
                    if target.row == row:
                        choices.append(target)
                previous = parent
        return min(choices, key=lambda t: abs(t.depth - depth), default=None)
