"""Versioned media trees on the storage worker's SQLite connection."""

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import pairwise

from solin.core.media.framing import IDENTITY_IMAGE_TRANSFORM, ImageTransform

from .details import MediaDetails
from .domain import Node, Tree


@dataclass(frozen=True, slots=True)
class TreeCommand:
    profile_id: str
    context: str
    revision: int = 0
    nodes: tuple[Node, ...] | None = None
    restore: bool = False
    removals: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class TreeResult:
    command: TreeCommand
    revision: int = 0
    nodes: tuple[Node, ...] = ()
    error: str = ""
    tree: Tree = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        # Build and validate indexes once on the storage thread.
        object.__setattr__(self, "tree", Tree(self.nodes))


type _Key = tuple[str, str]
type EditHook = Callable[[sqlite3.Connection, str, str, tuple[Node, ...], tuple[Node, ...]], None]


def execute(db: sqlite3.Connection, command: TreeCommand, *, on_edit: EditHook | None = None) -> TreeResult:
    """Read a consistent snapshot or atomically advance the expected revision."""
    with db:
        db.execute("BEGIN" if command.nodes is None else "BEGIN IMMEDIATE")
        return in_transaction(db, command, on_edit=on_edit)


def in_transaction(
    db: sqlite3.Connection, command: TreeCommand, *, on_edit: EditHook | None = None
) -> TreeResult:
    """Allow a destination owner to commit its metadata alongside the tree."""
    if command.restore:
        raise ValueError("Restoration requires a destination owner")
    if not db.in_transaction:
        raise RuntimeError("Expected an active tree transaction")
    key = command.profile_id, command.context
    if not command.context.strip():
        raise ValueError("Empty tree context")
    row = db.execute(
        "SELECT t.revision FROM profiles p "
        "LEFT JOIN media_trees t ON t.profile_id = p.id AND t.context = ? WHERE p.id = ?",
        (command.context, command.profile_id),
    ).fetchone()
    if row is None:
        raise KeyError(command.profile_id)
    revision = 0 if row[0] is None else row[0]
    if row[0] is not None and revision <= 0:
        raise ValueError("Invalid stored tree revision")
    if command.nodes is not None and revision != command.revision:
        return TreeResult(command, revision, error="conflict")
    old = _load(db, key)
    if not revision and old:
        raise ValueError("Missing tree revision")
    if command.nodes is None:
        return TreeResult(command, revision, old)

    result = TreeResult(command, revision + 1, command.nodes)
    db.execute(
        "INSERT INTO media_trees (profile_id, context, revision) VALUES (?, ?, ?) "
        "ON CONFLICT(profile_id, context) DO UPDATE SET revision = excluded.revision",
        (*key, revision + 1),
    )
    _save(db, key, old, result.tree)
    if on_edit is not None:
        on_edit(db, *key, old, result.nodes)
    return result


def _load(db: sqlite3.Connection, key: _Key) -> tuple[Node, ...]:
    rows = db.execute(
        "SELECT previous_id, id, kind, title, parent_id, color, collapsed, path, media_type, duration, artwork, "
        "framing_zoom, framing_x, framing_y, media_details "
        "FROM media_nodes WHERE profile_id = ? AND context = ?",
        key,
    )
    following: dict[str | None, Node] = {}
    for (
        previous,
        identity,
        kind,
        title,
        parent,
        color,
        collapsed,
        path,
        media_type,
        duration,
        artwork,
        zoom,
        x,
        y,
        details,
    ) in rows:
        if previous in following or collapsed not in (0, 1) or duration < 0:
            raise ValueError("Invalid stored media node")
        framing = IDENTITY_IMAGE_TRANSFORM if zoom == 1 and x == y == 0 else ImageTransform(zoom, x, y)
        following[previous] = Node(
            identity,
            kind,
            title,
            parent or "",
            color,
            bool(collapsed),
            path,
            media_type,
            duration,
            artwork,
            framing,
            MediaDetails.from_item(json.loads(details)),
        )
    nodes: list[Node] = []
    previous = None
    while node := following.pop(previous, None):
        nodes.append(node)
        previous = node.id
    if following:
        raise ValueError("Disconnected media tree order")
    return tuple(nodes)


def _save(db: sqlite3.Connection, key: _Key, old: tuple[Node, ...], tree: Tree) -> None:
    # A predecessor in the full preorder keeps inserts and subtree moves local.
    # Only links whose successor changes need releasing before a swap.
    following: dict[str | None, Node] = {left.id: right for left, right in pairwise(old)}
    if old:
        following[None] = old[0]
    release: list[str] = []
    changed: list[tuple[str | None, Node]] = []
    previous = None
    for node in tree.nodes:
        successor = following.get(previous)
        if successor != node:
            changed.append((previous, node))
        if previous is not None and successor is not None and successor.id != node.id:
            release.append(successor.id)
        previous = node.id
    db.executemany(
        "UPDATE media_nodes SET previous_id = NULL WHERE profile_id = ? AND context = ? AND id = ?",
        ((*key, identity) for identity in release),
    )
    # Parents and predecessors exist before their dependents. Reparent survivors
    # before deleting old groups so cascading deletes cannot remove them.
    db.executemany(
        """
        INSERT INTO media_nodes (profile_id, context, previous_id, id, kind, title, parent_id,
                                 color, collapsed, path, media_type, duration, artwork,
                                 framing_zoom, framing_x, framing_y, media_details)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(profile_id, context, id) DO UPDATE SET
            previous_id = excluded.previous_id, kind = excluded.kind, title = excluded.title,
            parent_id = excluded.parent_id, color = excluded.color, collapsed = excluded.collapsed,
            path = excluded.path, media_type = excluded.media_type, duration = excluded.duration,
            artwork = excluded.artwork, framing_zoom = excluded.framing_zoom,
            framing_x = excluded.framing_x, framing_y = excluded.framing_y, media_details = excluded.media_details
        """,
        (
            (
                *key,
                prev,
                n.id,
                n.kind,
                n.title,
                n.parent or None,
                n.color,
                n.collapsed,
                n.path,
                n.media_type,
                n.duration,
                n.artwork,
                n.framing.zoom,
                n.framing.norm_x,
                n.framing.norm_y,
                json.dumps(n.details.record(), ensure_ascii=False) if n.details != MediaDetails() else "{}",
            )
            for prev, n in changed
        ),
    )
    db.executemany(
        "DELETE FROM media_nodes WHERE profile_id = ? AND context = ? AND id = ?",
        ((*key, n.id) for n in reversed(old) if n.id not in tree.by_id),
    )
