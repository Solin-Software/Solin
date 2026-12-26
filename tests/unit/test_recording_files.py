import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PySide6.QtCore import QStandardPaths

from solin.features.profiles.repository import ProfileRepository
from solin.features.scenes.recording_files import RecordingFiles, default_directory


@pytest.fixture
def database(tmp_path: Path) -> tuple[Path, str]:
    path = tmp_path / "profiles.sqlite"
    with closing(ProfileRepository(path)) as profiles:
        return path, profiles.create("First")


@pytest.fixture
def files(database: tuple[Path, str]) -> RecordingFiles:
    return RecordingFiles(*database)


def test_default_prefers_movies_then_documents_then_home_without_creating_folders(tmp_path):
    movies, documents = tmp_path / "Videos", tmp_path / "Documents"
    location = QStandardPaths.StandardLocation
    roots = {location.MoviesLocation: str(movies), location.DocumentsLocation: str(documents)}
    with (
        patch.object(QStandardPaths, "writableLocation", side_effect=roots.get),
        patch.object(Path, "home", return_value=tmp_path),
    ):
        assert default_directory() == movies / "Solin"
        roots[location.MoviesLocation] = "relative"
        assert default_directory() == documents / "Solin"
        roots[location.DocumentsLocation] = ""
        assert default_directory() == tmp_path / "Solin"
    assert not list(tmp_path.iterdir())


def test_reservations_exclude_existing_and_in_progress_names(files, tmp_path):
    directory = tmp_path / "new" / "Vídeos"
    with patch("solin.features.scenes.recording_files.datetime") as clock:
        clock.now.return_value = datetime(2026, 8, 28, 14, 30, 15)
        first = files.reserve(directory)
        second = files.reserve(directory)
        assert first.destination == directory / "Solin 2026-08-28 14-30-15.mp4"
        assert second.destination == directory / "Solin 2026-08-28 14-30-15 (2).mp4"
        assert first.staging.parent.is_dir() and first.staging.suffix == ".mp4"
        assert not first.staging.exists(follow_symlinks=False)  # Required by the muxer.
        assert first.staging.parent != second.staging.parent
        assert not first.destination.exists()
        first.staging.write_bytes(b"finalized")
        assert files.publish(first) == first.destination
        assert first.destination.read_bytes() == b"finalized"
        assert not first.staging.parent.exists()
        assert files.reserve(directory).destination.name.endswith(" (3).mp4")


def test_relative_or_full_destination_rejected_before_journaling(files, tmp_path):
    with pytest.raises(ValueError):
        files.reserve(Path("relative"))
    directory = tmp_path / "output"
    with (
        patch("shutil.disk_usage", return_value=SimpleNamespace(free=256 * 1024**2 - 1)),
        pytest.raises(OSError),
    ):
        files.reserve(directory)
    assert not list(directory.iterdir())
    assert files.interrupted() is None


def test_failed_journal_write_releases_workspace(database, tmp_path):
    path, _ = database
    directory = tmp_path / "output"
    with pytest.raises(OSError):
        RecordingFiles(path, "deleted").reserve(directory)
    assert not list(directory.iterdir())


def test_destination_created_after_reservation_preserves_both_files(files, database, tmp_path):
    reservation = files.reserve(tmp_path)
    reservation.staging.write_bytes(b"partial")
    reservation.destination.write_bytes(b"someone else")
    with pytest.raises(FileExistsError):
        files.publish(reservation)
    assert files.interrupt(reservation) == reservation.staging
    assert RecordingFiles(*database).interrupted() == reservation.staging
    assert reservation.staging.read_bytes() == b"partial"
    assert reservation.destination.read_bytes() == b"someone else"


