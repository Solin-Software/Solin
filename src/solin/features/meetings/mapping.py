"""Translate publication-shaped content to editable occurrences and back."""

from collections.abc import Iterator, Mapping
from colorsys import hls_to_rgb
from mimetypes import guess_file_type
from uuid import uuid4

from solin.core.media.framing import IDENTITY_IMAGE_TRANSFORM, ImageTransform

from ..media_tree.details import MediaDetails
from ..media_tree.domain import MEDIA_TYPES, Node
from .records import Source


def section_color(raw: dict) -> str:
    if "color" in raw:
        return raw["color"].lower()
    hue = int(raw.get("color_hue", 215) or 0)
    return "#" + "".join(f"{round(v * 255):02x}" for v in hls_to_rgb(hue % 360 / 360, 0.59, 0.65))


def _framing(record: object, previous: Node | None) -> ImageTransform:
    # A v1 record rounds coordinates. Keep the exact SQLite value when it survived the merge.
    if record is None:
        return IDENTITY_IMAGE_TRANSFORM
    if previous is not None and previous.framing.to_record() == record:
        return previous.framing
    return ImageTransform.from_record(record)


def _media_type(raw: dict, ref: dict) -> str:
    # A declared but unknown type may represent a command, even with a video-looking URL.
    declared = raw.get("media_type")
    mime = (ref.get("mime_type") or "").lower()
    path = ref.get("file_path") or ""
    if path.startswith("solin-part:") or mime == "application/x-solin-part":
        return ""
    if declared:
        return declared if declared in MEDIA_TYPES else ""
    if not mime:
        location = raw.get("resolved_url") or path
        mime = guess_file_type(location.partition("?")[0])[0] or ""
    family = mime.partition("/")[0]
    return family if family in MEDIA_TYPES else ""


