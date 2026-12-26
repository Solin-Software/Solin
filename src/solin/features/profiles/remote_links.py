"""Durable profile ownership of public addresses, scoped to their issuing hub."""

import secrets
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Link:
    code: str = field(repr=False)
    secret: str = field(repr=False)
    retiring: bool = False


class RemoteLinks:
    """Run on the host worker. Never hold a transaction across a network operation."""

    def __init__(self, database: Path, profile_id: str):
        self._database = database
        self._profile = profile_id

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self._database.absolute().as_uri() + "?mode=rw", uri=True)
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def acquire(self, hub: str, *, rotate: bool = False) -> Link:
        with closing(self._connect()) as db, db:
            if rotate:
                db.execute(
                    "UPDATE remote_links SET retiring=1 WHERE profile_id=? AND hub=?", (self._profile, hub)
                )
            row = db.execute(
                "SELECT code,secret,retiring FROM remote_links WHERE profile_id=? AND hub=?",
                (self._profile, hub),
            ).fetchone()
            if row:
                return Link(row[0], row[1], bool(row[2]))
            return self._insert(db, hub)

    def replace(self, hub: str, old: Link) -> Link:
        with closing(self._connect()) as db, db:
            if not db.execute(
                "DELETE FROM remote_links WHERE profile_id=? AND hub=? AND code=? AND retiring=?",
                (self._profile, hub, old.code, old.retiring),
            ).rowcount:
                raise ValueError("The public link changed in another session")
            return self._insert(db, hub)

    def _insert(self, db: sqlite3.Connection, hub: str) -> Link:
        link = Link(secrets.token_hex(16), secrets.token_hex(32))
        db.execute(
            "INSERT INTO remote_links (profile_id,hub,code,secret) VALUES (?,?,?,?)",
            (self._profile, hub, link.code, link.secret),
        )
        return link
