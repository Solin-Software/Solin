"""Materialize linked playlists and meetings against the last locally presented causal view."""

from dataclasses import dataclass, replace
from logging import getLogger
from pathlib import Path
from threading import Event
from zipfile import BadZipFile

from solin.core.linked_sync.discovery import CONTENT, DISCOVERED, RESOURCE, SUPPRESSED, ResourceSuppressions
from solin.core.linked_sync.journal import JournalReplica, ReplicaSnapshot
from solin.core.linked_sync.resources import content_identity, portable_resource_key

from ..media_tree.domain import Node, Tree
from ..meetings.mapping import section_codes
from .codec import LinkedTree, decode_tree, encode_tree
from .files import materialize, remove_local_source
from .migration import legacy_seed
from .sources import Source, prepare_source, processed_sources, processing_metadata, scan_sources
from .storage import Document

# Deployment policy. With this disabled, section folding is a shared v1 field.
LOCAL_SECTION_EXPANSION = True


@dataclass(frozen=True, slots=True)
class ScanOptions:
    language: str
    quality: int
    office: bool


def _namespace(doc: Document) -> str:
    return "meeting" if doc.meeting else "playlist"


def apply_snapshot(doc: Document, snapshot: ReplicaSnapshot) -> None:
    tree = decode_tree(
        _namespace(doc),
        doc.folder,
        snapshot.entities,
        current=doc.nodes,
        local_collapse=LOCAL_SECTION_EXPANSION,
    )
    for node in tree.nodes:
        for value in (node.path, node.artwork):
            if value and Path(value).is_absolute():
                portable_resource_key(value, doc.folder)
    doc.nodes, doc.origins, doc.exclusions = tree.nodes, tree.origins, tree.deleted_source_keys
    if doc.generation and doc.generation != snapshot.document_id:
        doc.content_changed = True
    doc.generation = snapshot.document_id or ""
    doc.base = snapshot.to_dict()


def publish(
    doc: Document,
    replica: JournalReplica,
    base: ReplicaSnapshot,
    metadata: dict,
    *,
    discovered: dict[str, Source] | None = None,
) -> ReplicaSnapshot:
    view = LinkedTree(doc.nodes, doc.origins, doc.exclusions, metadata=metadata)
    edit = encode_tree(
        _namespace(doc),
        doc.folder,
        view,
        base=base.entities,
        local_collapse=LOCAL_SECTION_EXPANSION,
        restore=doc.restore,
    )
    if discovered is not None:
        by_id = {n.id: n for n in doc.nodes}
        for key, source in discovered.items():
            if key not in edit.entities:
                continue
            entry = edit.entities[key]
            # An authored passage is an occurrence. A copy sharing its MP3 must not absorb it.
            if not by_id[key].bible_audio:
                entry[DISCOVERED] = True
            if source.direct and doc.meeting:
                entry[CONTENT] = source.signature
            if not source.direct:
                entry["_source"] = source.name
        for source in {s.name: s for s in discovered.values()}.values():
            nodes = tuple(by_id[k] for k in doc.sources[source.name]["ids"] if k in by_id)
            fields = processing_metadata(source, nodes, meeting=doc.meeting)
            if doc.meeting:
                edit.entities["$meeting"].update(fields)
            else:
                edit.entities.update(fields)
        # Discovery may only add observations, never republish another operator's projection.
        for key, value in base.entities.items():
            if key not in discovered and not key.startswith(("$meeting", "$source:")):
                edit.entities[key] = value
    elif doc.meeting:
        for item in edit.entities.values():
            if (name := item.get(RESOURCE)) and name in doc.sources:
                item[CONTENT] = doc.sources[name]["signature"]
    for key, record in base.entities.items():
        if key.startswith("$source:"):
            edit.entities.setdefault(key, record)
    result = replica.commit(base, edit.entities, restore_ids=edit.restore_ids)
    doc.dirty = doc.restore = False
    return result


def _place(doc: Document, additions: list[Node]) -> None:
    if not additions:
        return
    code = "lac" if doc.context.startswith("meeting:mwb:") else "public_talk"
    codes = section_codes(doc.origins, include_renamed=True)
    parent = (
        next((n.id for n in doc.nodes if n.kind == "section" and codes.get(n.id) == code), "")
        if doc.meeting
        else ""
    )
    tree = Tree(doc.nodes)
    position = tree.end[parent]
    if parent and (children := tree.children[parent]):
        # Count a subsection and all its descendants as one item.
        position = tree.end[children[0]]
    batch = tuple(replace(n, parent=parent) for n in additions)
    doc.nodes = doc.nodes[:position] + batch + doc.nodes[position:]


def _relocated(old: Node, incoming: Node) -> Node | None:
    """Keep operator edits when an archive moves the same recording."""
    details = old.details
    if old.bible_audio:
        if incoming.pending:
            return None
        recording = details.chapter_recording(
            incoming.path if incoming.remote else incoming.details.source_url,
            incoming.details.checksum,
            incoming.details.base_duration_ticks,
        )
        if not recording:
            return None
        details = recording
    return replace(old, path=incoming.path, artwork=incoming.artwork, details=details)


