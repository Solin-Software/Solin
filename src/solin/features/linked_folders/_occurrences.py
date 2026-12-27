# pyright: strict
"""Translate individual meeting and playlist fields, retaining v1 extension data."""

import ntpath
from collections.abc import Iterator
from colorsys import rgb_to_hls
from dataclasses import replace
from pathlib import Path
from typing import Protocol

from solin.core.linked_sync.binary_files import is_watched_folder_staging_path
from solin.core.linked_sync.discovery import CONTENT, REPEATABLE, RESOURCE
from solin.core.linked_sync.resources import NON_FILE_URL_PREFIXES, resource_identity_key
from solin.core.linked_sync.wire import Record, is_record
from solin.core.media.remote import is_remote

from ..media_tree.details import MediaDetails
from ..media_tree.domain import Node
from ..meetings import mapping as meetings
from ..playlists import mapping as playlists


# The tree mappers accept unparameterized dictionaries. Narrow their JSON boundary here.
class _Meetings(Protocol):
    def flatten(self, items: list[Record], parent: str, /) -> Iterator[tuple[Node, Record]]: ...
    def section_color(self, raw: Record, /) -> str: ...


class _Playlists(Protocol):
    def media(self, item: Record, parent: str, /) -> Node: ...


class _Details(Protocol):
    def record(self) -> Record: ...


def _details_record(value: _Details) -> Record:
    return value.record()


_meetings: _Meetings = meetings
_playlists: _Playlists = playlists


def _path(value: object, folder: Path, *, portable: bool) -> str:
    """Lexical conversion only. The resource worker checks links and filesystem collisions."""
    if not isinstance(value, str):
        raise ValueError("Invalid linked media path")
    if not value or value.lower().startswith(NON_FILE_URL_PREFIXES):
        return value
    value = value.replace("\\", "/")
    if portable and Path(value).is_absolute():
        value = Path(value).relative_to(folder).as_posix()
    parts = value.split("/")
    if any(
        not part
        or part in (".", "..")
        or ":" in part
        or ntpath.isreserved(part)
        or part.casefold() == ".solin_sync"
        or part.partition(".")[0].casefold() == "clock$"
        or is_watched_folder_staging_path(part)
        for part in parts
    ):
        raise ValueError("Invalid linked media path")
    return value if portable else str(folder.joinpath(*parts))


def meeting_paths(item: Record, folder: Path, *, portable: bool) -> Record:
    result = item.copy()
    result.pop("linked_folder_source", None)
    ref = item.get("media_ref")
    if ref is not None and not is_record(ref):
        raise ValueError("Invalid linked media reference")
    if ref and ref.get("file_path"):
        result["media_ref"] = dict(ref, file_path=_path(ref["file_path"], folder, portable=portable))
    for field in ("resolved_url", "thumbnail_local_path", "thumbnail_url"):
        if value := item.get(field):
            result[field] = _path(value, folder, portable=portable)
    return result


