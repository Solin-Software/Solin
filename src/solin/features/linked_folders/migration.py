# pyright: strict
"""One-way import of frozen pre-journal manifests. No activation or journal writes."""

import json
from collections import defaultdict
from hashlib import sha256
from pathlib import Path, PureWindowsPath
from urllib.parse import urlsplit
from uuid import uuid4

from solin.core.atomic import sync_directory
from solin.core.linked_sync.activation import ActivationStore
from solin.core.linked_sync.binary_files import (
    WATCHED_FOLDER_STAGING_SUFFIX,
    publish_bytes_immutable,
)
from solin.core.linked_sync.discovery import AUXILIARY, REPEATABLE, RESOURCE
from solin.core.linked_sync.resources import (
    NON_FILE_URL_PREFIXES,
    automatic_occurrence_id,
    portable_resource_key,
)
from solin.core.linked_sync.tree import flatten_nodes
from solin.core.linked_sync.wire import VERSION, Record, is_list, is_record

from ._occurrences import meeting_paths

_MANIFEST = "_solin_manifest.json"
# Extension precedence is frozen to the v1 migration algorithm. It contributes to document identity.
_VIDEO = {
    ".mp4",
    ".mkv",
    ".avi",
    ".mov",
    ".webm",
    ".wmv",
    ".flv",
    ".m4v",
    ".mpeg",
    ".mpg",
    ".ts",
    ".mts",
    ".m2ts",
    ".3gp",
    ".ogv",
}
_AUDIO = {".mp3", ".aac", ".wav", ".ogg", ".flac", ".m4a", ".wma", ".opus"}
_IMAGE = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tiff", ".tif", ".ico", ".svg"}
_TIMED = _VIDEO | _AUDIO
_NON_VIDEO = _AUDIO | _IMAGE


def _object(value: object) -> Record:
    if not is_record(value):
        raise ValueError("Invalid legacy manifest record")
    return value


def _records(value: object) -> list[Record]:
    if not is_list(value):
        raise ValueError("Invalid legacy manifest rows")
    return [_object(v) for v in value]


def _meeting(folder: Path, manifest: Record, subject: dict[str, str]) -> dict[str, Record] | None:
    if "meeting_tree" not in manifest:
        return None
    block = _object(manifest["meeting_tree"])
    if not (subject.get("tree_key") and block.get("tree_key") == subject["tree_key"]) and not all(
        subject.get(k) and block.get(k) == subject[k] for k in ("pub_type", "monday", "meeting_tag")
    ):
        return None
    version = block.get("schema_version", 0)
    if type(version) is not int or not 0 <= version <= 4:
        raise ValueError("Unsupported legacy meeting version")
    # Missing fields are explicit nulls on the wire. Even a default changes the migration ID.
    meta: Record = {
        k: block.get(k)
        for k in (
            "tree_key",
            "pub_type",
            "monday",
            "meeting_tag",
            "folder_date",
            "canonical_reset_generation",
        )
    }
    meta[AUXILIARY] = True
    for field in ("linked_folder_files", "meeting_folder_imports"):
        for key, value in _object(block.get(field, {})).items():
            meta[f"{field}:{key}"] = value
    generation = block.get("canonical_reset_generation") or 0
    if type(generation) is not int or generation < 0:
        raise ValueError("Invalid legacy canonical generation")
    canonical: Record = {AUXILIARY: True, "generation": generation}
    deleted = block.get("deleted_source_keys", [])
    if not is_list(deleted) or not all(isinstance(v, str) for v in deleted):
        raise ValueError("Invalid legacy meeting exclusions")
    for source in deleted:
        canonical[f"deleted:{source}"] = True
    for key, value in _object(block.get("hidden_canonical_media", {})).items():
        canonical[f"hidden_canonical_media:{key}"] = meeting_paths(_object(value), folder, portable=True)
    entities = flatten_nodes(_records(block.get("nodes")))
    for key, entry in entities.items():
        if key.startswith("$"):
            raise ValueError("Reserved legacy occurrence ID")
        if entry.get("meeting_generated"):
            entry["__sync_canonical_generation"] = generation
        if entry["type"] == "media":
            item = meeting_paths(entry, folder, portable=True)
            ref = _object(item.get("media_ref") or {})
            path = ref.get("file_path") or item.get("resolved_url")
            if path:
                item[RESOURCE] = portable_resource_key(path, folder)
            entities[key] = item
    entities["$meeting"] = meta
    entities[f"$canonical:{generation}"] = canonical
    return entities


