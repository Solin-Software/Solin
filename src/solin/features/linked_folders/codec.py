# pyright: strict
"""Convert a v1 journal view to an editable preorder tree and back without filesystem I/O."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from solin.core.linked_sync.discovery import (
    AUXILIARY,
    reconcile_discoveries,
    record_discovery_edits,
)
from solin.core.linked_sync.tree import ANCESTORS, PARENT, POSITION, flatten_nodes, rebuild_nodes
from solin.core.linked_sync.wire import Record, is_record

from ..media_tree.domain import Node, Tree
from ._occurrences import decode_occurrence, encode_occurrence, meeting_paths

_MEETING = "$meeting"
_CANONICAL = "$canonical:"
_GENERATION = "__sync_canonical_generation"
_RESET = "canonical_reset_generation"
_HIDDEN = "hidden_canonical_media:"
_DELETED = "deleted:"


@dataclass(frozen=True, slots=True)
class LinkedTree:
    """Meeting origins and hidden rows use runtime paths. Document metadata stays portable."""

    nodes: tuple[Node, ...]
    origins: dict[str, Record] = field(default_factory=dict[str, Record])
    deleted_source_keys: set[str] = field(default_factory=set[str])
    hidden_canonical_media: dict[str, Record] = field(default_factory=dict[str, Record])
    canonical_reset_generation: int = 0
    metadata: Record = field(default_factory=lambda: {})


@dataclass(frozen=True, slots=True)
class LinkedEdit:
    entities: dict[str, Record]
    restore_ids: set[str]


def _canonical(entities: Mapping[str, Record]) -> Record:
    empty: Record = {}
    return max(
        (record for key, record in entities.items() if key.startswith(_CANONICAL)),
        key=lambda record: int(record.get("generation") or 0),
        default=empty,
    )


def _obsolete(record: Record, generation: int) -> bool:
    return bool(record.get("meeting_generated")) and int(record.get(_GENERATION) or 0) < generation


def decode_tree(
    namespace: str,
    folder: Path,
    entities: Mapping[str, Record],
    *,
    current: tuple[Node, ...] = (),
    local_collapse: bool = True,
) -> LinkedTree:
    """Project a raw snapshot. Matching local rows own folding and unrounded image coordinates."""
    if namespace not in ("meeting", "playlist"):
        raise ValueError("Unknown linked document namespace")
    visible = reconcile_discoveries(entities)
    canonical = _canonical(visible) if namespace == "meeting" else {}
    generation = int(canonical.get("generation") or 0)
    deleted = {k.removeprefix(_DELETED) for k, v in canonical.items() if k.startswith(_DELETED) and v}
    hidden = {
        k.removeprefix(_HIDDEN): meeting_paths(v, folder, portable=False)
        for k, v in canonical.items()
        if k.startswith(_HIDDEN) and is_record(v)
    }
    roots = rebuild_nodes(
        {k: v for k, v in visible.items() if not v.get(AUXILIARY) and not _obsolete(v, generation)}
    )
    previous = {node.id: node for node in current}
    nodes: list[Node] = []
    origins: dict[str, Record] = {}

    def visit(items: list[Record], parent: str, depth: int) -> None:
        if depth > 2 and items:
            raise ValueError("Invalid linked tree depth")
        for item in items:
            children = item.pop("children")
            node, origin = decode_occurrence(
                namespace, folder, item, parent, previous.get(item["id"]), local_collapse
            )
            nodes.append(node)
            if origin:
                origins[node.id] = origin
            visit(children, node.id, depth + 1)

    visit(roots, "", 0)
    metadata = visible.get(_MEETING, {}) if namespace == "meeting" else {}
    return LinkedTree(Tree(tuple(nodes)).nodes, origins, deleted, hidden, generation, metadata)


def _meeting_state(
    folder: Path,
    tree: LinkedTree,
    visible: dict[str, Record],
    desired: dict[str, Record],
    restore: bool,
) -> set[str]:
    previous = _canonical(visible)
    old = int(previous.get("generation") or 0)
    generation = max(old + int(restore), tree.canonical_reset_generation)
    resetting = generation > old
    metadata = {**visible.get(_MEETING, {}), **tree.metadata, AUXILIARY: True}
    if resetting or _RESET not in metadata or int(metadata[_RESET] or 0) != generation:
        metadata[_RESET] = generation
    desired[_MEETING] = metadata
    key = f"{_CANONICAL}{generation}"
    canonical = {k: v for k, v in visible.get(key, {}).items() if not k.startswith((_DELETED, _HIDDEN))}
    canonical.update({AUXILIARY: True, "generation": generation})
    desired[key] = canonical
    for source in sorted(tree.deleted_source_keys):
        canonical[_DELETED + source] = True
        if not resetting and _HIDDEN + source in previous:
            canonical[_HIDDEN + source] = previous[_HIDDEN + source]
    for source, hidden in tree.hidden_canonical_media.items():
        if not resetting or source in tree.deleted_source_keys:
            canonical[_HIDDEN + source] = meeting_paths(hidden, folder, portable=True)

    restores: set[str] = set()
    for node in tree.nodes:
        item = desired[node.id]
        if item.get("meeting_generated"):
            item[_GENERATION] = generation
            if resetting:
                item.pop("user_title_override", None)
                restores.add(node.id)
    for node_id, item in visible.items():
        if not item.get("meeting_generated"):
            continue
        if _obsolete(item, old):
            # A later generation hides these occurrences. Never synthesize resource deletions.
            desired.setdefault(node_id, item)
            continue
        source = item.get("meeting_source_key")
        if item.get("type") == "media" and source in tree.deleted_source_keys:
            hidden = {k: v for k, v in item.items() if k not in (PARENT, POSITION, ANCESTORS)}
            canonical.setdefault(_HIDDEN + source, hidden)
    return restores


def encode_tree(
    namespace: str,
    folder: Path,
    tree: LinkedTree,
    *,
    base: Mapping[str, Record] | None = None,
    local_collapse: bool = True,
    restore: bool = False,
) -> LinkedEdit:
    """Stage against the raw causal view, never against a newer replica or a projected snapshot."""
    if namespace not in ("meeting", "playlist"):
        raise ValueError("Unknown linked document namespace")
    base = base or {}
    visible = reconcile_discoveries(base)
    canonical = _canonical(visible) if namespace == "meeting" else {}
    levels: dict[str, list[Record]] = {"": []}
    for node in Tree(tree.nodes).nodes:
        previous = visible.get(node.id, {})
        if previous.get(AUXILIARY) or node.id.startswith("$"):
            raise ValueError("Reserved linked occurrence ID")
        origin = tree.origins.get(node.id, {})
        if namespace == "meeting":
            source = previous.get("meeting_source_key")
            if source in tree.deleted_source_keys and not origin.get("meeting_generated"):
                # Relinking retains the occurrence ID but detaches the original publication.
                previous = {}
            elif not previous and origin.get("meeting_generated"):
                hidden = canonical.get(_HIDDEN + str(origin.get("meeting_source_key")))
                if is_record(hidden) and hidden.get("id") == node.id:
                    previous = hidden
        item = encode_occurrence(namespace, folder, node, origin, previous, local_collapse)
        levels[node.parent].append(item)
        if node.kind in ("section", "subsection"):
            levels[node.id] = item["children"] = []
    desired = flatten_nodes(levels[""], visible)
    restores = (
        _meeting_state(folder, tree, visible, desired, restore) if namespace == "meeting" else set[str]()
    )
    return LinkedEdit(record_discovery_edits(base, desired), restores)
