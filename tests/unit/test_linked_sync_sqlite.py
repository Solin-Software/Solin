# pyright: strict
"""SQLite durability, cache validation, and the transport boundary."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from solin.core.linked_sync.journal import JournalCorrupt, JournalReplica


def test_warm_cache_reuses_only_identical_envelopes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "cloud"
    folder.mkdir()
    database = tmp_path / "solin.sqlite3"
    replica = JournalReplica(folder, "meeting", database=database)
    other = JournalReplica(folder, "meeting", database=database)
    initial = replica.read({"photo": {"title": "original", "list": [{"value": "kept"}]}})
    loads = json.loads
    decoded: list[bytes] = []

    def track(payload: bytes) -> object:
        if b'"dependencies"' in payload:
            decoded.append(payload)
        return loads(payload)

    monkeypatch.setattr(json, "loads", track)
    detached = replica.read()
    detached.entities["photo"]["list"][0]["value"] = "mutated"
    assert replica.read_local() == initial
    assert not decoded
    staged = other.stage(initial, {"photo": {"title": "updated"}})
    decoded.clear()
    assert replica.read_local() == staged
    assert len(decoded) == 1
    assert replica.read_local() == staged
    assert len(decoded) == 1

    with closing(sqlite3.connect(database)) as db, db:
        key = initial.operation_ids[0]
        payload: bytes = db.execute(
            "SELECT envelope FROM linked_sync_operations WHERE operation_id=?", (key,)
        ).fetchone()[0]
        db.execute(
            "UPDATE linked_sync_operations SET envelope=? WHERE operation_id=?",
            (payload.replace(b"original", b"tampered"), key),
        )
    with pytest.raises(JournalCorrupt):
        replica.read_local()
    with pytest.raises(JournalCorrupt):
        replica.read()


def test_failed_adoption_rolls_back_aliases_operations_and_selection(tmp_path: Path) -> None:
    folder = tmp_path / "cloud"
    folder.mkdir()
    database = tmp_path / "local" / "solin.sqlite3"
    replica = JournalReplica(folder, "playlist", database=database)
    first = replica.stage(replica.read(), {"x": {"value": 1}})
    latest = replica.stage(first, {"x": {"value": 2}})
    with closing(sqlite3.connect(database)) as db:
        db.executescript("""CREATE TRIGGER interrupt BEFORE INSERT ON linked_sync_aliases
                            BEGIN SELECT RAISE(ABORT, 'simulated failure'); END;""")
        with pytest.raises(OSError, match="simulated failure"):
            replica.initialize_document()
        assert db.execute("SELECT count(*) FROM linked_sync_operations").fetchone() == (2,)
        assert db.execute("SELECT count(*) FROM linked_sync_descriptors").fetchone() == (0,)
        db.execute("DROP TRIGGER interrupt")
    assert not (folder / ".solin_sync").exists()
    restarted = JournalReplica(folder, "playlist", database=database)
    assert restarted.read_local() == latest
    restarted.initialize_document()
    reopened = JournalReplica(folder, "playlist", database=database)
    updated = reopened.stage(latest, {"x": {"value": 3}})
    assert reopened.read() == updated
    assert len(updated.operation_ids) == 3
    assert not list(database.parent.rglob("*.json"))


def test_cloud_callbacks_can_write_to_same_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "cloud"
    folder.mkdir()
    database = tmp_path / "solin.sqlite3"
    with closing(sqlite3.connect(database)) as db:
        db.executescript("PRAGMA user_version=25; CREATE TABLE independent (label TEXT);")
    JournalReplica(folder, "playlist", database=database).read({"x": {"label": "source"}})
    original = Path.read_bytes

    def write(label: str) -> None:
        with closing(sqlite3.connect(database, timeout=0)) as db, db:
            db.execute("INSERT INTO independent VALUES (?)", (label,))

    def read_bytes(path: Path) -> bytes:
        if path.is_relative_to(folder):
            write(path.parent.name)
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    replica = JournalReplica(
        folder, "playlist", database=database, publication_guard=lambda _: write("guard")
    )
    replica.commit(replica.read(), {"y": {"label": "updated"}})
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (25,)
        assert {row[0] for row in db.execute("SELECT label FROM independent")} == {
            "documents",
            "operations",
            "guard",
        }


def test_failed_stage_cannot_be_published_or_acknowledged(tmp_path: Path) -> None:
    folder = tmp_path / "cloud"
    folder.mkdir()
    database = tmp_path / "solin.sqlite3"
    replica = JournalReplica(folder, "playlist", database=database)
    baseline = replica.read({"photo": {"title": "baseline"}})
    with closing(sqlite3.connect(database)) as db:
        db.executescript("""CREATE TRIGGER refuse BEFORE INSERT ON linked_sync_operations
                            BEGIN SELECT RAISE(ABORT, 'disk error'); END;""")
    with pytest.raises(OSError, match="disk error"):
        replica.stage(baseline, {})
    assert replica.pending_count == 0
    assert replica.read() == baseline


def test_staged_values_cannot_mutate_cached_envelopes(tmp_path: Path) -> None:
    folder = tmp_path / "cloud"
    folder.mkdir()
    replica = JournalReplica(folder, "playlist", database=tmp_path / "db")
    replica.initialize_document()
    staged = replica.stage(replica.read(), {"x": {"tags": ["kept"]}})
    staged.entities["x"]["tags"].append("mutated")
    assert replica.read_local().entities == {"x": {"tags": ["kept"]}}
    assert replica.read().entities == {"x": {"tags": ["kept"]}}
