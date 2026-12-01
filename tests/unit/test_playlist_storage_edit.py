from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from solin.core.playlists.storage import PLAYLIST_STORE_VERSION, PlaylistRepository


@pytest.mark.parametrize("raw", [
    "{",
    "[]",
    '{"version": 1.5}',
    '{"version": true}',
    '{"version": 999}',
    '{"playlists": null}',
    '{"playlists": [{"sections": [null]}]}',
    '{"playlists": [{"items": [false]}]}',
])
def test_migration_and_edit_reject_corruption_without_rewriting(tmp_path, raw):
    path = tmp_path / "playlists.json"
    path.write_text(raw, encoding="utf-8")
    repo = PlaylistRepository(path)

    def must_not_run(_playlists):
        pytest.fail("Corrupt storage reached the editor")

    with pytest.raises(ValueError):
        repo.migrate_strict()
    with pytest.raises(ValueError):
        repo.edit_strict(must_not_run)
    assert path.read_text(encoding="utf-8") == raw


def test_failed_edit_does_not_migrate_notify_or_replace_the_file(tmp_path):
    path = tmp_path / "playlists.json"
    original = '{"profile": "main", "playlists": [{"items": [{"duration_seconds": 2}]}]}'
    path.write_text(original, encoding="utf-8")
    repo = PlaylistRepository(path)
    changes = []
    unsubscribe = repo.subscribe(lambda: changes.append(repo.load_strict()))

    def reject(playlists):
        playlists[0]["items"].clear()
        raise ValueError("cancel")

    with pytest.raises(ValueError, match="cancel"):
        repo.edit_strict(reject)
    with pytest.raises(ValueError):
        repo.edit_strict(lambda playlists: playlists.append({"items": "invalid"}))
    assert not changes
    assert path.read_text(encoding="utf-8") == original

    result = repo.edit_strict(lambda playlists: playlists[0].update(name="Talk"))
    unsubscribe()
    assert changes == [result]
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "version": PLAYLIST_STORE_VERSION,
        "profile": "main",
        "playlists": [{"name": "Talk", "items": [{"base_duration_ticks": 20_000_000}]}],
    }


def test_edits_from_separate_repository_instances_use_the_latest_document(tmp_path):
    path = tmp_path / "playlists.json"

    def add(index):
        PlaylistRepository(path).edit_strict(lambda playlists: playlists.append({"id": str(index)}))

    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(add, range(12)))
    assert {playlist["id"] for playlist in PlaylistRepository(path).load_strict()} == {
        str(index) for index in range(12)
    }
