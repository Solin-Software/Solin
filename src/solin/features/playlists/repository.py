"""Catalog edits share the storage lane and transaction with their tree."""

import sqlite3
from dataclasses import dataclass
from unicodedata import normalize
from uuid import uuid4

from ..media_tree.domain import Node, named
from ..media_tree.repository import TreeCommand, in_transaction


@dataclass(frozen=True)
class Entry:
    context: str
    name: str
    temporary: bool
    count: int
    cover: Node | None
    revision: int


@dataclass(frozen=True, slots=True)
class CatalogCommand:
    profile: str
    action: str = "list"
    context: str = ""
    name: str = ""
    nodes: tuple[Node, ...] = ()
    temporary: bool = False
    revision: int = 0
    imports: tuple[tuple[str, tuple[Node, ...]], ...] = ()


@dataclass(frozen=True, slots=True)
class CatalogResult:
    command: CatalogCommand
    entries: tuple[Entry, ...] = ()
    context: str = ""
    error: str = ""


def name_key(name: str) -> str:
    return normalize("NFKC", named(name)).casefold()


def create(
    db: sqlite3.Connection, profile: str, name: str, nodes: tuple[Node, ...], temporary: bool = False
) -> str:
    context = "playlist:" + str(uuid4())
    in_transaction(db, TreeCommand(profile, context, nodes=nodes))
    db.execute(
        "INSERT INTO playlists VALUES(?,?,?,?,?)",
        (profile, context, named(name), context if temporary else name_key(name), temporary),
    )
    return context


def import_playlists(
    db: sqlite3.Connection, profile: str, records: tuple[tuple[str, tuple[Node, ...]], ...]
) -> str:
    context = ""
    # Resolve collisions under the write lock, including edits made during staging.
    taken = {key for (key,) in db.execute("SELECT name_key FROM playlists WHERE profile_id=?", (profile,))}
    for base, nodes in records:
        name = base
        number = 2
        while (key := name_key(name)) in taken:
            suffix = f" ({number})"
            name = base[: 255 - len(suffix)] + suffix
            number += 1
        context = create(db, profile, name, nodes)
        taken.add(key)
    return context


def catalog(db: sqlite3.Connection, profile: str) -> tuple[Entry, ...]:
    rows = db.execute(
        """SELECT p.context,p.name,p.temporary,t.revision,
        (SELECT count(*) FROM media_nodes n WHERE n.profile_id=p.profile_id AND n.context=p.context AND n.kind='media')
        FROM playlists p JOIN media_trees t USING(profile_id,context) WHERE p.profile_id=? ORDER BY p.rowid""",
        (profile,),
    )
    result = []
    for context, name, temp, revision, count in rows:
        # Walk only the leading groups, stopping at the first occurrence.
        row = db.execute(
            """WITH RECURSIVE head(id,kind,path,title,media_type,artwork) AS (
        SELECT id,kind,path,title,media_type,artwork FROM media_nodes WHERE profile_id=? AND context=? AND previous_id IS NULL
        UNION ALL
        SELECT n.id,n.kind,n.path,n.title,n.media_type,n.artwork FROM media_nodes n JOIN head h ON n.previous_id=h.id
        WHERE n.profile_id=? AND n.context=? AND h.kind!='media')
        SELECT id,title,path,media_type,artwork FROM head WHERE kind='media' LIMIT 1""",
            (profile, context, profile, context),
        ).fetchone()
        cover = Node(row[0], "media", row[1], path=row[2], media_type=row[3], artwork=row[4]) if row else None
        result.append(Entry(context, name, bool(temp), count, cover, revision))
    return tuple(result)


def execute(db: sqlite3.Connection, command: CatalogCommand) -> CatalogResult:
    profile, action, key = command.profile, command.action, command.context
    with db:
        db.execute("BEGIN" if action == "list" else "BEGIN IMMEDIATE")
        if action in ("rename", "remove", "save"):
            row = db.execute(
                "SELECT revision FROM playlists JOIN media_trees USING(profile_id,context) WHERE profile_id=? AND context=?",
                (profile, key),
            ).fetchone()
            if not row or command.revision != row[0]:
                return CatalogResult(command, error="conflict")
        if (
            action in ("create", "rename", "save")
            and not command.temporary
            and db.execute(
                "SELECT 1 FROM playlists WHERE profile_id=? AND name_key=? AND context<>?",
                (profile, name_key(command.name), key),
            ).fetchone()
        ):
            return CatalogResult(command, error="duplicate")
        if action == "import":
            key = import_playlists(db, profile, command.imports)
        elif action == "create":
            key = create(db, profile, command.name, command.nodes, command.temporary)
        elif action in ("rename", "save"):
            db.execute(
                "UPDATE playlists SET name=?,name_key=?,temporary=0 WHERE profile_id=? AND context=?",
                (named(command.name), name_key(command.name), profile, key),
            )
        elif action == "remove":
            db.execute("DELETE FROM media_trees WHERE profile_id=? AND context=?", (profile, key))
        elif action == "start":
            db.execute(
                "DELETE FROM media_trees WHERE profile_id=? AND context IN (SELECT context FROM playlists WHERE profile_id=? AND temporary=1)",
                (profile, profile),
            )
        elif action != "list":
            raise ValueError("Unknown playlist operation")
        return CatalogResult(command, catalog(db, profile), key)