def decode_occurrence(
    namespace: str,
    folder: Path,
    item: Record,
    parent: str,
    current: Node | None,
    local_collapse: bool,
) -> tuple[Node, Record]:
    kind = item["type"]
    key = item["id"]
    origin: Record = {}
    if namespace == "meeting":
        raw = meeting_paths(item, folder, portable=False)
        if kind == "media":
            ref: Record = raw.get("media_ref") or {}
            path = raw.get("resolved_url") or item.get(RESOURCE)
            if path and not ref.get("file_path") and not is_remote(path):
                raw["media_ref"] = dict(
                    ref,
                    file_path=path if raw.get("resolved_url") else _path(path, folder, portable=False),
                )
            if ref.get("file_path") or (path and not is_remote(path)):
                raw["local_media"] = True
            if raw.get("thumbnail_local_path"):
                raw["thumbnail_url"] = raw["thumbnail_local_path"]
        node, origin = next(_meetings.flatten([raw], parent))
        if node.media_type in ("video", "audio") and node.details.base_duration_ticks and not node.duration:
            node = replace(node, duration=node.details.base_duration_ticks // 10000)
    elif kind == "media":
        path = item.get("url") or item.get("jworg_url") or item.get(RESOURCE) or ""
        raw = dict(item, type=item.get("media_type"), url=_path(path, folder, portable=False))
        for field in ("_thumbnail_path", "thumbnail_url"):
            if item.get(field):
                raw[field] = _path(item[field], folder, portable=False)
        node = _playlists.media(raw, parent)
    elif kind == "marker":
        node = Node(key, kind, item["text"], parent)
    else:
        node = Node(
            key,
            kind,
            item.get("name") or item.get("title") or "Media",
            parent,
            _meetings.section_color(item) if kind == "section" else "",
            bool(item.get("collapsed")),
        )
    if local_collapse and kind in ("section", "subsection"):
        node = replace(node, collapsed=current.collapsed if current else False)
    if current and node.media_type == "image" and current.framing.to_record() == item.get("image_framing"):
        node = replace(node, framing=current.framing)
    return node, origin


def _details(item: Record, node: Node, previous: Node | None, meeting: bool) -> None:
    old = previous.details if previous else MediaDetails()
    if previous and node.details == old and node.duration == previous.duration:
        return
    ref: Record = dict(item.get("media_ref") or {})
    values: Record = _details_record(node.details)
    prior: Record = _details_record(old)
    if node.duration and not node.details.base_duration_ticks:
        values["base_duration_ticks"] = node.duration * 10000
    if previous and previous.duration and not old.base_duration_ticks:
        prior["base_duration_ticks"] = previous.duration * 10000
    for key in values.keys() | prior.keys():
        if values.get(key) == prior.get(key):
            continue
        if meeting and key not in ("start_trim_ticks", "end_trim_ticks", "base_duration_ticks"):
            target, field = ref, "meps_doc_id" if key == "doc_id" else key
        else:
            target, field = item, key
            ref.pop(key, None)
        if key in values:
            target[field] = values[key]
        else:
            target.pop(field, None)
    if ref:
        item["media_ref"] = ref


def _location(item: Record, node: Node, folder: Path, meeting: bool) -> None:
    path = "" if node.pending else _path(node.path, folder, portable=True)
    resource = path
    if meeting:
        ref: Record = dict(item.get("media_ref") or {})
        if node.remote:
            item["resolved_url"] = path
            resource = ""
        else:
            item.pop("resolved_url", None)
        if node.remote or node.pending:
            ref.pop("file_path", None)
            item.pop("local_media", None)
        else:
            ref["file_path"] = path
            item["local_media"] = True
        if ref or "media_ref" in item:
            item["media_ref"] = ref
    else:
        item["url"] = path
        item.pop("jworg_url", None)
    if node.bible_audio or not meeting:
        item[REPEATABLE] = node.bible_audio or node.media_type == "video"
    else:
        item.pop(REPEATABLE, None)
    if resource_identity_key(item.get(RESOURCE) or "") != resource_identity_key(resource):
        item.pop(CONTENT, None)
    if resource:
        item[RESOURCE] = resource
    else:
        item.pop(RESOURCE, None)


def encode_occurrence(
    namespace: str, folder: Path, node: Node, origin: Record, base: Record, local_collapse: bool
) -> Record:
    """Apply only changed domain fields. Sparse wire defaults must never become remote edits."""
    meeting = namespace == "meeting"
    previous = decode_occurrence(namespace, folder, base, node.parent, None, False)[0] if base else None
    item = dict(base, id=node.id, type=node.kind)
    if meeting and origin:
        # Materialization replaces the editable path before its publication origin changes.
        data = origin.copy()
        if reference := data.get("media_ref"):
            ref: Record = dict(reference)
            if node.path:
                ref.pop("file_path", None)
            if not ref and "media_ref" not in base:
                data.pop("media_ref")
            else:
                data["media_ref"] = {**(base.get("media_ref") or {}), **ref}
        data = meeting_paths(data, folder, portable=True)
        for field, value in data.items():
            if field not in ("start_trim_ticks", "end_trim_ticks", "image_framing", "children"):
                item[field] = value
    if not previous or node.title != previous.title:
        if node.kind == "marker":
            item["text"] = node.title
        elif not meeting and node.kind != "media":
            item["name"] = node.title
        else:
            item["title"] = node.title
            if previous and item.get("auto_title"):
                item["auto_title"] = False
    if node.kind in ("section", "subsection"):
        if not local_collapse and (not previous or node.collapsed != previous.collapsed):
            item["collapsed"] = node.collapsed
        if node.color and (not previous or node.color != previous.color):
            item["color"] = node.color
            item["color_hue"] = (
                round(rgb_to_hls(*(int(node.color[i : i + 2], 16) / 255 for i in (1, 3, 5)))[0] * 360) % 360
            )
    if node.kind != "media" or node.unsupported:
        return item
    if not previous or node.media_type != previous.media_type:
        item["media_type"] = node.media_type
    if (
        not previous
        or node.path != previous.path
        or node.media_type != previous.media_type
        or node.bible_audio != previous.bible_audio
    ):
        _location(item, node, folder, meeting)
    if not previous or node.artwork != previous.artwork:
        for key in ("thumbnail_url", "thumbnail_local_path", "_thumbnail_path", "thumbnail_cache_key"):
            item.pop(key, None)
        if node.artwork and (
            is_remote(node.artwork)
            or not Path(node.artwork).is_absolute()
            or Path(node.artwork).is_relative_to(folder)
        ):
            field = (
                "thumbnail_url"
                if is_remote(node.artwork)
                else ("thumbnail_local_path" if meeting else "_thumbnail_path")
            )
            item[field] = _path(node.artwork, folder, portable=True)
    if not previous or node.framing.to_record() != previous.framing.to_record():
        if frame := node.framing.to_record():
            item["image_framing"] = frame
        else:
            item.pop("image_framing", None)
    _details(item, node, previous, meeting)
    return item
