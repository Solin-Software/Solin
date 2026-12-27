"""Manifest normalization and validation for ``.solinplaylist``."""

from __future__ import annotations

import math
import re
import uuid
from collections.abc import Mapping
from typing import Any

from solin.core.media.remote import is_remote, valid_url
from solin.features.media_tree.details import verse_ranges

from .archive import MAX_ENTRIES
from .references import FIELDS

FORMAT = "com.solin.playlist"
BASE_SCHEMA = 1
CHAPTER_SCHEMA = 2
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_ASSET_PATH_RE = re.compile(
    r"^assets/([0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})"
    r"(\.[a-z0-9]{1,10})?$"
)
_MAX_URL_LENGTH = 16_384


def portable_playlist_snapshot(playlist: Mapping[str, Any]) -> dict[str, Any]:
    """Copy persisted JSON state while removing runtime keys and local locations."""
    normalized = _json_value(playlist, "playlist")
    if not isinstance(normalized, dict):
        raise ValueError("Playlist root must be an object")
    _validate_playlist_tree(normalized)
    for item in normalized["items"]:
        item["url"] = ""
        item.pop("source_url", None)
        item.pop("jworg_url", None)
        if not is_remote(item.get("thumbnail_url", "")):
            item.pop("thumbnail_url", None)
    return normalized


def reference_schema(reference: Mapping[str, Any]) -> int:
    """Return the earliest native schema that can represent this JW reference."""
    return CHAPTER_SCHEMA if "book_number" in reference else BASE_SCHEMA


