# pyright: strict
"""Blocking linked-folder discovery and media preparation. No catalog or journal writes."""

import json
import os
from collections import Counter
from collections.abc import Mapping
from concurrent.futures import CancelledError
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from typing import Literal, cast
from uuid import NAMESPACE_URL, uuid5

from solin.core.documents.office import EXTENSIONS
from solin.core.jw.jwpub_import import open_publication
from solin.core.linked_sync.discovery import AUXILIARY, RESOURCE
from solin.core.linked_sync.resources import (
    automatic_occurrence_id,
    content_identity,
    content_signature,
    resource_identity_key,
)
from solin.core.linked_sync.wire import Record, is_list, is_record
from solin.core.media.formats import MEDIA_EXTENSIONS
from solin.core.media.remote import is_remote

from ..ingest import pipeline
from ..ingest.assets import promote_asset
from ..media_tree.domain import Node
from ..media_tree.scanner import read_file
from ..playlists import mapping, transfer
from ._pages import publish_pages
from .scanner import name_key, validate_component

type SourceKind = Literal["media", "pdf", "lo", "jwpub", "jwlplaylist", "solinplaylist"]
_KINDS: dict[str, SourceKind] = {
    **dict.fromkeys(MEDIA_EXTENSIONS, "media"),
    **dict.fromkeys(EXTENSIONS, "lo"),
    ".pdf": "pdf",
    ".jwpub": "jwpub",
    ".jwlplaylist": "jwlplaylist",
    ".solinplaylist": "solinplaylist",
}


@dataclass(frozen=True, slots=True)
class Source:
    path: Path
    kind: SourceKind
    signature: dict[str, str | int]

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def direct(self) -> bool:
        return self.kind == "media"


def _check(stop: Event | None) -> None:
    if stop is not None and stop.is_set():
        raise InterruptedError


def _reject_link(path: Path) -> None:
    if path.is_symlink() or path.is_junction():
        raise ValueError("Redirected linked folder or source")


def scan_sources(folder: Path, stop: Event | None = None) -> tuple[Source, ...]:
    """Read direct sources only. A failed or cancelled scan never returns a partial snapshot."""
    _check(stop)
    _reject_link(folder)
    sources: dict[str, Source] = {}
    with os.scandir(folder.absolute()) as entries:
        for entry in entries:
            _check(stop)
            if entry.name.casefold().startswith((".", "_solin")):
                continue
            path = Path(entry.path)
            kind = _KINDS.get(path.suffix.lower())
            if not kind or not entry.is_file(follow_symlinks=False):
                continue
            key = name_key(validate_component(entry.name))
            if key in sources:
                raise ValueError("Ambiguous linked source names")
            sources[key] = Source(path, kind, content_signature(path))
    _check(stop)
    return tuple(sources[key] for key in sorted(sources))


def _direct(source: Source) -> Node:
    item = read_file(str(source.path))
    if not item:
        raise ValueError("Unsupported media")
    key = automatic_occurrence_id(source.name)
    return Node(key, "media", item.title, path=item.path, media_type=item.media_type, duration=item.duration)


def _resource(node: Node) -> list[object]:
    """Ignore transient download URLs, edits and positions when identifying archive items."""
    details = node.details
    if node.bible_audio:
        return [
            "nwt",
            details.language.upper() or details.meps_language,
            details.book_number,
            details.track,
            details.requested_verses,
        ]
    if details.resolvable:
        return [
            "publication",
            node.media_type,
            details.key_symbol,
            details.doc_id,
            details.track,
            details.issue_tag,
            details.meps_language or details.language,
        ]
    if node.remote:
        return ["resource", node.media_type, node.path]
    return ["embedded", Path(node.path).stem, node.media_type]


def _jw_items(source: Source, stage: Path, stop: Event, language: str) -> tuple[Record, ...]:
    if source.kind == "jwpub":
        with open_publication(source.path, language, stop.is_set) as publication:
            ids = [item.id for doc in publication.catalog.documents for item in doc.media]
            items = publication.prepare(ids, stage)
            publication.release()
            return tuple(dict(item) for item in items)
    # The transfer reader exposes an unparameterized interchange dictionary.
    playlist = cast(
        Record,
        transfer.read_jwlplaylist(source.path, stage, should_cancel=stop.is_set),  # pyright: ignore[reportUnknownMemberType]
    )
    return tuple(playlist["items"])


