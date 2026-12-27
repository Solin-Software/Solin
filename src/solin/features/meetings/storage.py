"""Meeting destinations share the profile transaction and the generic editable tree."""

import json
import sqlite3
from dataclasses import dataclass, replace
from datetime import date
from typing import Literal

from solin.core.media.framing import ImageTransform
from solin.core.media.publication_assets import PublicationAssetLease

from ..media_tree.domain import Node
from ..media_tree.repository import TreeCommand, TreeResult, in_transaction
from . import canonical
from .mapping import additional_media, flatten, nested, section_codes, source_reference, sources
from .records import CoverUpdate, Edition, MeetingKey, Resolution, Snapshot
from .tree_merger import MeetingTreeMerger, overlay_durable_media_state
from .tree_types import iter_nodes, official_key


@dataclass(frozen=True, slots=True)
class MeetingCommand:
    action: Literal["catalog", "publish", "resolve", "read", "cover", "bind", "baseline"]
    profile: str
    token: str
    key: MeetingKey | None = None
    edition: Edition | None = None
    patches: tuple[Resolution, ...] = ()
    oldest: date | None = None
    cover: CoverUpdate | None = None
    lease: PublicationAssetLease | None = None


@dataclass(frozen=True, slots=True)
class MeetingResult:
    command: MeetingCommand
    snapshots: tuple[Snapshot, ...] = ()
    error: bool = False


def create_v3(db: sqlite3.Connection) -> None:
    db.execute("""
    CREATE TABLE meetings (
        profile_id TEXT NOT NULL, context TEXT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('mwb','wt','memorial')), day TEXT NOT NULL,
        language TEXT NOT NULL, sign INTEGER NOT NULL CHECK(sign IN (0,1)),
        title TEXT NOT NULL, issue TEXT NOT NULL, cover TEXT NOT NULL,
        dependencies TEXT NOT NULL CHECK(json_type(dependencies)='array'),
        PRIMARY KEY(profile_id,context),
        UNIQUE(profile_id,day,kind,language,sign),
        FOREIGN KEY(profile_id,context) REFERENCES media_trees(profile_id,context) ON DELETE CASCADE
    ) STRICT""")
    db.execute("""
    CREATE TABLE meeting_origins (
        profile_id TEXT NOT NULL, context TEXT NOT NULL, node_id TEXT NOT NULL,
        payload TEXT NOT NULL CHECK(json_type(payload)='object'),
        PRIMARY KEY(profile_id,context,node_id),
        FOREIGN KEY(profile_id,context) REFERENCES meetings(profile_id,context) ON DELETE CASCADE
    ) STRICT""")
    db.execute("""
    CREATE TABLE meeting_exclusions (
        profile_id TEXT NOT NULL, context TEXT NOT NULL, source_key TEXT NOT NULL,
        PRIMARY KEY(profile_id,context,source_key),
        FOREIGN KEY(profile_id,context) REFERENCES meetings(profile_id,context) ON DELETE CASCADE
    ) STRICT""")


def upgrade_to_v4(db: sqlite3.Connection) -> None:
    """Both preview layouts shipped with user_version 3. Preserve explicit completion flags."""
    columns = {row[1] for row in db.execute("PRAGMA table_info(meetings)")}
    if "complete" in columns:
        return
    db.execute("ALTER TABLE meetings ADD COLUMN complete INTEGER NOT NULL DEFAULT 0 CHECK(complete IN (0,1))")
    # Early v3 discarded dependencies on partial editions. Empty lists need revalidation.
    db.execute("UPDATE meetings SET complete = 1 WHERE json_array_length(dependencies) > 0")


def upgrade_to_v5(db: sqlite3.Connection) -> None:
    # Track the applied edition independently of visible occurrences and operator exclusions.
    db.execute("""
    CREATE TABLE IF NOT EXISTS meeting_images (
        profile_id TEXT NOT NULL, context TEXT NOT NULL, digest TEXT NOT NULL,
        PRIMARY KEY(profile_id,context,digest),
        FOREIGN KEY(profile_id,context) REFERENCES meetings(profile_id,context) ON DELETE CASCADE
    ) STRICT""")
    db.execute("""
    INSERT OR IGNORE INTO meeting_images
    SELECT profile_id,context,json_extract(payload,'$.media_ref.asset_hash')
    FROM meeting_origins WHERE length(json_extract(payload,'$.media_ref.asset_hash'))=64""")