def validate_native_manifest(value: object) -> dict[str, Any]:
    """Validate and return the manifest without coercing values."""
    if not isinstance(value, dict):
        raise ValueError("Manifest root must be an object")
    if value.get("format") != FORMAT:
        raise ValueError("Not a Solin playlist manifest")
    version = value.get("schema_version")
    if type(version) is not int:
        raise ValueError("Manifest schema_version must be an integer")
    if version not in (BASE_SCHEMA, CHAPTER_SCHEMA):
        raise ValueError(f"Unsupported Solin playlist schema version: {version}")

    playlist = value.get("playlist")
    if not isinstance(playlist, dict):
        raise ValueError("Manifest playlist must be an object")

    item_ids = _validate_playlist_tree(playlist)
    for item in playlist["items"]:
        if item.get("thumbnail_url"):
            _validate_remote_url(item["thumbnail_url"], "Thumbnail URL")
        if item.get("url") or item.get("source_url") or item.get("jworg_url"):
            raise ValueError("Playlist locations must be declared as sources")

    assets = value.get("assets")
    sources = value.get("sources")
    if not isinstance(assets, list) or not isinstance(sources, list):
        raise ValueError("Manifest assets and sources must be arrays")

    assets_by_id: dict[str, dict[str, Any]] = {}
    asset_paths: set[str] = set()
    thumbnail_owners: set[str] = set()
    for index, asset in enumerate(assets):
        if not isinstance(asset, dict):
            raise ValueError(f"Asset {index} must be an object")
        asset_id = _uuid_text(asset.get("id"), f"asset {index} id")
        if asset_id in assets_by_id:
            raise ValueError(f"Duplicate asset id: {asset_id}")
        path = asset.get("path")
        if not isinstance(path, str) or not (match := _ASSET_PATH_RE.fullmatch(path)):
            raise ValueError(f"Invalid asset path: {path!r}")
        if path.casefold() in asset_paths:
            raise ValueError(f"Duplicate asset path: {path}")
        path_asset_id = match.group(1)
        if path_asset_id != asset_id:
            raise ValueError("Asset id does not match its archive path")
        asset_paths.add(path.casefold())

        role = asset.get("role")
        if role not in ("media", "thumbnail"):
            raise ValueError(f"Invalid asset role: {role!r}")
        mime_type = asset.get("mime_type")
        if not isinstance(mime_type, str) or not _valid_mime_type(mime_type):
            raise ValueError(f"Invalid asset MIME type: {mime_type!r}")
        if role == "thumbnail" and mime_type != "image/jpeg":
            raise ValueError("Thumbnail assets must be JPEG images")
        if role == "media" and not mime_type.startswith(("audio/", "image/", "video/")):
            raise ValueError("Media assets must use an audio/image/video MIME type")
        size = asset.get("size")
        if type(size) is not int or size < 0:
            raise ValueError("Asset size must be a non-negative integer")
        sha256 = asset.get("sha256")
        if not isinstance(sha256, str) or not _SHA256_RE.fullmatch(sha256):
            raise ValueError("Asset sha256 is invalid")
        original_filename = asset.get("original_filename")
        if not isinstance(original_filename, str) or not _safe_filename(original_filename):
            raise ValueError("Asset original_filename is invalid")
        owners = asset.get("item_ids")
        if not isinstance(owners, list) or not owners:
            raise ValueError("Asset item_ids must be a non-empty array")
        if not all(isinstance(owner, str) for owner in owners):
            raise ValueError("Asset item_ids contains invalid owners")
        if len(set(owners)) != len(owners) or any(owner not in item_ids for owner in owners):
            raise ValueError("Asset item_ids contains invalid owners")
        if role == "thumbnail":
            if len(owners) != 1 or owners[0] in thumbnail_owners:
                raise ValueError("Each playlist item may own at most one thumbnail")
            thumbnail_owners.add(owners[0])
        assets_by_id[asset_id] = asset

    sources_by_item: dict[str, dict[str, Any]] = {}
    owners_by_id = {
        key: set(asset["item_ids"]) for key, asset in assets_by_id.items() if asset["role"] == "media"
    }
    for index, source in enumerate(sources):
        if not isinstance(source, dict):
            raise ValueError(f"Source {index} must be an object")
        item_id = source.get("item_id")
        if not isinstance(item_id, str) or item_id not in item_ids:
            raise ValueError("Source item_id is invalid")
        if item_id in sources_by_item:
            raise ValueError(f"Duplicate source for item: {item_id}")
        kind = source.get("kind")
        if kind == "embedded":
            asset_id = source.get("asset_id")
            if not isinstance(asset_id, str):
                raise ValueError("Embedded source asset is invalid")
            if item_id not in owners_by_id.get(asset_id, ()):
                raise ValueError("Embedded source asset is invalid")
            owners_by_id[asset_id].remove(item_id)
            origin_url = source.get("origin_url")
            if origin_url is not None:
                _validate_remote_url(origin_url, "Embedded source origin_url")
        elif kind == "direct":
            _validate_remote_url(source.get("url"), "Direct source url")
        elif kind == "jw":
            fallback_url = source.get("fallback_url")
            if fallback_url is not None:
                _validate_remote_url(fallback_url, "JW source fallback_url")
            reference = source.get("reference")
            if not isinstance(reference, dict) or not _valid_jw_reference(reference):
                raise ValueError("JW source reference is invalid")
            if version < reference_schema(reference):
                raise ValueError("JW source reference requires a newer playlist schema")
        else:
            raise ValueError(f"Invalid source kind: {kind!r}")
        sources_by_item[item_id] = source

    if set(sources_by_item) != item_ids:
        raise ValueError("Every playlist item must have exactly one source")
    if any(owners_by_id.values()):
        raise ValueError("Inconsistent asset ownership")

    return value


def regenerate_playlist_ids(
    playlist: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, str]]:
    """Regenerate playlist/tree identifiers and remap every structural reference."""
    copied = _json_value(playlist, "playlist")
    if not isinstance(copied, dict):
        raise ValueError("Playlist root must be an object")

    item_map = {item["id"]: str(uuid.uuid4()) for item in copied["items"]}
    section_map = {section["id"]: str(uuid.uuid4()) for section in copied.get("sections", [])}
    copied["id"] = str(uuid.uuid4())
    for item in copied["items"]:
        old_id = item["id"]
        item["id"] = item_map[old_id]
        _remap_optional(item, "section_id", section_map)
    for section in copied.get("sections", []):
        old_id = section["id"]
        section["id"] = section_map[old_id]
        section.setdefault("name", section.get("title", ""))
        _remap_optional(section, "parent_id", section_map)
    for marker in copied.get("markers", []):
        marker["id"] = str(uuid.uuid4())
        marker.setdefault("text", marker.get("title", ""))
        _remap_optional(marker, "subsection_id", section_map)
    return copied, item_map


