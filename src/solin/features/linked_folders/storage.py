"""Local linked document projections. Never perform folder I/O under a SQLite lock."""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from ..media_tree.domain import Node
from ..media_tree.repository import TreeCommand, in_transaction
from ..meetings import storage as meetings
from ..playlists.repository import Entry


def create_tables(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE linked_documents (
        profile_id TEXT NOT NULL, context TEXT NOT NULL, folder TEXT NOT NULL,
        generation TEXT NOT NULL DEFAULT '', shared INTEGER NOT NULL DEFAULT 0,
        base TEXT NOT NULL DEFAULT '{}', sources TEXT NOT NULL DEFAULT '{}',
        dirty INTEGER NOT NULL DEFAULT 0, restore INTEGER NOT NULL DEFAULT 0,
        removing INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(profile_id,context),
        FOREIGN KEY(profile_id,context) REFERENCES media_trees(profile_id,context) ON DELETE CASCADE
    ) STRICT""")
    db.execute("CREATE INDEX linked_paths ON linked_documents(profile_id,folder)")


@contextmanager
def connect(database: Path) -> Iterator[sqlite3.Connection]:
    db = sqlite3.connect(database, isolation_level=None)
    try:
        db.execute("PRAGMA foreign_keys=ON")
        yield db
    finally:
        db.close()


@dataclass(slots=True)
class Document:
    profile: str
    context: str
    folder: Path
    revision: int
    nodes: tuple[Node, ...]
    generation: str = ""
    shared: bool = False
    base: dict = field(default_factory=dict)
    sources: dict = field(default_factory=dict)
    dirty: bool = False
    restore: bool = False
    removing: bool = False
    origins: dict[str, dict] = field(default_factory=dict)
    exclusions: set[str] = field(default_factory=set)
    issue: str = ""
    failed_sources: set[str] = field(default_factory=set)
    content_changed: bool = False

    @property
    def key(self) -> tuple[str, str]:
        return self.profile, self.context

    @property
    def meeting(self) -> bool:
        return self.context.startswith("meeting:")

    def entry(self) -> Entry:
        media = [n for n in self.nodes if n.kind == "media"]
        return Entry(
            self.context, self.folder.name, False, len(media), media[0] if media else None, self.revision
        )


class StaleDocument(Exception):
    """An edit won the race with background reconciliation. Re-read its causal base."""


def load(db: sqlite3.Connection, profile: str, folder: Path, context: str = "") -> Document:
    with db:
        if not context:
            row = db.execute(
                "SELECT context FROM linked_documents WHERE profile_id=? AND folder=? AND context LIKE 'linked:%'",
                (profile, str(folder)),
            ).fetchone()
            context = row[0] if row else "linked:" + uuid4().hex
        key = profile, context
        db.execute("BEGIN")
        tree = in_transaction(db, TreeCommand(*key))
        doc = Document(*key, folder, tree.revision, tree.nodes)
        row = db.execute(
            """SELECT folder,generation,shared,base,sources,dirty,restore,removing
            FROM linked_documents WHERE profile_id=? AND context=?""",
            key,
        ).fetchone()
        if row:
            if Path(row[0]) != folder:
                if row[5] or row[7]:
                    raise StaleDocument("Pending edits belong to another folder")
            else:
                doc.generation, doc.shared = row[1], bool(row[2])
                doc.base, doc.sources = json.loads(row[3]), json.loads(row[4])
                doc.dirty, doc.restore, doc.removing = map(bool, row[5:])
        if doc.meeting:
            edition = db.execute(
                "SELECT issue FROM meetings WHERE profile_id=? AND context=?", key
            ).fetchone()
            if not edition:
                raise StaleDocument("Meeting no longer available")
            doc.issue = edition[0]
            doc.origins, doc.exclusions = meetings.linked_metadata(db, key)
        return doc


def save(db: sqlite3.Connection, doc: Document) -> None:
    base = json.dumps(doc.base, ensure_ascii=False, separators=(",", ":"))
    sources = json.dumps(doc.sources, ensure_ascii=False, separators=(",", ":"))
    with db:
        db.execute("BEGIN IMMEDIATE")
        current = in_transaction(db, TreeCommand(*doc.key))
        if current.revision != doc.revision:
            raise StaleDocument
        metadata_changed = doc.meeting and meetings.linked_metadata(db, doc.key) != (
            doc.origins,
            doc.exclusions,
        )
        # The same path can identify new bytes. Invalidate pending edits and removal
        # confirmations even when no display field on the occurrence has changed.
        if not current.revision or current.nodes != doc.nodes or metadata_changed or doc.content_changed:
            result = in_transaction(db, TreeCommand(*doc.key, current.revision, doc.nodes))
            doc.revision = result.revision
            doc.content_changed = False
            if metadata_changed:
                meetings.replace_linked_metadata(db, doc.key, doc.origins, doc.exclusions)
        db.execute(
            """INSERT INTO linked_documents(profile_id,context,folder,generation,shared,base,sources,dirty,restore,removing)
            VALUES(?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(profile_id,context) DO UPDATE SET folder=excluded.folder,generation=excluded.generation,
            shared=excluded.shared,base=excluded.base,sources=excluded.sources,dirty=excluded.dirty,
            restore=excluded.restore,removing=excluded.removing""",
            (
                *doc.key,
                str(doc.folder),
                doc.generation,
                doc.shared,
                base,
                sources,
                doc.dirty,
                doc.restore,
                doc.removing,
            ),
        )


def edited(
    db: sqlite3.Connection,
    profile: str,
    context: str,
    *,
    restore: bool = False,
    removals: frozenset[str] = frozenset(),
) -> None:
    """The edited tree itself is the durable intent until the replica stages it."""
    if removals:
        row = db.execute(
            "SELECT folder,sources FROM linked_documents WHERE profile_id=? AND context=?", (profile, context)
        ).fetchone()
        if not row:
            raise StaleDocument
        records = json.loads(row[1])
        for value in removals:
            path = Path(value)
            if path.parent != Path(row[0]) or records.get(path.name, {}).get("kind") != "media":
                raise StaleDocument
            records[path.name]["remove"] = True
        db.execute(
            "UPDATE linked_documents SET sources=? WHERE profile_id=? AND context=?",
            (json.dumps(records), profile, context),
        )
    db.execute(
        """UPDATE linked_documents SET dirty=1,restore=max(restore,?)
        WHERE profile_id=? AND context=?""",
        (restore, profile, context),
    )


def forget(db: sqlite3.Connection, doc: Document) -> None:
    with db:
        db.execute("BEGIN IMMEDIATE")
        if doc.meeting:
            db.execute("DELETE FROM linked_documents WHERE profile_id=? AND context=?", doc.key)
        else:
            db.execute(
                "DELETE FROM media_trees WHERE profile_id=? AND context=? AND revision=?",
                (*doc.key, doc.revision),
            )