def upgrade_to_v7(db: sqlite3.Connection) -> None:
    if "canonical" not in {row[1] for row in db.execute("PRAGMA table_info(meetings)")}:
        db.execute("ALTER TABLE meetings ADD COLUMN canonical TEXT CHECK(json_type(canonical)='array')")


def upgrade_to_v11(db: sqlite3.Connection) -> None:
    """Move the preview's optional v1 occurrence records into the shared tree."""
    for profile, context, key, payload in db.execute("""
        SELECT profile_id,context,node_id,payload FROM meeting_origins
        WHERE json_type(payload,'$.image_framing')='object'"""):
        framing = ImageTransform.from_record(json.loads(payload)["image_framing"])
        db.execute(
            """UPDATE media_nodes SET framing_zoom=?, framing_x=?, framing_y=?
               WHERE profile_id=? AND context=? AND id=? AND kind='media' AND media_type='image'""",
            (framing.zoom, framing.norm_x, framing.norm_y, profile, context, key),
        )
    # Older publication DTOs also included a placeholder inside the source reference.
    db.execute("""
        UPDATE meeting_origins SET payload=json_remove(payload,'$.image_framing','$.media_ref.image_framing')
        WHERE json_type(payload,'$.image_framing') IS NOT NULL
           OR json_type(payload,'$.media_ref.image_framing') IS NOT NULL""")
    db.execute("DELETE FROM meeting_origins WHERE payload='{}'")
    destinations = db.execute(
        "SELECT profile_id,context FROM meetings WHERE instr(canonical,'image_framing')"
    ).fetchall()
    for dest in destinations:
        _write_baseline(db, dest, _baseline(db, dest))


def upgrade_to_v18(db: sqlite3.Connection) -> None:
    """Repair previously imported Part links in place, without replaying source imports."""
    rows = db.execute("""
        SELECT n.profile_id, n.context, n.id, n.path, o.payload
        FROM media_nodes n JOIN meetings USING (profile_id, context)
        LEFT JOIN meeting_origins o
            ON o.profile_id=n.profile_id AND o.context=n.context AND o.node_id=n.id
        WHERE n.kind='media' AND n.media_type='video'
            AND (n.path GLOB 'solin-part:*' OR
                 json_extract(o.payload, '$.media_ref.mime_type')='application/x-solin-part')
    """).fetchall()
    changed: set[Destination] = set()
    for profile, context, key, path, payload in rows:
        origin = json.loads(payload) if payload else {}
        ref = origin.get("media_ref") or {}
        ref.setdefault("file_path", path)
        origin.update(media_type="part", media_ref=ref)
        dest = profile, context
        _origins(db, dest, {key: origin})
        db.execute(
            "UPDATE media_nodes SET media_type='',path='',duration=0,artwork='' "
            "WHERE profile_id=? AND context=? AND id=?",
            (*dest, key),
        )
        changed.add(dest)
    db.executemany("UPDATE media_trees SET revision=revision+1 WHERE profile_id=? AND context=?", changed)


def validate(db: sqlite3.Connection) -> None:
    db.execute(
        "SELECT kind,day,language,sign,title,issue,cover,dependencies,complete,canonical FROM meetings LIMIT 0"
    )
    db.execute("SELECT artwork FROM media_nodes LIMIT 0")
    db.execute("SELECT node_id,payload FROM meeting_origins LIMIT 0")
    db.execute("SELECT digest FROM meeting_images LIMIT 0")
    db.execute("SELECT source_key FROM meeting_exclusions LIMIT 0")
    for table, parent in (
        ("meetings", "media_trees"),
        ("meeting_origins", "meetings"),
        ("meeting_exclusions", "meetings"),
        ("meeting_images", "meetings"),
    ):
        edges = [(row[2], row[3], row[4], row[6]) for row in db.execute(f"PRAGMA foreign_key_list({table})")]
        if edges != [(parent, name, name, "CASCADE") for name in ("profile_id", "context")]:
            raise sqlite3.DatabaseError("Broken meeting destination reference")


type Destination = tuple[str, str]


def _metadata(db: sqlite3.Connection, dest: Destination) -> dict[str, dict]:
    return {
        key: json.loads(payload)
        for key, payload in db.execute(
            "SELECT node_id,payload FROM meeting_origins WHERE profile_id=? AND context=?", dest
        )
    }


def _origins(db: sqlite3.Connection, dest: Destination, metadata: dict[str, dict]) -> None:
    db.executemany(
        "INSERT OR REPLACE INTO meeting_origins VALUES(?,?,?,?)",
        ((*dest, key, json.dumps(value, ensure_ascii=False)) for key, value in metadata.items() if value),
    )