def flatten(
    items: list[dict], parent: str = "", depth: int = 0, *, current: Mapping[str, Node] | None = None
) -> Iterator[tuple[Node, dict]]:
    if depth > 2 and items:
        raise ValueError("Invalid meeting hierarchy")
    for raw in items:
        kind = raw["type"]
        key = raw.get("id") or uuid4().hex
        ref = raw.get("media_ref") or {}
        media_type = _media_type(raw, ref) if kind == "media" else ""
        if kind == "media" and not media_type:
            # Keep the source-specific data out of playback, asset lookup and transfer indexes.
            title = raw.get("title") or ref.get("label") or "Media"
            origin = {k: v for k, v in raw.items() if k not in {"id", "type", "title", "children"}}
            yield Node(key, kind, title, parent), origin
            continue
        path = ""
        if kind == "media":
            resolved = raw.get("resolved_url") or ""
            path = resolved if resolved.startswith(("https://", "http://")) else ref.get("file_path") or ""
            if not path or (
                media_type != "image"
                and (ref.get("key_symbol") or ref.get("meps_doc_id"))
                and not raw.get("local_media")
                and not path.startswith(("http://", "https://"))
            ):
                path = f"pending:{key}"
        title = raw.get("text" if kind == "marker" else "title") or ref.get("label") or "Media"
        color = ""
        if kind == "section":
            color = section_color(raw)
        node = Node(
            key,
            kind,
            title,
            parent,
            color,
            bool(raw.get("collapsed")),
            path,
            media_type,
            max(0, int(raw.get("base_duration_ticks") or 0) // 10_000),
            raw.get("thumbnail_url") or "",
            _framing(raw.get("image_framing"), current.get(key) if current else None)
            if media_type == "image"
            else IDENTITY_IMAGE_TRANSFORM,
            MediaDetails.from_item({**ref, **raw}) if media_type in ("audio", "video") else MediaDetails(),
        )
        metadata = {
            k: raw[k]
            for k in (
                "meeting_source_key",
                "meeting_source_hash",
                "meeting_generated",
                "media_ref",
                "resolved_checksum",
                "preferred_height",
                "auto_title",
                "user_title_override",
                "color_hue",
                "start_trim_ticks",
                "end_trim_ticks",
            )
            if k in raw
        }
        if "image_framing" in ref:
            metadata["media_ref"] = {k: v for k, v in ref.items() if k != "image_framing"}
        yield node, metadata
        yield from flatten(raw.get("children") or [], key, depth + 1, current=current)


def nested(nodes: tuple[Node, ...], metadata: dict[str, dict]) -> list[dict]:
    children: dict[str, list[dict]] = {"": []}
    for node in nodes:
        item: dict = dict(metadata.get(node.id, {}), id=node.id, type=node.kind, children=[])
        if not node.unsupported:
            item.pop("image_framing", None)
        item["text" if node.kind == "marker" else "title"] = node.title
        if node.kind in ("section", "subsection"):
            item.update(collapsed=node.collapsed, color=node.color)
            children[node.id] = item["children"]
        if node.kind == "media" and not node.unsupported:
            if node.media_type == "image" and (record := node.framing.to_record()):
                item["image_framing"] = record
            if node.media_type in ("audio", "video"):
                item.pop("start_trim_ticks", None)
                item.pop("end_trim_ticks", None)
                ref = dict(item.get("media_ref") or {})
                if node.details.is_nwt:
                    ref.update(node.details.record())
                    ref.pop("base_duration_ticks", None)
                elif node.details.resolvable:
                    ref.update(
                        key_symbol=node.details.key_symbol,
                        track=node.details.track,
                        meps_doc_id=node.details.doc_id,
                        issue_tag=node.details.issue_tag,
                        meps_language=node.details.meps_language,
                    )
                    if node.details.language:
                        ref["language"] = node.details.language
                ref.pop("start_trim_ticks", None)
                ref.pop("end_trim_ticks", None)
                if ref:
                    item["media_ref"] = ref
                if node.details.trimmed:
                    item.update(
                        start_trim_ticks=node.details.start_trim_ticks,
                        end_trim_ticks=node.details.end_trim_ticks,
                    )
            item.update(
                media_type=node.media_type,
                thumbnail_url=node.artwork,
                base_duration_ticks=node.details.base_duration_ticks or node.duration * 10_000,
            )
            if node.remote:
                item["resolved_url"] = node.path
            elif not node.pending:
                item["local_media"] = True
                item["media_ref"] = dict(item.get("media_ref") or {}, file_path=node.path)
        children[node.parent].append(item)
    return children[""]


def additional_media(nodes: tuple[Node, ...], metadata: dict[str, dict]) -> dict[str, frozenset[str]]:
    """Index manual occurrences by enclosing group and root, including folded descendants."""
    parents: dict[str, str] = {}
    scopes: dict[str, set[str]] = {}
    for node in nodes:
        if node.kind in ("section", "subsection"):
            parents[node.id] = node.parent
        elif (
            node.kind == "media"
            and not node.unsupported
            and not metadata.get(node.id, {}).get("meeting_generated")
        ):
            scope = node.parent
            while scope:
                scopes.setdefault(scope, set()).add(node.id)
                scope = parents[scope]
            scopes.setdefault("", set()).add(node.id)
    return {scope: frozenset(ids) for scope, ids in scopes.items()}


def section_codes(metadata: dict[str, dict], *, include_renamed: bool = False) -> dict[str, str]:
    """Resolve official sections by identity. Omit renamed titles for translation."""
    result = {}
    for key, origin in metadata.items():
        if not origin.get("meeting_generated") or (not include_renamed and origin.get("user_title_override")):
            continue
        source = origin.get("meeting_source_key") or ""
        if source.startswith("section:"):
            result[key] = source.rsplit(":", 1)[-1]
    return result


def source_reference(node: Node, origin: dict) -> dict:
    # Manually inserted chapters have no publication origin, including before the first refresh.
    if node.details.is_nwt:
        return node.details.record()
    return origin.get("media_ref") or {}


def sources(nodes: tuple[Node, ...], metadata: dict[str, dict]) -> Iterator[Source]:
    subsections = {n.id for n in nodes if n.kind == "subsection"}
    for node in nodes:
        if node.kind != "media" or node.unsupported:
            continue
        meta = metadata.get(node.id, {})
        ref = source_reference(node, meta)
        eligible = not (meta.get("meeting_generated") and node.parent in subsections)
        resolvable = bool(ref.get("key_symbol") or ref.get("meps_doc_id")) and node.media_type != "image"
        needs_resolution = resolvable and (node.pending or not node.duration or not node.artwork)
        if node.details.is_nwt:
            needs_resolution = node.bible_audio and node.pending
        yield Source(
            node.id,
            node.media_type,
            ref,
            node.path,
            eligible,
            needs_resolution,
            node.title,
            node.details.checksum or meta.get("resolved_checksum", ""),
            meta.get("preferred_height", 0),
        )