def _remap_optional(record: dict[str, Any], key: str, mapping: Mapping[str, str]) -> None:
    value = record.get(key)
    if value:
        record[key] = mapping[value]


def _validate_playlist_tree(playlist: dict[str, Any]) -> set[str]:
    playlist_id = playlist.get("id")
    if not isinstance(playlist_id, str) or not _safe_identifier(playlist_id):
        raise ValueError("Playlist id must be a non-empty string")
    name = playlist.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Playlist name must be a non-empty string")
    items = playlist.get("items")
    sections = playlist.get("sections", [])
    markers = playlist.get("markers", [])
    if not isinstance(items, list):
        raise ValueError("Playlist items must be an array")
    if not isinstance(sections, list) or not isinstance(markers, list):
        raise ValueError("Playlist items, sections, and markers must be arrays")

    item_ids = _record_ids(items, "item")
    section_ids = _record_ids(sections, "section")
    marker_ids = _record_ids(markers, "marker")
    if item_ids & section_ids or marker_ids & (item_ids | section_ids):
        raise ValueError("Duplicate tree node id")
    by_id = {section["id"]: section for section in sections}
    for record in (*sections, *markers):
        for key in ("title", "name", "text", "color"):
            if key in record and not isinstance(record[key], str):
                raise ValueError(f"Invalid node {key}")
        for key in ("position", "slot_order", "color_hue"):
            if key in record and record[key] is None:
                raise ValueError(f"Invalid node {key}")
            validate_integer(record, key)

    for item in items:
        validate_item(item)
        section_id = item.get("section_id")
        _validate_optional_reference(section_id, "Item section_id")
        if section_id and section_id not in section_ids:
            raise ValueError("Item references an unknown section")
    for section in sections:
        if not section.get("name", section.get("title", "")).strip():
            raise ValueError("Missing section name")
        parent_id = section.get("parent_id")
        _validate_optional_reference(parent_id, "Section parent_id")
        if parent_id and (parent_id not in section_ids or parent_id == section["id"]):
            raise ValueError("Section references an invalid parent")
        if parent_id:
            parent = by_id[parent_id]
            if parent.get("parent_id"):
                raise ValueError("Playlist sections may only be nested one level")
    for marker in markers:
        if not marker.get("text", marker.get("title", "")).strip():
            raise ValueError("Missing marker text")
        subsection_id = marker.get("subsection_id")
        _validate_optional_reference(subsection_id, "Marker subsection_id")
        if not subsection_id or subsection_id not in section_ids:
            raise ValueError("Marker references an unknown subsection")
        if not by_id[subsection_id].get("parent_id"):
            raise ValueError("Marker target must be a subsection")
    return item_ids


def _record_ids(records: list[Any], label: str) -> set[str]:
    if len(records) > MAX_ENTRIES:
        raise ValueError("Too many playlist records")
    found: set[str] = set()
    for record in records:
        if not isinstance(record, dict):
            raise ValueError(f"Playlist {label}s must be objects")
        identifier = record.get("id")
        if not isinstance(identifier, str) or not _safe_identifier(identifier):
            raise ValueError(f"Playlist {label} id is invalid")
        if identifier in found:
            raise ValueError(f"Duplicate playlist {label} id")
        found.add(identifier)
    return found


def validate_integer(record: dict, key: str) -> None:
    value = record.get(key)
    if value is not None and (type(value) is not int or not 0 <= value < 2**63):
        raise ValueError(f"Invalid playlist integer: {key}")


