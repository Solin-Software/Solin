"""Worker-side edits. Requests carry value snapshots only, never a Qt object."""

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from solin.core.media.deletion import DeletionReason, MediaDeletionError, reserve_deletions
from solin.core.media.framing import ImageTransform

from .domain import Node, Tree
from .projection import RowChange, visible
from .repository import TreeCommand, TreeResult


@dataclass(frozen=True, slots=True)
class Change:
    nodes: tuple[Node, ...]
    focus: str = ""
    report: tuple[int, int, int] | None = None
    removals: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class Request:
    profile: str
    context: str
    revision: int
    before: Tree
    displayed: tuple[str, ...]
    edit: Callable[[Tree], Change] | None = None
    restore: bool = False
    framing: dict[str, ImageTransform] = field(default_factory=dict)

    @property
    def writing(self) -> bool:
        return bool(self.edit or self.restore or self.framing)


@dataclass(frozen=True, slots=True)
class Receipt:
    request: Request
    revision: int = 0
    tree: Tree | None = None
    rows: RowChange | None = None
    focus: str = ""
    report: tuple[int, int, int] | None = None
    error: str = ""


def perform(request: Request, store: Callable[[TreeCommand], TreeResult]) -> Receipt:
    previous = request.before
    prepared = previous.with_framing(request.framing)
    change = request.edit(prepared) if request.edit else None
    if not change and request.framing:
        change = Change(prepared.nodes)
    if change and change.nodes == previous.nodes:
        tree, revision = previous, request.revision
    else:
        command = TreeCommand(
            request.profile,
            request.context,
            request.revision,
            change.nodes if change else None,
            restore=request.restore,
            removals=change.removals if change else frozenset(),
        )
        if change and change.removals:
            try:
                with reserve_deletions(map(Path, change.removals)):
                    result = store(command)
            except MediaDeletionError as exc:
                return Receipt(
                    request, error="folder_busy" if exc.reason == DeletionReason.BUSY else exc.reason.value
                )
        else:
            result = store(command)
        if result.error:
            return Receipt(request, error=result.error)
        tree = result.tree.with_policy(previous.policy)
        revision = result.revision
    keys = tuple(visible(tree))
    refresh: list[range] = []
    repaint_until = 0
    last_position = -1
    rearranged = False
    for row, key in enumerate(keys):
        if key not in previous.by_id:
            continue
        node, old = tree.by_id[key], previous.by_id[key]
        # Insertions and folds shift indexes but preserve the order of surviving
        # occurrences. A change of parent can leave even the flat index intact.
        position = previous.start[key]
        if position < last_position or node.parent != old.parent:
            rearranged = True
        last_position = position
        # Descendants paint the enclosing surfaces. Repaint the visible branch in one signal.
        if node.color != old.color or node.parent != old.parent:
            repaint_until = max(repaint_until, tree.end[key])
        if (
            tree.start[key] < repaint_until
            or node != old
            or tree.depth[key] != previous.depth[key]
            or tree.end[key] - tree.start[key] != previous.end[key] - previous.start[key]
        ):
            # The preceding row owns the closing edge at a depth boundary.
            start = row - 1 if row and tree.depth[key] != previous.depth[key] else row
            if refresh and refresh[-1].stop >= start:
                refresh[-1] = range(refresh[-1].start, row + 1)
            else:
                refresh.append(range(start, row + 1))
    rows = RowChange.between(request.displayed, keys, tuple(refresh), rearranged=rearranged)
    focus = change.focus if change else ""
    if change and not focus and len(change.nodes) > len(previous.nodes):
        focus = next(n.id for n in change.nodes if n.id not in previous.by_id)
    return Receipt(request, revision, tree, rows, focus, change.report if change else None)