def _exclude(db: sqlite3.Connection, dest: Destination, keys: set[str]) -> None:
    db.executemany("INSERT OR IGNORE INTO meeting_exclusions VALUES(?,?,?)", ((*dest, key) for key in keys))


def _exclusions(db: sqlite3.Connection, dest: Destination) -> set[str]:
    return {
        row[0]
        for row in db.execute(
            "SELECT source_key FROM meeting_exclusions WHERE profile_id=? AND context=?", dest
        )
    }


def _baseline(db: sqlite3.Connection, dest: Destination) -> list[dict]:
    row = db.execute("SELECT canonical FROM meetings WHERE profile_id=? AND context=?", dest).fetchone()
    return json.loads(row[0]) if row and row[0] else []


def _save_baseline(
    db: sqlite3.Connection,
    dest: Destination,
    official: list[dict],
    previous: list[dict],
    *,
    capture: bool = False,
) -> None:
    """Keep official order independent of edits, retaining resolved media even while hidden."""
    flat = list(flatten(official))
    normalized = nested(tuple(n for n, _ in flat), {n.id: meta for n, meta in flat})
    saved = {key: n for n in iter_nodes(previous) if (key := official_key(n))}
    for item in iter_nodes(normalized):
        if source := saved.get(official_key(item)):
            overlay_durable_media_state(source, item, prefer_saved=capture)
            item["id"] = source.get("id") or item["id"]
    _write_baseline(db, dest, normalized)


def _write_baseline(db: sqlite3.Connection, dest: Destination, nodes: list[dict]) -> None:
    """Only hidden official images lack an editable row to own their framing."""
    visible = None
    for item in iter_nodes(nodes):
        if ref := item.get("media_ref"):
            ref.pop("image_framing", None)
        record = item.pop("image_framing", None)
        if record is None or item.get("media_type") != "image":
            continue
        if visible is None:
            visible = {official_key(meta) for meta in _metadata(db, dest).values()}
        if official_key(item) not in visible and (value := ImageTransform.from_record(record).to_record()):
            item["image_framing"] = value
    db.execute(
        "UPDATE meetings SET canonical=? WHERE profile_id=? AND context=?",
        (json.dumps(nodes, ensure_ascii=False, separators=(",", ":")), *dest),
    )


def _replace_origins(db: sqlite3.Connection, dest: Destination, flat: list[tuple[Node, dict]]) -> None:
    db.execute("DELETE FROM meeting_origins WHERE profile_id=? AND context=?", dest)
    _origins(db, dest, {n.id: meta for n, meta in flat})


def linked_metadata(db: sqlite3.Connection, dest: Destination) -> tuple[dict[str, dict], set[str]]:
    return _metadata(db, dest), _exclusions(db, dest)


def replace_linked_metadata(
    db: sqlite3.Connection, dest: Destination, origins: dict[str, dict], exclusions: set[str]
) -> None:
    db.execute("DELETE FROM meeting_origins WHERE profile_id=? AND context=?", dest)
    _origins(db, dest, origins)
    db.execute("DELETE FROM meeting_exclusions WHERE profile_id=? AND context=?", dest)
    _exclude(db, dest, exclusions)


def restore(db: sqlite3.Connection, command: TreeCommand) -> TreeResult:
    """Reset official occurrences and exclusions in the same revision-checked write."""
    dest = command.profile_id, command.context
    current = in_transaction(db, TreeCommand(*dest))
    baseline = _baseline(db, dest)
    if not baseline or current.revision != command.revision or command.nodes is not None:
        return TreeResult(command, current.revision, error="conflict")
    layout = nested(current.nodes, _metadata(db, dest))
    flat = list(flatten(canonical.restore(baseline, layout), current=current.tree.by_id))
    result = in_transaction(db, TreeCommand(*dest, current.revision, tuple(n for n, _ in flat)))
    if not result.error:
        _replace_origins(db, dest, flat)
        if any("image_framing" in item for item in iter_nodes(baseline)):
            _write_baseline(db, dest, baseline)
        db.execute("DELETE FROM meeting_exclusions WHERE profile_id=? AND context=?", dest)
    return result