def _playlist_media(folder: Path, item: Record, index: int) -> None:
    url = item.get("url") or ""
    if not isinstance(url, str):
        raise ValueError("Invalid legacy media URL")
    if url and not url.lower().startswith(NON_FILE_URL_PREFIXES):
        path = Path(url)
        if path.is_absolute() and path.is_relative_to(folder):
            url = path.relative_to(folder).as_posix()
        elif PureWindowsPath(url).is_absolute() or path.is_absolute():
            # Never read arbitrary files named by a manifest from another machine.
            url = ".solin_cache/" + PureWindowsPath(url).name
    if url:
        item[RESOURCE] = portable_resource_key(url, folder)
    item["url"] = item.get(RESOURCE, "")
    item.setdefault("id", automatic_occurrence_id(url or f"item:{index}"))
    title = item.get("title") or ""
    if not isinstance(title, str):
        raise ValueError("Invalid legacy media title")
    item.setdefault(
        "auto_title",
        not title
        or Path(urlsplit(title).path).suffix.lower() in _TIMED
        or title == Path(url.partition("?")[0]).stem,
    )
    location: str = next(
        (
            str(item[k])
            for k in ("url", "download_url", "source_url", "file_path", "jworg_url")
            if item.get(k)
        ),
        "",
    )
    suffix = Path(urlsplit(location).path).suffix.lower()
    item[REPEATABLE] = suffix in _VIDEO or (suffix not in _NON_VIDEO and item.get("type") == "video")


def _playlist(folder: Path, manifest: Record) -> dict[str, Record] | None:
    processed = _object(manifest.get("processed", {}))
    if "playlist" not in manifest and not processed:
        return None
    doc = _object(manifest.get("playlist", {}))
    items = _records(doc.get("items", []))
    first: dict[str, int] = {}
    levels: dict[str, list[tuple[int, int, int, str, Record]]] = defaultdict(list)
    structural: dict[str, int] = defaultdict(int)
    for index, item in enumerate(items):
        _playlist_media(folder, item, index)
        parent = item.get("section_id") or ""
        if not isinstance(parent, str):
            raise ValueError("Invalid legacy playlist parent")
        first.setdefault(parent, index)
        levels[parent].append((index, 1, 0, "media", item))
    for field, parent_field in (("sections", "parent_id"), ("markers", "subsection_id")):
        for row in _records(doc.get(field, [])):
            parent = row.get(parent_field) or ""
            key = row.get("id")
            if not isinstance(key, str) or not key or not isinstance(parent, str):
                raise ValueError("Invalid legacy group or marker")
            kind = "marker" if field == "markers" else ("subsection" if parent else "section")
            fallback = structural[parent]
            structural[parent] += 1
            rank = row.get("position")
            if type(rank) is not int:
                rank = first.get(key, len(items) + fallback + 1) if field == "sections" else 10**9 + fallback
            slot = row.get("slot_order")
            levels[parent].append((rank, 0, slot if type(slot) is int else fallback, kind, row))

    def visit(parent: str, depth: int) -> list[Record]:
        if depth > 2 and parent in levels:
            raise ValueError("Invalid legacy playlist hierarchy")
        result: list[Record] = []
        for _, _, _, kind, row in sorted(levels.pop(parent, []), key=lambda value: value[:3]):
            key = row.get("id")
            if not isinstance(key, str) or not key or key.startswith("$"):
                raise ValueError("Invalid legacy occurrence ID")
            if kind != "media" and kind != ("section", "subsection", "marker")[depth]:
                raise ValueError("Invalid legacy playlist group or marker parent")
            record = {
                k: v
                for k, v in row.items()
                if k not in ("section_id", "parent_id", "subsection_id", "position", "slot_order")
            }
            record.update(type=kind, media_type=row.get("type"), children=visit(key, depth + 1))
            result.append(record)
        return result

    seed = flatten_nodes(visit("", 0))
    if levels:
        raise ValueError("Missing legacy playlist parent")
    seed["$migration:playlist"] = {AUXILIARY: True, "version": 1}
    for name, entry in processed.items():
        seed["$source:" + name] = {AUXILIARY: True, "source_name": name, "entry": entry}
    return seed


