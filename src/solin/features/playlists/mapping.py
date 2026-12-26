"""Boundary between flat interchange records and the editable preorder model."""

from collections import defaultdict
from colorsys import rgb_to_hls
from mimetypes import guess_file_type
from pathlib import Path
from uuid import uuid4

from solin.core.media.framing import IDENTITY_IMAGE_TRANSFORM, ImageTransform

from ..media_tree.details import MediaDetails
from ..media_tree.domain import MEDIA_TYPES, Node, Tree
from ..meetings.mapping import section_color


def media(item: dict, parent: str = "") -> Node:
    key = str(item.get("id") or uuid4())
    path = str(item.get("url") or item.get("jworg_url") or "")
    title = str(item.get("title") or Path(path).stem or "Media").strip() or "Media"
    kind = item.get("type") or (guess_file_type(path.partition("?")[0])[0] or "").partition("/")[0]
    details = MediaDetails.from_item(item)
    if kind not in MEDIA_TYPES or path.startswith("solin-part:") or not (path or details.resolvable):
        return Node(key, "media", title, parent)
    duration = details.base_duration_ticks // 10000 or int(float(item.get("duration_seconds") or 0) * 1000)
    return Node(
        key,
        "media",
        title,
        parent,
        path=path or "pending:" + key,
        media_type=kind,
        duration=duration,
        artwork=item.get("_thumbnail_path") or item.get("thumbnail_url") or "",
        framing=ImageTransform.from_record(item["image_framing"])
        if kind == "image" and item.get("image_framing")
        else IDENTITY_IMAGE_TRANSFORM,
        details=details,
    )


def decode(document: dict) -> tuple[Node, ...]:
    entries: dict[str, list[tuple[int, int, int, Node]]] = defaultdict(list)
    first: dict[str, int] = {}
    for index, item in enumerate(document.get("items", [])):
        parent = item.get("section_id") or ""
        first.setdefault(parent, index)
        entries[parent].append((index, 1, 0, media(item, parent)))
    for index, section in enumerate(document.get("sections", [])):
        key = section["id"]
        parent = section.get("parent_id") or ""
        node = Node(
            key,
            "subsection" if parent else "section",
            section["name"],
            parent,
            "" if parent else section_color(section),
            bool(section.get("collapsed")),
        )
        position = section.get("position")
        entries[parent].append(
            (
                position if type(position) is int else first.get(key, 10**9 + index),
                0,
                section.get("slot_order", index),
                node,
            )
        )
    for index, marker in enumerate(document.get("markers", [])):
        parent = marker["subsection_id"]
        entries[parent].append(
            (
                marker.get("position", 10**9),
                0,
                marker.get("slot_order", index),
                Node(marker["id"], "marker", marker["text"], parent),
            )
        )
    result: list[Node] = []

    def visit(key: str, depth: int) -> None:
        if depth > 3:
            raise ValueError("Invalid playlist structure")
        for *_, node in sorted(entries.pop(key, []), key=lambda e: e[:3]):
            result.append(node)
            visit(node.id, depth + 1)

    visit("", 0)
    if entries:
        raise ValueError("Missing playlist parent")
    return Tree(tuple(result)).nodes


def encode(name: str, nodes: tuple[Node, ...]) -> dict:
    items: list[dict] = []
    sections: list[dict] = []
    markers: list[dict] = []
    slots: dict[tuple[str, int], int] = defaultdict(int)
    for node in nodes:
        if node.kind == "media":
            if node.unsupported:
                raise ValueError("Unsupported media in playlist")
            item: dict = dict(
                node.details.record(),
                id=node.id,
                title=node.title,
                type=node.media_type,
                url="" if node.pending else node.path,
                section_id=node.parent or None,
            )
            if node.duration:
                item.setdefault("base_duration_ticks", node.duration * 10000)
            if node.artwork:
                item[
                    "thumbnail_url" if node.artwork.startswith(("https://", "http://")) else "_thumbnail_path"
                ] = node.artwork
            if framing := node.framing.to_record():
                item["image_framing"] = framing
            items.append(item)
            continue
        key = (node.parent, len(items))
        entry = dict(id=node.id, position=len(items), slot_order=slots[key])
        slots[key] += 1
        if node.kind == "marker":
            markers.append(dict(entry, subsection_id=node.parent, text=node.title))
        else:
            color = node.color or "#4586ce"
            hue = round(rgb_to_hls(*(int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)))[0] * 360) % 360
            sections.append(
                dict(
                    entry,
                    name=node.title,
                    parent_id=node.parent or None,
                    collapsed=node.collapsed,
                    color_hue=hue,
                    color=color,
                )
            )
    return dict(name=name, id=str(uuid4()), items=items, sections=sections, markers=markers)