def sync_edit(
    db: sqlite3.Connection, profile_id: str, context: str, before: tuple[Node, ...], after: tuple[Node, ...]
) -> None:
    """Record only operator overrides. Publication refreshes bypass this hook."""
    if not context.startswith("meeting:"):
        return
    dest = profile_id, context
    current = {n.id: n for n in after}
    changes = [
        (old, new)
        for old in before
        if (new := current.get(old.id)) is None or old.path != new.path or old.title != new.title
    ]
    if not changes:
        return
    meta = _metadata(db, dest)
    capture = False
    for old, new in changes:
        if not (source := meta.get(old.id)):
            continue
        if old.kind == "media" and official_key(source):
            capture = True
        if new is None or old.path != new.path:
            if key := source.get("meeting_source_key"):
                _exclude(db, dest, {key})
            db.execute(
                "DELETE FROM meeting_origins WHERE profile_id=? AND context=? AND node_id=?", (*dest, old.id)
            )
        else:
            _origins(db, dest, {old.id: dict(source, user_title_override=True, auto_title=False)})
    # Capture pre-edit state after detaching origins so only hidden images retain a backup.
    if capture and (baseline := _baseline(db, dest)):
        _save_baseline(db, dest, baseline, nested(before, meta), capture=True)


def _publish(
    db: sqlite3.Connection, profile: str, key: MeetingKey, edition: Edition, *, importing: bool = False
) -> None:
    dest = profile, key.context
    old = in_transaction(db, TreeCommand(*dest))
    hashes = {(n.get("media_ref") or {}).get("asset_hash") for n in iter_nodes(edition.nodes)}
    nodes = edition.nodes
    baseline = _baseline(db, dest) if old.revision else []
    if old.revision:
        if importing:
            return
        excluded = _exclusions(db, dest)
        saved = nested(old.nodes, _metadata(db, dest))
        nodes = MeetingTreeMerger(nodes, excluded, preserve_missing=not edition.complete).merge(saved)
    flat = list(flatten(nodes, current=old.tree.by_id))
    values = tuple(n for n, _ in flat)
    if not old.revision or values != old.nodes:
        in_transaction(db, TreeCommand(*dest, old.revision, values))
    db.execute(
        """INSERT INTO meetings (profile_id,context,kind,day,language,sign,title,issue,cover,dependencies,complete)
        VALUES(?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(profile_id,context) DO UPDATE SET title=excluded.title,issue=excluded.issue,
        cover=excluded.cover,
        dependencies=CASE WHEN excluded.complete THEN excluded.dependencies ELSE meetings.dependencies END,
        complete=excluded.complete""",
        (
            *dest,
            key.kind,
            key.day.isoformat(),
            key.language,
            key.sign,
            edition.title,
            edition.issue,
            edition.cover,
            json.dumps(edition.dependencies),
            edition.complete,
        ),
    )
    if edition.complete:
        db.execute("DELETE FROM meeting_images WHERE profile_id=? AND context=?", dest)
    db.executemany(
        "INSERT OR IGNORE INTO meeting_images VALUES(?,?,?)", ((*dest, digest) for digest in hashes if digest)
    )
    _replace_origins(db, dest, flat)
    if edition.complete and not importing:
        _save_baseline(db, dest, edition.nodes, baseline)


def import_meeting(
    db: sqlite3.Connection,
    profile_id: str,
    kind: str,
    day: date,
    language: str,
    sign: bool,
    issue: str,
    record: dict,
) -> None:
    key = MeetingKey(kind, day, language, sign)
    dest = profile_id, key.context
    if db.execute("SELECT 1 FROM media_trees WHERE profile_id=? AND context=?", dest).fetchone():
        return

    # Keep original user files by reference. Rebuild publication images from their
    # source instead of pointing into another application's extracted archives.
    def sanitized(items: list[dict], depth: int = 0) -> list[dict]:
        if depth > 2 and items:
            raise ValueError("Invalid legacy tree depth")
        result = []
        for raw in items:
            item = dict(raw)
            item["children"] = sanitized(item.get("children") or [], depth + 1)
            if item.get("meeting_generated") and item.get("media_type") == "image":
                item["media_ref"] = dict(item.get("media_ref") or {}, file_path="")
                item.pop("resolved_url", None)
            result.append(item)
        return result

    title = (record.get("overview") or {}).get("title") or ""
    _publish(
        db, profile_id, key, Edition(title, issue, "", sanitized(record["nodes"]), [], False), importing=True
    )
    _exclude(db, dest, set(record.get("deleted_source_keys") or []))
    if official := record.get("canonical_nodes"):
        hidden = record.get("hidden_canonical_media") or {}
        _save_baseline(db, dest, sanitized(official), sanitized(list(hidden.values())), capture=True)


