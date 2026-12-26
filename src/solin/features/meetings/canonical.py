"""Compare and restore the official part of a saved meeting tree."""

from collections.abc import Iterator
from copy import deepcopy
from itertools import zip_longest

from ..media_tree.domain import ALLOWED
from .mapping import section_color
from .tree_merger import overlay_durable_media_state
from .tree_types import Node, iter_nodes, official_key, stable_node_id


def _official(nodes: list[Node], parent: str | None = "") -> Iterator[tuple[str | None, str, Node]]:
    # Preorder plus the immediate parent captures sibling order and moves, including
    # moves into a manual group (None), without counting manual siblings.
    for node in nodes:
        key = official_key(node)
        if key:
            yield parent, key, node
        if children := node.get("children"):
            yield from _official(children, key or None)


def changed(canonical: list[Node], current: list[Node], excluded: set[str]) -> bool:
    """Whether restoring the saved publication would undo any official edits."""
    if not canonical:
        return False
    for expected, actual in zip_longest(_official(canonical), _official(current)):
        if expected is None or actual is None or expected[:2] != actual[:2]:
            return True
        _, key, original = expected
        node = actual[2]
        kind = original["type"]
        if key in excluded or node["type"] != kind or node.get("user_title_override"):
            return True
        if kind == "media":
            continue
        field = "text" if kind == "marker" else "title"
        if node.get(field) != original.get(field):
            return True
        if kind == "section" and section_color(node) != section_color(original):
            return True
    return False


def restore(canonical: list[Node], current: list[Node]) -> list[Node]:
    """Rebuild official positions from the baseline, keeping operator additions and state."""
    if not canonical:
        return deepcopy(current)
    restored = deepcopy(canonical)
    targets = {official_key(node): node for node in iter_nodes(restored)}
    # A relink detaches the source but leaves the occurrence ID with the operator.
    owners = {
        node["id"]: key for node in iter_nodes(current) if not (key := official_key(node)) or key in targets
    }
    reserved = owners.keys() | {node["id"] for node in targets.values()}
    for key, target in targets.items():
        if owners.get(target["id"], key) != key:
            index = 1
            while (replacement := stable_node_id(f"restore:{key}:{index}")) in reserved:
                index += 1
            target["id"] = replacement
            reserved.add(replacement)
    return _interleave(restored, _layout(current, targets))


def _layout(nodes: list[Node], targets: dict[str, Node]) -> list[Node]:
    """Return manual siblings and their anchors, restoring moved officials at their source."""
    layout = []
    for node in nodes:
        key = official_key(node)
        children = _layout(node["children"], targets) if node.get("children") else []
        if key in targets:
            target = targets[key]
            target["id"] = node["id"]
            if target["type"] in ALLOWED:
                if "collapsed" in node:
                    target["collapsed"] = node["collapsed"]
                target["children"] = _interleave(target["children"], children)
            overlay_durable_media_state(node, target, prefer_saved=True)
            layout.append(target)
            continue

        # Officials in a manual or obsolete group have already returned to their
        # canonical parents. Retain an obsolete wrapper only for hierarchy constraints.
        manual = [child for child in children if not official_key(child)]
        if key and all(child["type"] == "media" for child in manual):
            layout.extend(manual)
            continue
        fields = {k: v for k, v in node.items() if k != "children" and not (key and k.startswith("meeting_"))}
        layout.append(dict(deepcopy(fields), children=manual))
    return layout


def _interleave(official: list[Node], layout: list[Node]) -> list[Node]:
    """Anchor each manual run before the next retained sibling, or after the last one."""
    positions = {official_key(node): i for i, node in enumerate(official)}
    manual: list[Node] = []
    preferred: list[int] = []
    tail = len(official)
    for node in layout:
        key = official_key(node)
        if not key:
            manual.append(node)
        elif key in positions:
            preferred.extend([positions[key]] * (len(manual) - len(preferred)))
            tail = positions[key] + 1
    if not manual:
        return official
    preferred.extend([tail] * (len(manual) - len(preferred)))

    result = []
    start = 0
    for slot, node in zip(_stable_slots(preferred), manual, strict=True):
        result.extend(official[start:slot])
        result.append(node)
        start = slot
    result.extend(official[start:])
    return result


def _stable_slots(preferred: list[int]) -> Iterator[int]:
    """Pool adjacent crossed anchors at their mean to preserve manual sibling order."""
    blocks: list[tuple[int, int]] = []
    for slot in preferred:
        total, count = slot, 1
        while blocks and blocks[-1][0] * count > total * blocks[-1][1]:
            previous, size = blocks.pop()
            total += previous
            count += size
        blocks.append((total, count))
    for total, count in blocks:
        yield from [(total + count // 2) // count] * count
