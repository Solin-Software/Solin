# pyright: strict
"""Local replica metadata and durable v1 envelopes. Connections never escape a call."""

import os
import sqlite3
from collections.abc import Generator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from uuid import uuid4

_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS linked_sync_bindings (
    namespace TEXT NOT NULL, folder TEXT NOT NULL, storage_id TEXT NOT NULL,
    provisional_id TEXT NOT NULL, document_id TEXT,
    PRIMARY KEY(namespace, folder)
) STRICT;
CREATE TABLE IF NOT EXISTS linked_sync_retired (
    namespace TEXT NOT NULL, folder TEXT NOT NULL, document_id TEXT NOT NULL,
    PRIMARY KEY(namespace, folder, document_id),
    FOREIGN KEY(namespace, folder) REFERENCES linked_sync_bindings ON DELETE CASCADE
) STRICT;
CREATE TABLE IF NOT EXISTS linked_sync_descriptors (
    storage_id TEXT NOT NULL, document_id TEXT NOT NULL, envelope BLOB NOT NULL,
    PRIMARY KEY(storage_id, document_id)
) STRICT;
CREATE TABLE IF NOT EXISTS linked_sync_operations (
    namespace TEXT NOT NULL, generation TEXT NOT NULL, operation_id TEXT NOT NULL,
    envelope BLOB NOT NULL, pending INTEGER NOT NULL CHECK (pending IN (0,1)),
    PRIMARY KEY(namespace, generation, operation_id)
) STRICT;
CREATE INDEX IF NOT EXISTS linked_sync_outbox ON linked_sync_operations(namespace, generation)
    WHERE pending=1;