def discover(doc: Document, options: ScanOptions, stop: Event, entities: dict) -> dict[str, Source]:
    sources = scan_sources(doc.folder, stop)
    for name, remote in processed_sources(entities, meeting=doc.meeting).items():
        if remote["kind"] != "media":
            doc.sources[name] = remote
    suppressed = ResourceSuppressions(entities)
    removed = {v.get("occurrence_id") for v in entities.values() if v.get(SUPPRESSED)}
    known = {n.id: n for n in doc.nodes}
    paths = {Path(n.path): n for n in doc.nodes if n.path and not n.remote and not n.pending}
    additions: list[Node] = []
    updates: dict[str, Source] = {}
    seen: set[str] = set()
    for source in sources:
        name = source.name
        seen.add(name)
        previous = doc.sources.get(name)
        if source.kind == "lo" and not options.office:
            continue
        if previous and previous["signature"] == source.signature:
            if not doc.shared and source.direct and previous.get("remove") and source.path not in paths:
                remove_local_source(doc, name, source.signature)
                doc.sources.pop(name)
            elif previous.get("remove") and source.path in paths:
                doc.sources[name] = {k: v for k, v in previous.items() if k != "remove"}
            continue
        if source.direct and suppressed.blocks(name, source.signature if doc.meeting else None):
            continue
        record: dict = {"signature": source.signature, "kind": source.kind, "ids": []}
        if source.direct and (existing := paths.get(source.path)):
            doc.content_changed = True
            record["ids"] = [existing.id]
            doc.sources[name] = record
            continue
        if source.direct and any(
            n.get(RESOURCE) == name
            and n.get(CONTENT)
            and content_identity(n[CONTENT]) == content_identity(source.signature)
            for n in entities.values()
        ):
            continue
        try:
            nodes = prepare_source(
                source, stop, meeting=doc.meeting, preferred=options.quality, language=options.language
            )
        except InterruptedError:
            raise
        except (ValueError, OSError, RuntimeError, BadZipFile):
            # A cloud download can be visible before its last bytes arrive. Keep the last
            # good conversion, but do not acknowledge this version of the source.
            getLogger(__name__).warning("Could not prepare linked source %r", name, exc_info=True)
            doc.failed_sources.add(name)
            continue
        for n in nodes:
            if n.id in removed:
                continue
            record["ids"].append(n.id)
            if old := known.get(n.id):
                if not source.direct and previous and old.path != n.path and (updated := _relocated(old, n)):
                    known[n.id] = updated
                    updates[n.id] = source
                continue
            additions.append(n)
            updates[n.id] = source
        doc.sources[name] = record
    gone: set[str] = set()
    if not doc.shared:
        for name in doc.sources.keys() - seen:
            record = doc.sources.pop(name)
            if record["kind"] == "media":
                gone.update(
                    k for k in record["ids"] if k in known and Path(known[k].path) == doc.folder / name
                )
    doc.nodes = tuple(n for key, n in known.items() if key not in gone)
    _place(doc, additions)
    return updates


def synchronize(
    doc: Document,
    replica: JournalReplica,
    options: ScanOptions,
    stop: Event,
    metadata: dict,
    *,
    initialize: bool = False,
) -> ReplicaSnapshot:
    seed = None
    if not doc.meeting and not initialize and not doc.generation and not replica.document_id:
        seed = legacy_seed(doc.folder, "playlist", {}, replica.database)
    snapshot = replica.read(seed)
    if doc.meeting and snapshot.entities:
        identity = snapshot.entities.get("$meeting", {})
        if any(
            identity.get(field) and identity[field] != metadata[field]
            for field in ("tree_key", "monday", "pub_type", "meeting_tag")
        ):
            raise ValueError("Incompatible meeting document")
    if doc.generation and snapshot.document_id != doc.generation and not doc.dirty:
        doc.sources = {}
    if doc.generation and doc.generation != snapshot.document_id and doc.dirty:
        raise ValueError("Pending edit for retired generation")
    if initialize or doc.dirty:
        materialize(doc)
        base = ReplicaSnapshot.from_dict(doc.base) if doc.base and not initialize else ReplicaSnapshot()
        if not doc.meeting and not replica.document_id:
            replica.initialize_document()
        snapshot = publish(doc, replica, base, metadata)
    if replica.waiting_count and not snapshot.entities:
        raise OSError("Waiting for linked document dependencies")
    if doc.meeting and not snapshot.entities:
        raise OSError("Waiting for the initial meeting")
    apply_snapshot(doc, snapshot)
    additions = discover(doc, options, stop, snapshot.entities)
    if additions:
        snapshot = publish(doc, replica, snapshot, metadata, discovered=additions)
        apply_snapshot(doc, snapshot)
    return snapshot
