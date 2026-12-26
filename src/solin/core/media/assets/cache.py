"""Profile-local thumbnail files published through a worker-only SQLite index."""

import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager, suppress
from hashlib import sha256
from pathlib import Path
from stat import S_ISREG
from threading import Lock
from uuid import uuid4

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QImage, QImageWriter

_KEY = re.compile(r"[0-9a-fA-F]{64}")
_FILE = re.compile(r"thumb-[0-9a-f]{32}\.png")
_ERRORS = (OSError, sqlite3.Error, ValueError)


def _encode(image: QImage) -> bytes:
    buffer = QBuffer()
    if not buffer.open(QIODevice.OpenModeFlag.WriteOnly) or not QImageWriter(buffer, b"PNG").write(image):
        return b""
    return bytes(buffer.data().data())


class DiskCache:
    """Keep the last successful revision per key within an encoded-byte LRU budget."""

    def __init__(self, root: Path, *, limit: int = 512 * 1024 * 1024) -> None:
        self._root = root
        self._index = root / "index.sqlite3"
        self._limit = limit
        self._lock = Lock()
        self._reconciled = False

    def get(self, key: str, revision: str | None) -> QImage | None:
        """Only a missing source (revision=None) may use an older revision."""
        if self._limit <= 0 or not isinstance(key, str) or not _KEY.fullmatch(key):
            return None
        key = key.lower()
        try:
            with self._lock, self._transaction(create=False) as (db, retired):
                row = db.execute(
                    "SELECT revision, filename, size, digest FROM entries WHERE key = ?", (key,)
                ).fetchone()
                if row is None or (revision is not None and row[0] != revision):
                    return None
                _, filename, size, digest = row
                data = self._read(filename, size)
                if not data or sha256(data).digest() != digest:
                    db.execute("DELETE FROM entries WHERE key = ?", (key,))
                    db.execute("UPDATE usage SET size = size - ?", (size,))
                    retired.append(filename)
                    return None
                db.execute(
                    "UPDATE entries SET accessed = (SELECT max(accessed) + 1 FROM entries) WHERE key = ?",
                    (key,),
                )
            image = QImage.fromData(data)
            return None if image.isNull() else image
        except _ERRORS:
            return None

    def put(self, key: str, revision: str, image: QImage) -> None:
        if self._limit <= 0 or not isinstance(key, str) or not _KEY.fullmatch(key) or image.isNull():
            return
        key = key.lower()
        pending = None
        try:
            data = _encode(image)
            if not data or len(data) > self._limit:
                return
            digest = sha256(data).digest()
            self._root.mkdir(parents=True, exist_ok=True)
            with self._lock, self._transaction(create=True) as (db, retired):
                # A fresh file is invisible to readers until the index commit.
                # Never overwrite bytes still referenced by the previous revision.
                filename = f"thumb-{uuid4().hex}.png"
                with (self._root / filename).open("xb") as stream:
                    pending = filename
                    stream.write(data)
                previous = db.execute("SELECT filename, size FROM entries WHERE key = ?", (key,)).fetchone()
                if previous:
                    retired.append(previous[0])
                db.execute(
                    "INSERT OR REPLACE INTO entries (key, revision, filename, size, digest) VALUES (?,?,?,?,?)",
                    (key, revision, filename, len(data), digest),
                )
                self._trim(db, retired, len(data) - (previous[1] if previous else 0))
        except _ERRORS:
            if pending:
                self._discard(pending)

    def _read(self, filename: str, size: int) -> bytes:
        if not isinstance(filename, str) or not _FILE.fullmatch(filename):
            return b""
        if not isinstance(size, int) or not 0 < size <= self._limit:
            return b""
        path = self._root / filename
        try:
            info = path.lstat()
        except FileNotFoundError:
            return b""
        if not S_ISREG(info.st_mode) or info.st_size != size:
            return b""
        with path.open("rb") as stream:
            data = stream.read(size + 1)
        return data if len(data) == size else b""

    @contextmanager
    def _transaction(self, *, create: bool) -> Iterator[tuple[sqlite3.Connection, list[str]]]:
        # The worker lock avoids SQLite busy retries. BEGIN IMMEDIATE also
        # serializes file access with index changes across cache instances.
        # Codecs run outside the transaction. No connection survives the call.
        retired: list[str] = []
        try:
            mode = self._index.lstat().st_mode
        except FileNotFoundError:
            self._reconciled = False
            if not create:
                raise
        else:
            if not S_ISREG(mode):
                raise OSError("Invalid thumbnail index")
        with closing(sqlite3.connect(self._index, timeout=0.5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not self._reconciled:
                self._prepare(db)
                self._trim(db, retired, 0)
            yield db, retired
        self._reconciled = True
        for filename in retired:
            self._discard(filename)

    def _prepare(self, db: sqlite3.Connection) -> None:
        db.execute("""
            CREATE TABLE IF NOT EXISTS entries (
                accessed INTEGER PRIMARY KEY,
                key TEXT UNIQUE NOT NULL,
                revision TEXT NOT NULL,
                filename TEXT NOT NULL,
                size INTEGER NOT NULL CHECK (size > 0),
                digest BLOB NOT NULL
            ) STRICT
        """)
        db.execute("CREATE TABLE IF NOT EXISTS usage (size INTEGER NOT NULL CHECK (size >= 0)) STRICT")
        db.execute("DELETE FROM usage")
        db.execute("INSERT INTO usage SELECT coalesce(sum(size), 0) FROM entries")
        # A crash can leave unpublished files or interrupt post-commit cleanup.
        live = {row[0] for row in db.execute("SELECT filename FROM entries")}
        for path in self._root.iterdir():
            if path.name not in live and _FILE.fullmatch(path.name):
                self._discard(path.name)

    def _trim(self, db: sqlite3.Connection, retired: list[str], delta: int) -> None:
        usage = db.execute("SELECT size FROM usage").fetchone()
        if not usage:
            raise sqlite3.DatabaseError("Missing cache usage")
        total = usage[0] + delta
        while total > self._limit:
            victim = db.execute(
                "DELETE FROM entries WHERE accessed = (SELECT min(accessed) FROM entries) RETURNING filename, size"
            ).fetchone()
            if not victim:
                raise sqlite3.DatabaseError("Invalid cache usage")
            filename, size = victim
            retired.append(filename)
            total -= size
        db.execute("UPDATE usage SET size = ?", (total,))

    def _discard(self, filename: str) -> None:
        # Never trust paths from a damaged index, including during eviction.
        if isinstance(filename, str) and _FILE.fullmatch(filename):
            with suppress(OSError):
                (self._root / filename).unlink(missing_ok=True)