CREATE TABLE IF NOT EXISTS linked_sync_aliases (
    namespace TEXT NOT NULL, document_id TEXT NOT NULL, provisional TEXT NOT NULL,
    operation_id TEXT NOT NULL, PRIMARY KEY(namespace, document_id, provisional),
    FOREIGN KEY(namespace, document_id, operation_id)
        REFERENCES linked_sync_operations(namespace, generation, operation_id)
) STRICT;
COMMIT;
"""


class BindingChanged(ValueError):
    """Another local writer changed the generation during an operation."""


@dataclass(frozen=True, slots=True)
class Binding:
    namespace: str
    folder: str
    storage_id: str = field(default_factory=lambda: uuid4().hex)
    provisional_id: str = field(default_factory=lambda: uuid4().hex)
    document_id: str | None = None
    retired: frozenset[str] = frozenset()

    @property
    def key(self) -> tuple[str, str]:
        return self.namespace, self.folder

    @property
    def scope(self) -> tuple[str, str]:
        return self.namespace, self.document_id or self.provisional_id

    def retire(self, known: set[str]) -> "Binding":
        if self.document_id:
            known = known | {self.document_id}
        return replace(self, provisional_id=uuid4().hex, document_id=None, retired=self.retired | known)


@dataclass(frozen=True)
class Adoption:
    aliases: dict[str, str]
    envelopes: dict[str, bytes]


def _binding(db: sqlite3.Connection, key: tuple[str, str]) -> Binding | None:
    row = db.execute(
        "SELECT storage_id,provisional_id,document_id FROM linked_sync_bindings WHERE namespace=? AND folder=?",
        key,
    ).fetchone()
    if row is None:
        return None
    retired = frozenset(
        item[0]
        for item in db.execute(
            "SELECT document_id FROM linked_sync_retired WHERE namespace=? AND folder=?", key
        )
    )
    return Binding(*key, row[0], row[1], row[2], retired)


def _save(db: sqlite3.Connection, binding: Binding) -> None:
    db.execute(
        """INSERT INTO linked_sync_bindings VALUES(?,?,?,?,?)
           ON CONFLICT(namespace,folder) DO UPDATE SET
             storage_id=excluded.storage_id,
             provisional_id=excluded.provisional_id,
             document_id=excluded.document_id""",
        (*binding.key, binding.storage_id, binding.provisional_id, binding.document_id),
    )
    db.execute("DELETE FROM linked_sync_retired WHERE namespace=? AND folder=?", binding.key)
    db.executemany(
        "INSERT INTO linked_sync_retired VALUES (?,?,?)", ((*binding.key, key) for key in binding.retired)
    )


def _insert(db: sqlite3.Connection, binding: Binding, envelopes: Mapping[str, bytes], pending: bool) -> None:
    db.executemany(
        """INSERT INTO linked_sync_operations VALUES (?,?,?,?,?)
        ON CONFLICT(namespace,generation,operation_id) DO NOTHING""",
        ((*binding.scope, key, value, pending) for key, value in envelopes.items()),
    )


class ReplicaStore:
    def __init__(self, database: Path, namespace: str):
        self.database = database
        self.namespace = namespace
        database.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.executescript(_SCHEMA)

    @contextmanager
    def _connect(self, *, write: bool = False) -> Generator[sqlite3.Connection]:
        try:
            with closing(sqlite3.connect(self.database)) as db, db:
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db
        except sqlite3.Error as exc:
            raise OSError(f"Linked journal database unavailable: {exc}") from exc

    def binding(self, folder: Path) -> Binding:
        key = self.namespace, os.path.normcase(str(folder))
        with self._connect() as db:
            current = _binding(db, key)
        if current is not None:
            return current
        with self._connect(write=True) as db:
            current = _binding(db, key)
            if current is None:
                current = Binding(*key)
                _save(db, current)
            return current

    @staticmethod
    def _check(db: sqlite3.Connection, expected: Binding) -> None:
        if _binding(db, expected.key) != expected:
            raise BindingChanged("The linked document was replaced during the operation")

    def descriptors(self, binding: Binding) -> dict[str, bytes]:
        with self._connect() as db:
            return dict(
                db.execute(
                    "SELECT document_id,envelope FROM linked_sync_descriptors WHERE storage_id=?",
                    (binding.storage_id,),
                )
            )

    def select(
        self,
        previous: Binding,
        current: Binding,
        descriptors: Mapping[str, bytes],
        adoption: Adoption | None = None,
    ) -> None:
        with self._connect(write=True) as db:
            self._check(db, previous)
            if adoption is not None:
                count = db.execute(
                    "SELECT count(*) FROM linked_sync_operations WHERE namespace=? AND generation=?",
                    previous.scope,
                ).fetchone()[0]
                if count != len(adoption.aliases):
                    raise BindingChanged("Provisional history changed during adoption")
                _insert(db, current, adoption.envelopes, True)
                db.executemany(
                    "INSERT INTO linked_sync_aliases VALUES (?,?,?,?) ON CONFLICT DO NOTHING",
                    ((*current.scope, old, new) for old, new in adoption.aliases.items()),
                )
            db.executemany(
                "INSERT INTO linked_sync_descriptors VALUES (?,?,?)",
                ((current.storage_id, key, value) for key, value in descriptors.items()),
            )
            _save(db, current)

    @contextmanager
    def moving(self, source: Binding, destination: Path, known: set[str]) -> Generator[Binding]:
        target = replace(source, folder=os.path.normcase(str(destination)))
        if source.key == target.key:
            yield source
            return
        # The old path retains tombstones, but must never see future
        # descriptors from the moved folder (or vice versa).
        retired = replace(source.retire(known), storage_id=uuid4().hex)
        with self._connect(write=True) as db:
            self._check(db, source)
            existing = _binding(db, target.key)
            if existing:
                occupied = db.execute(
                    "SELECT 1 FROM linked_sync_operations WHERE namespace=? AND generation=? LIMIT 1",
                    existing.scope,
                ).fetchone()
                if existing.document_id or occupied:
                    raise BindingChanged("The destination already has a different local document binding")
                # Moving back onto a vacated path must keep its unrelated
                # tombstones without retiring the current document.
                target = replace(target, retired=target.retired | (existing.retired - known))
            _save(db, target)
            _save(db, retired)
        try:
            yield target
        except BaseException:
            with self._connect(write=True) as db:
                self._check(db, target)
                self._check(db, retired)
                _save(db, source)
                if existing:
                    _save(db, existing)
                else:
                    db.execute("DELETE FROM linked_sync_bindings WHERE namespace=? AND folder=?", target.key)
            raise

    def aliases(self, binding: Binding) -> dict[str, str]:
        with self._connect() as db:
            return dict(
                db.execute(
                    "SELECT provisional,operation_id FROM linked_sync_aliases WHERE namespace=? AND document_id=?",
                    binding.scope,
                )
            )

    def history(self, binding: Binding, *, pending: bool = False) -> dict[str, bytes]:
        query = "SELECT operation_id,envelope FROM linked_sync_operations WHERE namespace=? AND generation=?"
        if pending:
            query += " AND pending=1"
        with self._connect() as db:
            self._check(db, binding)
            return dict(db.execute(query, binding.scope))

    def append(self, binding: Binding, envelopes: Mapping[str, bytes], *, pending: bool) -> None:
        if envelopes:
            with self._connect(write=True) as db:
                self._check(db, binding)
                _insert(db, binding, envelopes, pending)

    def confirm(self, binding: Binding, ids: list[str]) -> None:
        if ids:
            with self._connect(write=True) as db:
                self._check(db, binding)
                db.executemany(
                    """UPDATE linked_sync_operations SET pending=0
                        WHERE namespace=? AND generation=? AND operation_id=?""",
                    ((*binding.scope, key) for key in ids),
                )

    def pending_count(self, binding: Binding) -> int:
        with self._connect() as db:
            return db.execute(
                "SELECT count(*) FROM linked_sync_operations WHERE namespace=? AND generation=? AND pending=1",
                binding.scope,
            ).fetchone()[0]