def _backup(root: Path, namespace: str, data: bytes) -> Path:
    directory = root / ".solin_sync" / namespace / "migration"
    path = directory / (sha256(data).hexdigest() + ".json")
    if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("Redirected migration backup")
    return path


def _read(folder: Path) -> bytes | None:
    path = folder / _MANIFEST
    if path.is_symlink() or folder.is_symlink() or folder.is_junction():
        raise ValueError("Redirected legacy manifest")
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def legacy_seed(
    folder: Path, namespace: str, subject: dict[str, str], database: Path
) -> dict[str, Record] | None:
    """Return the exact seed for JournalReplica.read after durably archiving the same read."""
    if namespace not in ("meeting", "playlist"):
        raise ValueError("Unknown linked document namespace")
    data = _read(folder)
    if data is None:
        return None
    manifest = _object(json.loads(data.decode("utf-8")))
    if type(manifest.get("version", 1)) is not int or manifest.get("version", 1) != 1:
        raise ValueError("Unsupported legacy manifest version")
    meeting = namespace == "meeting"
    seed = _meeting(folder, manifest, subject) if meeting else _playlist(folder, manifest)
    if seed is not None:
        backup = _backup(folder if meeting else database.parent, namespace, data)
        if backup.exists():
            if backup.read_bytes() != data:
                raise FileExistsError("Legacy backup differs from its content digest")
        else:
            publish_bytes_immutable(backup, data)
    return seed


def finish_migration(folder: Path, namespace: str) -> None:
    """Retire only an archived meeting whose seed reached the active journal. Playlists keep their file."""
    if namespace != "meeting":
        return
    data = _read(folder)
    if data is None:
        return
    activation = ActivationStore(folder, namespace).read()
    if activation is None:
        return
    backup = _backup(folder, namespace, data)
    if not backup.is_file() or backup.read_bytes() != data:
        return
    manifest = _object(json.loads(data))
    seed = _meeting(folder, manifest, activation.subject)
    if seed is None or "playlist" in manifest:
        return
    body: Record = {
        "version": VERSION,
        "namespace": namespace,
        "document_id": activation.document_id,
        "kind": "seed",
        "dependencies": [],
        "entities": seed,
    }
    operation_id = sha256(
        json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()
    operation = backup.parent.parent / "operations" / f"{operation_id}.json"
    if not operation.resolve().is_relative_to(folder.resolve()) or not operation.is_file():
        return
    if json.loads(operation.read_bytes()) != {**body, "id": operation_id} or _read(folder) != data:
        return
    # Take ownership of the directory entry before unlinking. A cloud replacement can
    # win even between the last read and rename. Restore it without overwriting a newer file.
    path = folder / _MANIFEST
    staged = backup.with_name(f"{uuid4().hex}{WATCHED_FOLDER_STAGING_SUFFIX}")
    try:
        path.rename(staged)
    except FileNotFoundError:
        return
    if staged.is_symlink() or not staged.is_file():
        raise ValueError("Legacy manifest changed during retirement")
    captured = staged.read_bytes()
    if captured != data:
        publish_bytes_immutable(_backup(folder, namespace, captured), captured)
        try:
            publish_bytes_immutable(path, captured)
        except FileExistsError:
            # Another replacement already occupies the original path. Both versions survive.
            staged.unlink()
            raise
    staged.unlink()
    sync_directory(folder)
    sync_directory(staged.parent)