def _document(source: Source, stage: Path, stop: Event, preferred: int, language: str) -> tuple[Node, ...]:
    # The generic batch discards native JW item IDs. Keep them through the shared
    # reader, mapper and promotion steps so unrelated insertions leave IDs intact.
    items: tuple[Record, ...] = ()
    assets: dict[str, str] = {}

    def promote(path: str) -> str:
        if path not in assets:
            assets[path] = promote_asset(path, stage, stop)
        return assets[path]

    if source.kind in ("jwpub", "jwlplaylist"):
        items = _jw_items(source, stage, stop, language)
        # Both shared ingest signatures accept unparameterized interchange dictionaries.
        nodes = tuple(mapping.media(item) for item in items)  # pyright: ignore[reportUnknownMemberType]
    else:
        batch = pipeline.prepare((str(source.path),), {}, stage, preferred, stop)  # pyright: ignore[reportUnknownMemberType]
        nodes = batch.nodes

    # As in Add media, a source contributes media in presentation order to an existing tree.
    result: list[Node] = []
    ordinals: Counter[str] = Counter()
    source_key = resource_identity_key(source.name)
    for node in nodes:
        _check(stop)
        if node.kind != "media":
            continue
        if source.kind in ("pdf", "lo"):
            key = f"solin:output:{source_key}:{len(result)}"
        else:
            if items:
                if node.pending:
                    node = pipeline.resolve(node, preferred)
                node = replace(node, path=promote(node.path), artwork=promote(node.artwork))
                identity: list[object] = ["native", str(items[len(result)]["source_item_id"])]
                if node.bible_audio:
                    identity.extend(_resource(node))
            else:
                identity = _resource(node)
            label = json.dumps(identity, ensure_ascii=False, separators=(",", ":"))
            name = json.dumps([source_key, label, ordinals[label]], ensure_ascii=False)
            ordinals[label] += 1
            key = f"solin:source-occurrence:{name}"
        identifier = str(uuid5(NAMESPACE_URL, key))
        path = "pending:" + identifier if node.pending else node.path
        result.append(replace(node, id=identifier, parent="", path=path))
    return tuple(result)


def processing_metadata(
    source: Source, nodes: tuple[Node, ...], *, meeting: bool = False
) -> dict[str, Record]:
    """Return v1 fields for $meeting or auxiliary entities for a playlist, without doing I/O."""
    name = source.name
    if meeting:
        return {
            "meeting_folder_imports:" + name: {
                "source_key": name,
                "path": name,
                "name": name,
                "kind": source.kind,
                "signature": source.signature.copy(),
                "status": "processed",
                "node_ids": [node.id for node in nodes],
            }
        }
    if source.direct:
        return {}
    virtual: list[Record] = []
    outputs: dict[str, None] = {}
    for node in nodes:
        url = "" if node.pending else node.path
        if url and not node.remote:
            relative = Path(url).relative_to(source.path.parent / ".solin_cache")
            if ".." in relative.parts:
                raise ValueError("Output escapes the linked cache")
            outputs[relative.as_posix()] = None
            url = ".solin_cache/" + relative.as_posix()
        if source.kind not in ("pdf", "lo"):
            # MediaDetails.record returns an unparameterized interchange dictionary.
            item = cast(Record, node.details.record())  # pyright: ignore[reportUnknownMemberType]
            item.update(id=node.id, title=node.title, url=url, type=node.media_type)
            virtual.append(item)
    entry: Record = {
        "type": source.path.suffix[1:].lower(),
        **source.signature,
        "outputs": list(outputs),
        "virtual_items": virtual,
    }
    return {"$source:" + name: {AUXILIARY: True, "source_name": name, "entry": entry}}