def _resolve(db: sqlite3.Connection, dest: Destination, patches: tuple[Resolution, ...]) -> None:
    tree = in_transaction(db, TreeCommand(*dest))
    if not tree.revision:
        return
    meta = _metadata(db, dest)
    by_id = {patch.source.key: patch for patch in patches}
    updated = []
    for node in tree.nodes:
        patch = by_id.get(node.id)
        origin = meta.get(node.id, {})
        if (
            patch
            and patch.url
            and patch.source.ref == source_reference(node, origin)
            and patch.source.url == node.path
            and patch.source.preferred_height == origin.get("preferred_height", 0)
        ):
            details = node.details
            duration_ticks = patch.duration_ticks
            if node.bible_audio:
                recording = details.chapter_recording(patch.url, patch.checksum, duration_ticks)
                if not recording:
                    updated.append(node)
                    continue
                details = recording
                duration_ticks = details.base_duration_ticks
            elif node.media_type == "image":
                origin["media_ref"] = dict(patch.source.ref, file_path=patch.url)
            else:
                origin.update(resolved_checksum=patch.checksum, preferred_height=patch.preferred_height)
            title = node.title
            if patch.title and origin.get("auto_title") and not origin.get("user_title_override"):
                title = patch.title
                origin["auto_title"] = False
            _origins(db, dest, {node.id: origin})
            node = replace(
                node,
                title=title,
                path=patch.url,
                artwork=patch.artwork or node.artwork,
                duration=duration_ticks // 10_000 or node.duration,
                details=replace(details, base_duration_ticks=details.base_duration_ticks or duration_ticks),
            )
        updated.append(node)
    if tuple(updated) != tree.nodes:
        in_transaction(db, TreeCommand(*dest, tree.revision, tuple(updated)))


def _snapshots(db: sqlite3.Connection, profile: str, key: MeetingKey | None) -> tuple[Snapshot, ...]:
    query = "SELECT kind,day,language,sign,title,cover,dependencies,complete,canonical FROM meetings WHERE profile_id=?"
    parameters: tuple[str, ...] = (profile,)
    if key:
        query += " AND context=?"
        parameters += (key.context,)
    result = []
    for kind, day, language, sign, title, cover, deps, complete, baseline in db.execute(query, parameters):
        identity = MeetingKey(kind, date.fromisoformat(day), language, bool(sign))
        dest = profile, identity.context
        data = in_transaction(db, TreeCommand(*dest))
        metadata = _metadata(db, dest)
        media = tuple(sources(data.nodes, metadata))
        dependencies = tuple(json.loads(deps))
        if kind != "memorial" and complete and dependencies and "cover_member" not in dependencies[0]:
            # Do not flash the issue cover while the saved edition is repaired.
            cover = ""
        result.append(
            Snapshot(
                identity,
                title,
                cover,
                dependencies,
                media,
                section_codes(metadata),
                data.revision,
                bool(complete),
                baseline is not None,
                bool(baseline)
                and canonical.changed(
                    json.loads(baseline), nested(data.nodes, metadata), _exclusions(db, dest)
                ),
                additional_media(data.nodes, metadata),
            )
        )
    return tuple(result)


def execute(db: sqlite3.Connection, command: MeetingCommand) -> MeetingResult:
    with db:
        db.execute("BEGIN" if command.action == "read" else "BEGIN IMMEDIATE")
        key = command.key
        if command.action == "catalog" and command.oldest:
            db.execute(
                """DELETE FROM media_trees WHERE (profile_id,context) IN
                (SELECT profile_id,context FROM meetings WHERE day<?)""",
                (command.oldest.isoformat(),),
            )
        elif command.action == "publish":
            assert key and command.edition
            _publish(db, command.profile, key, command.edition)
        elif command.action == "baseline":
            assert key and command.edition
            dest = command.profile, key.context
            if not _baseline(db, dest):
                _save_baseline(db, dest, command.edition.nodes, [])
        elif command.action == "cover":
            assert key and command.cover
            update = command.cover
            # Never apply a late repair to a newer edition or rewrite operator edits.
            db.execute(
                """UPDATE meetings SET cover=?, dependencies=json_set(dependencies,'$[0].cover_member',?)
                   WHERE profile_id=? AND context=? AND complete=1 AND json_extract(dependencies,'$[0].checksum')=?""",
                (update.uri, update.member, command.profile, key.context, update.checksum),
            )
        elif command.action in ("resolve", "bind"):
            assert key
            _resolve(db, (command.profile, key.context), command.patches)
        return MeetingResult(command, _snapshots(db, command.profile, key))
