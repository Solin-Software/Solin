# pyright: strict
"""Frozen legacy baselines and migration lifecycle with an isolated v1 replica."""

import json
from hashlib import sha256
from pathlib import Path

import pytest

from solin.core.linked_sync.activation import ActivationStore
from solin.core.linked_sync.discovery import AUXILIARY, REPEATABLE, RESOURCE
from solin.core.linked_sync.journal import JournalReplica, JournalSeedConflict
from solin.core.linked_sync.resources import automatic_occurrence_id
from solin.core.linked_sync.wire import Record
from solin.features.linked_folders.codec import decode_tree, encode_tree
from solin.features.linked_folders.migration import finish_migration, legacy_seed

_SUBJECT = {
    "tree_key": "mwb:2026-05-25:E:2026",
    "pub_type": "mwb",
    "meeting_tag": "MW",
    "monday": "2026-05-25",
}
_FILE = "_solin_manifest.json"


def _meeting(title: str = "Talk") -> bytes:
    return json.dumps(
        {
            "version": 1,
            "meeting_tree": {
                "schema_version": 3,
                **_SUBJECT,
                "canonical_reset_generation": 2,
                "deleted_source_keys": ["media:gone"],
                "hidden_canonical_media": {
                    "media:gone": {"id": "hidden", "type": "media", "media_ref": {"file_path": "x.png"}}
                },
                "nodes": [
                    {
                        "type": "section",
                        "id": "s",
                        "title": title,
                        "meeting_generated": True,
                        "children": [
                            {
                                "type": "media",
                                "id": "x",
                                "media_type": "video",
                                "media_ref": {"file_path": "clip.mp4"},
                            }
                        ],
                    }
                ],
                "linked_folder_files": {"clip.mp4": "x"},
                "meeting_folder_imports": {"clip.mp4": {"node_ids": ["x"]}},
            },
        },
        indent=1,
    ).encode()


def test_meeting_finishes_only_after_matching_publication(tmp_path: Path) -> None:
    database = tmp_path / "state.db"
    folder = tmp_path / "meeting"
    folder.mkdir()
    manifest = folder / _FILE
    manifest.write_bytes(_meeting())
    seed = legacy_seed(folder, "meeting", _SUBJECT, database)
    assert seed is not None
    assert seed["$meeting"]["linked_folder_files:clip.mp4"] == "x"
    assert seed["$meeting"]["folder_date"] is None
    assert seed["$canonical:2"]["deleted:media:gone"]
    assert seed["s"]["__sync_canonical_generation"] == 2 and seed["x"][RESOURCE] == "clip.mp4"
    finish_migration(folder, "meeting")
    assert manifest.exists()
    journal = JournalReplica(folder, "meeting", database=database)
    snap = journal.read(seed=seed)
    assert snap.document_id
    ActivationStore(folder, "meeting").publish(snap.document_id, _SUBJECT)
    manifest.write_bytes(_meeting("Other"))
    changed = legacy_seed(folder, "meeting", _SUBJECT, database)
    assert changed is not None
    with pytest.raises(JournalSeedConflict):
        journal.read_verified_seed(changed)
    finish_migration(folder, "meeting")
    assert manifest.read_bytes() == _meeting("Other")
    manifest.write_bytes(_meeting())
    finish_migration(folder, "meeting")
    finish_migration(folder, "meeting")
    assert not manifest.exists()
    assert legacy_seed(folder, "meeting", _SUBJECT, database) is None
    assert (
        folder / ".solin_sync" / "meeting" / "migration" / (sha256(_meeting()).hexdigest() + ".json")
    ).read_bytes() == _meeting()


def test_playlist_preserves_order_provenance_and_processed_sources(tmp_path: Path) -> None:
    folder = tmp_path / "playlist"
    folder.mkdir()
    database = tmp_path / "local" / "state.db"
    manifest = folder / _FILE
    raw = json.dumps(
        {
            "version": 1,
            "processed": {"source.pdf": {"outputs": ["slide.png"]}},
            "playlist": {
                "sections": [
                    {"id": "s", "position": 0, "name": "S"},
                    {"id": "sub", "parent_id": "s", "name": "Sub"},
                ],
                "markers": [{"id": "cue", "subsection_id": "sub", "position": 0, "text": "Cue"}],
                "items": [
                    {"title": "Talk", "type": "video", "url": "Talk.mp4", "section_id": "sub", "custom": 42},
                    {"id": "again", "title": "Encore", "type": "video", "url": "Talk.mp4"},
                ],
            },
        }
    ).encode()
    manifest.write_bytes(raw)
    seed = legacy_seed(folder, "playlist", {}, database)
    assert seed is not None
    key = automatic_occurrence_id("Talk.mp4")
    assert seed[key]["auto_title"] and seed[key][REPEATABLE] and seed[key]["custom"] == 42
    assert seed["s"]["media_type"] is None and "position" not in seed["s"]
    assert seed["$source:source.pdf"]["entry"]["outputs"] == ["slide.png"]
    assert seed["$migration:playlist"] == {AUXILIARY: True, "version": 1}
    view = decode_tree("playlist", folder, seed)
    assert [n.id for n in view.nodes] == ["s", "sub", "cue", key, "again"]
    assert encode_tree("playlist", folder, view, base=seed).entities == seed
    assert legacy_seed(folder, "playlist", {}, database) == seed
    finish_migration(folder, "playlist")
    assert manifest.read_bytes() == raw
    assert [p.read_bytes() for p in database.parent.rglob("*.json")] == [raw]
    assert not (folder / ".solin_sync").exists()