def processed_sources(entities: Mapping[str, Record], *, meeting: bool = False) -> dict[str, Record]:
    """Index portable v1 processing records before deciding which sources need preparation."""
    records: dict[str, Record] = {}
    if meeting:
        for field, record in entities.get("$meeting", {}).items():
            if not field.startswith("meeting_folder_imports:") or not is_record(record):
                continue
            if record.get("status") in ("processed", "failed") and content_identity(record.get("signature")):
                node_ids = record.get("node_ids")
                records[field.removeprefix("meeting_folder_imports:")] = {
                    "signature": record["signature"].copy(),
                    "kind": record.get("kind"),
                    "ids": [key for key in node_ids if isinstance(key, str)] if is_list(node_ids) else [],
                }
        return records

    owners: dict[tuple[str, str], list[str]] = {}
    for key, entity in entities.items():
        owner = entity.get("_source")
        if entity.get("type") == "media" and isinstance(owner, str):
            resource = str(entity.get(RESOURCE) or entity.get("url") or "")
            owners.setdefault((owner, resource_identity_key(resource)), []).append(key)
    for key, entity in entities.items():
        if not key.startswith("$source:") or not is_record(entry := entity.get("entry")):
            continue
        name = key.removeprefix("$source:")
        kind = _KINDS.get(Path(name).suffix.lower())
        if not kind or kind == "media" or not content_identity(entry):
            continue
        ids: list[str] = []
        if kind in ("pdf", "lo"):
            if is_list(outputs := entry.get("outputs")):
                for output in outputs:
                    if isinstance(output, str):
                        resource = resource_identity_key(".solin_cache/" + output)
                        ids.extend(owners.get((name, resource), []))
        elif is_list(items := entry.get("virtual_items")):
            ids.extend(item["id"] for item in items if is_record(item) and isinstance(item.get("id"), str))
        records[name] = {
            "kind": kind,
            "ids": ids,
            "signature": {"size": entry["size"], "sha256": entry["sha256"]},
        }
    return records


def _verify_assets(cache: Path, nodes: tuple[Node, ...], stop: Event) -> tuple[Node, ...]:
    """Shared content-addressed assets can be replaced independently by a cloud client."""
    root = cache / "assets"
    _reject_link(root)
    resolved = root.resolve()
    verified: dict[str, str] = {}

    def local(value: str) -> str:
        if not value or is_remote(value) or value.startswith("pending:"):
            return value
        if value not in verified:
            _check(stop)
            path = Path(value)
            if path.parent != resolved or path.is_symlink() or content_signature(path)["sha256"] != path.stem:
                raise ValueError("Inconsistent linked asset")
            # The shared pipeline resolves aliases. Runtime nodes must keep the selected folder spelling.
            verified[value] = str(root / path.name)
        return verified[value]

    return tuple(replace(n, path=local(n.path), artwork=local(n.artwork)) for n in nodes)


def _verify(source: Source, stop: Event) -> None:
    _check(stop)
    _reject_link(source.path.parent)
    _reject_link(source.path)
    if content_signature(source.path) != source.signature:
        raise OSError("Source changed during import")
    _check(stop)


def prepare_source(
    source: Source,
    stop: Event,
    *,
    meeting: bool = False,
    preferred: int = 720,
    language: str = "E",
) -> tuple[Node, ...]:
    """Prepare a changed source. Callers own placement and committing its processing record."""
    _check(stop)
    folder = source.path.parent
    _reject_link(folder)
    _reject_link(source.path)
    try:
        if source.direct:
            nodes = (_direct(source),)
            _verify(source, stop)
        else:
            # Ingest publishes by digest in the staging directory's sibling "assets".
            cache = folder / ".solin_cache"
            _reject_link(cache)
            cache.mkdir(exist_ok=True)
            with TemporaryDirectory(dir=cache, prefix=".import-") as stage:
                # Keep the ingest assets private until published with the v1 page names.
                pages = source.kind in ("pdf", "lo") and not meeting
                work = Path(stage) / "work" if pages else Path(stage)
                nodes = _document(source, work, stop, preferred, language)
                _reject_link(cache)
                if not pages:
                    nodes = _verify_assets(cache, nodes, stop)
                _verify(source, stop)
                if pages:
                    nodes = publish_pages(source.name, source.signature, cache, nodes, stop)
    except CancelledError as exc:
        raise InterruptedError from exc
    _check(stop)
    if not meeting:
        return nodes
    result: list[Node] = []
    for index, node in enumerate(nodes):
        key = automatic_occurrence_id(f"{source.name}#output:{index}", content=source.signature)
        result.append(replace(node, id=key, path="pending:" + key if node.pending else node.path))
    return tuple(result)