def validate_item(item: dict) -> None:
    if "requested_verses" in item:
        verse_ranges(item["requested_verses"])
    if "checksum" in item and (
        not isinstance(item["checksum"], str)
        or (item["checksum"] and not re.fullmatch("[0-9a-fA-F]{32}", item["checksum"]))
    ):
        raise ValueError("Invalid recording checksum")
    for field in ("title", "url", "original_filename", "mime_type", "thumbnail_url"):
        if field in item and not isinstance(item[field], str):
            raise ValueError(f"Invalid item {field}")
    if item.get("original_filename") and not _safe_filename(item["original_filename"]):
        raise ValueError("Invalid original filename")
    seconds = item.get("duration_seconds")
    if seconds is not None and (type(seconds) not in (int, float) or not 0 <= seconds < 2**63 / 1000):
        raise ValueError("Invalid media duration")
    if item.get("type", "video") not in ("video", "audio", "image"):
        raise ValueError("Unsupported media type")
    for field in (
        *FIELDS[1:],
        "accuracy",
        "end_action",
        "major_multimedia_type",
        "start_trim_ticks",
        "end_trim_ticks",
        "base_duration_ticks",
    ):
        validate_integer(item, field)
    if item.get("key_symbol") is not None and (
        not isinstance(item["key_symbol"], str) or (item["key_symbol"] and not item["key_symbol"].strip())
    ):
        raise ValueError("Invalid key symbol")
    duration = item.get("base_duration_ticks")
    if duration and (item.get("start_trim_ticks") or 0) + (item.get("end_trim_ticks") or 0) >= duration:
        raise ValueError("Empty playback interval")


def _json_value(value: object, path: str, depth: int = 0) -> Any:
    if depth > 32:
        raise ValueError("Excessive metadata nesting")
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, child in value.items():
            if not isinstance(key, str):
                raise ValueError(f"{path} contains a non-string key")
            if key.startswith("_"):
                continue
            result[key] = _json_value(child, path, depth + 1)
        return result
    if isinstance(value, list):
        return [_json_value(child, path, depth + 1) for child in value]
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    raise ValueError(f"{path} contains a non-JSON value")


def _uuid_text(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a UUID string")
    try:
        canonical = str(uuid.UUID(value))
    except (ValueError, AttributeError) as exc:
        raise ValueError(f"{label} must be a UUID string") from exc
    if value != canonical:
        raise ValueError(f"{label} must use canonical UUID syntax")
    return canonical


def _safe_identifier(value: str) -> bool:
    return bool(
        value
        and len(value) <= 128
        and value not in {".", ".."}
        and "/" not in value
        and "\\" not in value
        and "\x00" not in value
    )


def _validate_optional_reference(value: object, label: str) -> None:
    if value is not None and value != "" and not isinstance(value, str):
        raise ValueError(f"{label} must be a string or null")


def _safe_filename(value: str) -> bool:
    return bool(
        value
        and len(value) <= 255
        and value not in {".", ".."}
        and "/" not in value
        and "\\" not in value
        and "\x00" not in value
    )


def _valid_mime_type(value: str) -> bool:
    if len(value) > 127 or "/" not in value or any(char.isspace() for char in value):
        return False
    major, _, minor = value.partition("/")
    return bool(major and minor)


def _validate_remote_url(value: object, label: str) -> None:
    if not isinstance(value, str) or not value or len(value) > _MAX_URL_LENGTH:
        raise ValueError(f"{label} is invalid")
    if not valid_url(value):
        raise ValueError(f"{label} must be an HTTP(S) URL")


def _valid_jw_reference(reference: Mapping[str, Any]) -> bool:
    if not set(reference).issubset(FIELDS):
        return False
    key_symbol = reference.get("key_symbol")
    if key_symbol is not None and (not isinstance(key_symbol, str) or not key_symbol.strip()):
        return False
    for key in FIELDS[1:]:
        value = reference.get(key)
        if value is not None and (type(value) is not int or not 0 <= value < 2**63):
            return False
    return bool(key_symbol or reference.get("doc_id"))