@pytest.mark.parametrize("empty", [False, True], ids=["missing", "empty"])
def test_failed_start_releases_only_its_own_file(files, database, tmp_path, empty):
    reservation = files.reserve(tmp_path)
    if empty:
        reservation.staging.touch()
    other = reservation.staging.with_name("other.mp4")
    other.write_bytes(b"unrelated")
    with pytest.raises(OSError):
        files.publish(reservation)
    assert files.interrupt(reservation) is None
    assert not reservation.destination.exists() and not reservation.staging.exists()
    assert other.read_bytes() == b"unrelated"
    assert RecordingFiles(*database).interrupted() is None


def test_crash_recovery_prunes_stale_entries_and_preserves_order(files, database, tmp_path):
    empty = files.reserve(tmp_path)
    empty.staging.touch()
    first = files.reserve(tmp_path)
    first.staging.write_bytes(b"unfinished")
    second = files.reserve(tmp_path)
    second.staging.write_bytes(b"later")
    reopened = RecordingFiles(*database)
    assert reopened.interrupted() == first.staging
    assert not empty.staging.parent.exists()
    first.staging.unlink()
    assert reopened.interrupted() == second.staging
    assert not first.staging.parent.exists()
    reopened.publish(second)
    assert reopened.interrupted() is None
    with closing(sqlite3.connect(database[0])) as db:
        assert not db.execute("SELECT 1 FROM recording_journal").fetchall()


def test_foreign_profile_cannot_recover_or_finish_reservation(files, database, tmp_path):
    path, _ = database
    with closing(ProfileRepository(path)) as profiles:
        other = RecordingFiles(path, profiles.create("Second"))
    reservation = files.reserve(tmp_path)
    reservation.staging.write_bytes(b"partial")
    assert other.interrupted() is None
    assert other.interrupt(reservation) is None
    with pytest.raises(ValueError):
        other.publish(reservation)
    assert files.interrupted() == reservation.staging


def test_invalid_journal_path_cannot_claim_or_delete_unrelated_file(files, database, tmp_path):
    reservation = files.reserve(tmp_path)
    foreign = tmp_path / "external.mp4"
    foreign.touch()
    with closing(sqlite3.connect(database[0])) as db, db:
        db.execute("UPDATE recording_journal SET staging=?", (str(foreign),))
    assert files.interrupted() is None
    assert foreign.is_file()
    foreign.write_bytes(b"other")
    assert files.interrupted() is None
    assert reservation.staging.parent.is_dir()


def test_failed_journal_cleanup_cannot_hide_success_or_other_interruptions(files, database, tmp_path):
    path, _ = database
    completed = files.reserve(tmp_path)
    completed.staging.write_bytes(b"finalized")
    partial = files.reserve(tmp_path)
    partial.staging.write_bytes(b"unfinished")
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "CREATE TRIGGER deny_cleanup BEFORE DELETE ON recording_journal "
            "BEGIN SELECT RAISE(ABORT, 'cleanup denied'); END"
        )
    assert files.publish(completed) == completed.destination
    assert completed.destination.read_bytes() == b"finalized"
    assert RecordingFiles(*database).interrupted() == partial.staging
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TRIGGER deny_cleanup")
    assert files.interrupted() == partial.staging
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT staging FROM recording_journal").fetchall() == [(str(partial.staging),)]


def test_profile_removal_forgets_metadata_but_keeps_recording_bytes(files, database, tmp_path):
    reservation = files.reserve(tmp_path)
    reservation.staging.write_bytes(b"partial")
    path, profile = database
    with closing(ProfileRepository(path)) as profiles:
        profiles.remove(profile)
    assert files.interrupted() is None
    assert reservation.staging.read_bytes() == b"partial"


def test_link_fallback_keeps_publication_when_staging_cleanup_fails(files, tmp_path):
    reservation = files.reserve(tmp_path)
    reservation.staging.write_bytes(b"finalized")
    with (
        patch("solin.features.scenes.recording_files._rename_exclusive", return_value=False),
        patch.object(Path, "unlink", side_effect=PermissionError),
    ):
        assert files.publish(reservation) == reservation.destination
    assert reservation.destination.samefile(reservation.staging)
    assert reservation.destination.read_bytes() == b"finalized"
    assert files.interrupted() is None
