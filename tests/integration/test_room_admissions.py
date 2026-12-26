"""Room recovery is scoped to one profile, a single code and a bounded time window."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

import pytest

from solin.core.hosted_meeting.meeting_core import MeetingCore
from solin.core.hosted_meeting.settings import RoomSettings
from solin.features.profiles.admissions import AdmissionRepository
from solin.features.profiles.model import ProfileData
from solin.features.profiles.repository import ProfileRepository

CODE = "k7m4p2"
OTHER = "qq333b"


def attendees() -> tuple[dict[str, object], ...]:
    core = MeetingCore(Mock(), lambda *_: "local")
    core.request_join("one", "a" * 32, "Ana", count=0)
    core.request_join("two", "b" * 32, "Bruno", count=2)
    core.admit_all()
    core.set_part_holder("one", True)
    return tuple(core.export_admitted())


def test_populated_v30_upgrade_preserves_preferences_and_starts_empty(tmp_path: Path) -> None:
    path = tmp_path / "profiles.sqlite3"
    original = ProfileData(room=RoomSettings(enabled=True, hall_name="East"))
    with closing(ProfileRepository(path)) as profiles:
        key = profiles.create("East", original)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TABLE room_admissions")
        db.execute("PRAGMA user_version = 30")
    with closing(ProfileRepository(path)) as profiles:
        assert profiles.load(key) == original
    admissions = AdmissionRepository(path, key)
    assert not admissions.load(CODE)
    rows = attendees()
    admissions.save(CODE, rows)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] >= 31
    assert AdmissionRepository(path, key).load(CODE) == rows


def test_only_latest_code_recovers_and_profile_deletion_cannot_be_undone(tmp_path: Path) -> None:
    path = tmp_path / "profiles.sqlite3"
    with closing(ProfileRepository(path)) as profiles:
        east, west = profiles.create("East"), profiles.create("West")
        first, second = AdmissionRepository(path, east), AdmissionRepository(path, west)
        rows = attendees()
        first.save(CODE, rows)
        assert not second.load(CODE) and not first.load(OTHER)
        second.save(CODE, rows[:1])
        first.save(OTHER, rows[1:])
        assert first.load(OTHER) == rows[1:] and not first.load(CODE)
        assert second.load(CODE) == rows[:1]
        profiles.remove(east)
        with pytest.raises(sqlite3.IntegrityError):
            first.save(OTHER, rows)
        assert not first.load(OTHER)
        assert second.load(CODE) == rows[:1]
        second.save(CODE, ())
        assert not second.load(CODE)
        with closing(sqlite3.connect(path)) as db:
            assert not db.execute("SELECT 1 FROM room_admissions").fetchall()


def test_expired_and_future_dated_records_never_grant_access(tmp_path: Path) -> None:
    path = tmp_path / "profiles.sqlite3"
    with closing(ProfileRepository(path)) as profiles:
        key = profiles.create("East")
    saved = now = 20000
    repository = AdmissionRepository(path, key, clock=lambda: now)
    rows = attendees()
    repository.save(CODE, rows)
    now = saved - 1
    assert not repository.load(CODE)
    now = saved + 4 * 3600 - 1
    assert repository.load(CODE) == rows
    now += 1
    assert not repository.load(CODE)


@pytest.mark.parametrize(
    "invalid",
    [
        {"secret": "x" * 64},
        {"device": "one"},
        {"count": True},
        {"partHolder": 1},
        {"name": ""},
        {"onStage": True},
    ],
)
def test_invalid_recovery_fails_as_a_whole(tmp_path: Path, invalid: dict[str, object]) -> None:
    path = tmp_path / "profiles.sqlite3"
    with closing(ProfileRepository(path)) as profiles:
        key = profiles.create("East")
    repository = AdmissionRepository(path, key)
    rows = attendees()
    repository.save(CODE, rows)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE room_admissions SET attendees=?", (json.dumps([rows[0], rows[1] | invalid]),))
    assert not repository.load(CODE)


def test_missing_database_is_never_created_or_replaced(tmp_path: Path) -> None:
    path = tmp_path / "missing.sqlite3"
    repository = AdmissionRepository(path, "profile")
    assert not repository.load(CODE)
    with pytest.raises(sqlite3.OperationalError):
        repository.save(CODE, attendees())
    assert not path.exists()