def test_frozen_bytes_and_unrelated_meeting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest = tmp_path / _FILE
    manifest.write_bytes(_meeting())
    database = tmp_path / "state.db"
    assert legacy_seed(tmp_path, "meeting", {"tree_key": "other"}, database) is None
    assert not (tmp_path / ".solin_sync").exists()
    read = Path.read_bytes

    def replace_after_read(path: Path) -> bytes:
        data = read(path)
        if path == manifest:
            manifest.write_bytes(_meeting("After"))
        return data

    monkeypatch.setattr(Path, "read_bytes", replace_after_read)
    seed = legacy_seed(tmp_path, "meeting", _SUBJECT, database)
    assert seed and seed["s"]["title"] == "Talk"
    assert read(manifest) == _meeting("After")
    assert [read(p) for p in tmp_path.glob(".solin_sync/meeting/migration/*.json")] == [_meeting()]


@pytest.mark.parametrize(
    "manifest",
    [
        {"version": 2, "playlist": {}},
        {"playlist": {"items": [{"url": "../x.mp4"}]}},
        {"playlist": {"items": [{"id": "a"}, {"id": "a"}]}},
        {"playlist": {"sections": [{"id": "s", "parent_id": "gone"}]}},
        {"playlist": {"items": {}}},
    ],
)
def test_invalid_baseline_never_becomes_empty(tmp_path: Path, manifest: Record) -> None:
    path = tmp_path / _FILE
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError):
        legacy_seed(tmp_path, "playlist", {}, tmp_path / "state.db")
    assert path.exists()


def test_legacy_slots_use_group_order_independently_of_media(tmp_path: Path) -> None:
    playlist = {
        "items": [{"id": "photo", "url": "a.jpg", "type": "image"}],
        "sections": [
            {"id": "a", "name": "A", "position": 0},
            {"id": "b", "name": "B", "position": 0, "slot_order": 0},
        ],
    }
    (tmp_path / _FILE).write_text(json.dumps({"playlist": playlist}))
    seed = legacy_seed(tmp_path, "playlist", {}, tmp_path / "state.db")
    assert seed
    assert [n.id for n in decode_tree("playlist", tmp_path, seed).nodes] == ["a", "b", "photo"]


def test_backup_conflict_fails_closed(tmp_path: Path) -> None:
    data = _meeting()
    manifest = tmp_path / _FILE
    manifest.write_bytes(data)
    backup = tmp_path / ".solin_sync" / "meeting" / "migration" / (sha256(data).hexdigest() + ".json")
    backup.parent.mkdir(parents=True)
    backup.write_bytes(b"interrupted")
    with pytest.raises(OSError):
        legacy_seed(tmp_path, "meeting", _SUBJECT, tmp_path / "state.db")
    assert manifest.read_bytes() == data and backup.read_bytes() == b"interrupted"


def test_missing_and_mismatched_manifests_do_not_activate_a_playlist(tmp_path: Path) -> None:
    database = tmp_path / "state.db"
    assert legacy_seed(tmp_path, "playlist", {}, database) is None
    (tmp_path / _FILE).write_bytes(_meeting())
    assert legacy_seed(tmp_path, "playlist", {}, database) is None
    assert not (tmp_path / ".solin_sync").exists()


def test_replacement_during_final_check_is_not_unlinked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = tmp_path / _FILE
    manifest.write_bytes(_meeting())
    database = tmp_path / "state.db"
    seed = legacy_seed(tmp_path, "meeting", _SUBJECT, database)
    journal = JournalReplica(tmp_path, "meeting", database=database)
    snapshot = journal.read(seed)
    assert snapshot.document_id
    ActivationStore(tmp_path, "meeting").publish(snapshot.document_id, _SUBJECT)
    read = Path.read_bytes

    def replace_after_operation(path: Path) -> bytes:
        data = read(path)
        if path == manifest and armed[0]:
            replacement = tmp_path / "replacement"
            replacement.write_bytes(_meeting("Replacement"))
            replacement.replace(manifest)
        if path.parent.name == "operations":
            armed[0] = True
        return data

    armed = [False]
    monkeypatch.setattr(Path, "read_bytes", replace_after_operation)
    finish_migration(tmp_path, "meeting")
    assert read(manifest) == _meeting("Replacement")
