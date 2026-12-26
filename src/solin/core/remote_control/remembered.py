"""Installation-local records for opted-in remote control sessions."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Final

REMEMBERED_TTL_SECONDS: Final = 30 * 24 * 60 * 60


class SessionStorageError(RuntimeError):
    """The requested change to remembered sessions was not committed."""


@dataclass(slots=True)
class SessionRecord:
    management_id: str
    principal: str
    browser: str
    platform: str
    client_mode: str
    remote_address: str
    created_at_utc: float
    last_activity_at_utc: float
    origin: str


class RememberedSessions:
    """Short worker-owned transactions. Never rewrite the store from a cached snapshot."""

    def __init__(self, directory: Path, profile_id: str, scope: str) -> None:
        self._path = directory / "remote-sessions.sqlite3"
        self._owner = (profile_id, scope)

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        try:
            self._path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with closing(sqlite3.connect(self._path)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("""
                    CREATE TABLE IF NOT EXISTS sessions (
                        profile TEXT NOT NULL, scope TEXT NOT NULL, verifier BLOB NOT NULL,
                        digest BLOB NOT NULL CHECK(length(digest) = 32),
                        management_id TEXT NOT NULL, principal TEXT NOT NULL,
                        browser TEXT NOT NULL, platform TEXT NOT NULL,
                        client_mode TEXT NOT NULL, remote_address TEXT NOT NULL,
                        created REAL NOT NULL, activity REAL NOT NULL, origin TEXT NOT NULL,
                        PRIMARY KEY(profile, scope, digest),
                        UNIQUE(profile, scope, management_id)
                    ) STRICT
                """)
                yield db
        except (OSError, sqlite3.Error) as error:
            raise SessionStorageError("Could not access remote sessions") from error

    def load(self, verifier: bytes, now: float) -> dict[bytes, SessionRecord]:
        with self._transaction() as db:
            db.execute(
                """DELETE FROM sessions WHERE profile=? AND scope=? AND
                   (verifier<>? OR created<=? OR created>? OR activity<created OR activity>?)""",
                (*self._owner, verifier, now - REMEMBERED_TTL_SECONDS, now, now),
            )
            rows = db.execute(
                """SELECT digest, management_id, principal, browser, platform, client_mode,
                          remote_address, created, activity, origin
                   FROM sessions WHERE profile=? AND scope=? AND verifier=?""",
                (*self._owner, verifier),
            )
            return {digest: SessionRecord(*values) for digest, *values in rows}

    def replace(
        self,
        old: bytes | None,
        digest: bytes,
        verifier: bytes,
        record: SessionRecord,
        limit: int,
    ) -> None:
        with self._transaction() as db:
            if old is not None:
                db.execute(
                    "DELETE FROM sessions WHERE profile=? AND scope=? AND digest=?",
                    (*self._owner, old),
                )
            db.execute(
                "DELETE FROM sessions WHERE profile=? AND scope=? AND created<=?",
                (*self._owner, record.created_at_utc - REMEMBERED_TTL_SECONDS),
            )
            count = db.execute(
                "SELECT count(*) FROM sessions WHERE profile=? AND scope=?", self._owner
            ).fetchone()[0]
            if count >= limit:
                raise SessionStorageError("Remembered session limit reached")
            db.execute(
                """INSERT INTO sessions
                   (profile, scope, verifier, digest, management_id, principal, browser, platform,
                    client_mode, remote_address, created, activity, origin)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    *self._owner,
                    verifier,
                    digest,
                    record.management_id,
                    record.principal,
                    record.browser,
                    record.platform,
                    record.client_mode,
                    record.remote_address,
                    record.created_at_utc,
                    record.last_activity_at_utc,
                    record.origin,
                ),
            )

    def delete(self, digest: bytes) -> None:
        with self._transaction() as db:
            db.execute(
                "DELETE FROM sessions WHERE profile=? AND scope=? AND digest=?", (*self._owner, digest)
            )

    def clear(self, origins: set[str] | None, expired: set[bytes]) -> None:
        with self._transaction() as db:
            if origins is None:
                db.execute("DELETE FROM sessions WHERE profile=? AND scope=?", self._owner)
            else:
                db.executemany(
                    "DELETE FROM sessions WHERE profile=? AND scope=? AND origin=?",
                    ((*self._owner, origin) for origin in origins),
                )
                db.executemany(
                    "DELETE FROM sessions WHERE profile=? AND scope=? AND digest=?",
                    ((*self._owner, digest) for digest in expired),
                )

    def update_activity(self, activity: dict[bytes, float]) -> None:
        if activity:
            with self._transaction() as db:
                db.executemany(
                    """UPDATE sessions SET activity=max(activity, ?)
                       WHERE profile=? AND scope=? AND digest=?""",
                    ((timestamp, *self._owner, digest) for digest, timestamp in activity.items()),
                )
