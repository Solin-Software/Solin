# pyright: strict
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import pytest

from solin.features.linked_folders.scanner import (
    create_folder,
    rename_folder,
    scan_root,
    validate_playlist_name,
)


def test_discovery_classifies_visible_children_by_iso_week(tmp_path: Path) -> None:
    for name in ("Music", "2027-01-03    we", "2026-12-29\u2003Mw", "2026-02-30 MW", ".hidden"):
        (tmp_path / name).mkdir()
    (tmp_path / "Music" / "2026-12-29 MW").mkdir()
    (tmp_path / "2026-12-29 WE").touch()

    folders = scan_root(tmp_path)
    monday = date(2026, 12, 28)
    assert [(f.name, f.kind, f.monday, f.meeting_tag) for f in folders] == [
        ("2026-02-30 MW", "playlist", None, ""),
        ("2026-12-29\u2003Mw", "midweek", monday, "MW"),
        ("2027-01-03    we", "weekend", monday, "WE"),
        ("Music", "playlist", None, ""),
    ]
    assert not list((tmp_path / "2027-01-03    we").iterdir())


@pytest.mark.parametrize(
    "name",
    [
        "",
        "..",
        ".hidden",
        ".solin_cache",
        " title",
        "title\u00a0",
        "title.",
        "a/b",
        "a\\b",
        "a:b",
        'a"b',
        "a\x00",
        "a\x7f",
        "\ud800",
        "clock$.txt",
        "con .doc",
        "lpt²",
        "CONIN$",
        "é" * 128,
        "🎵" * 64,
        "x" * 256,
        "2026-12-29 MW",
        "2027-01-03\u2003we",
    ],
)
def test_validation_precedes_mutations(tmp_path: Path, name: str) -> None:
    original = create_folder(tmp_path, "Original")
    with pytest.raises(ValueError):
        create_folder(tmp_path, name)
    with pytest.raises(ValueError):
        rename_folder(original, name)
    assert list(tmp_path.iterdir()) == [original]


def test_names_use_nfc_and_collisions_include_files(tmp_path: Path) -> None:
    assert validate_playlist_name("e\u0301" * 127) == "é" * 127
    (tmp_path / "Straße").touch()
    original = create_folder(tmp_path, "cafe\u0301")
    assert original.name == "café" and not list(original.iterdir())
    with pytest.raises(ValueError):
        create_folder(tmp_path, "CAFE\u0301")
    with pytest.raises(ValueError):
        rename_folder(original, "STRASSE")
    renamed = rename_folder(original, "CAFÉ")
    assert renamed.is_dir() and renamed.name == "CAFÉ"
    assert rename_folder(renamed, renamed.name) == renamed


def test_concurrent_creates_allow_one_portable_spelling(tmp_path: Path) -> None:
    def attempt(name: str) -> bool:
        try:
            create_folder(tmp_path, name)
        except ValueError:
            return False
        return True

    with ThreadPoolExecutor(2) as pool:
        assert sum(pool.map(attempt, ("STRASSE", "Straße"))) == 1


def test_failed_root_and_invalid_rename_preserve_existing_state(tmp_path: Path) -> None:
    missing = tmp_path / "missing"
    with pytest.raises(FileNotFoundError):
        scan_root(missing)
    with pytest.raises(FileNotFoundError):
        create_folder(missing, "Playlist")
    meeting = tmp_path / "2027-01-03 WE"
    meeting.mkdir()
    with pytest.raises(ValueError):
        rename_folder(meeting, "Playlist")
    assert list(tmp_path.iterdir()) == [meeting]
