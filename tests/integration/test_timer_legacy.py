"""Profile migration from disposable settings and timer documents."""

import json
import sqlite3
import sys
from contextlib import closing
from datetime import date
from pathlib import Path
from unittest.mock import patch

import pytest
from PySide6.QtCore import QSettings

from solin.features.profiles import legacy, repository
from solin.features.profiles.legacy import LegacySource
from solin.features.profiles.repository import ProfileRepository
from solin.features.timer.countdown_policy import CountdownSettings
from solin.features.timer.models import (
    ClockConfig,
    ClockMode,
    CustomTimerSchedule,
    MediaCountdownPresentation,
    MeetingType,
    PartState,
    TimerPart,
    TimerSection,
)
from solin.features.timer.pacing_models import PacingMode
from solin.features.timer.schedule_factory import build_default_schedule
from solin.features.timer.storage import TimerStore

WEEK = date(2015, 1, 5)


def write(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def source(tmp_path: Path):
    registry = tmp_path / "profiles.json"
    write(registry, {"profiles": [{"id": "east", "name": "East"}, {"id": "west", "name": "West"}]})

    def settings(organization: str, app: str):
        return QSettings(str(tmp_path / f"{organization}.{app}.ini"), QSettings.Format.IniFormat)

    prefs = settings("Solin_east", "ProjectionPrefs")
    prefs.setValue("media_countdown/automatic_enabled", True)
    prefs.setValue("media_countdown/lead_seconds", "90")
    prefs.setValue("media_countdown/presentation", "yearly_text")
    prefs.sync()
    timer = settings("Solin_east", "Timer")
    timer.setValue("clock_config", json.dumps({"mode": "analog", "text_scale_pct": 60}))
    timer.setValue("timer_visible", False)
    timer.setValue("last_meeting_type", "weekend")
    timer.setValue("pacing_mode", "automatic")
    for week in (WEEK, date(2035, 1, 1)):
        for kind in MeetingType:
            schedule = build_default_schedule(week, kind)
            part = schedule.parts[0]
            part.title_override = "Edited"
            part.state = PartState.STOPPED
            part.first_started_epoch = 1234.5
            part.accumulated_seconds = 42.5
            timer.setValue(f"schedule/{week}/{kind.value}", json.dumps(schedule.to_dict()))
    timer.sync()
    section = TimerSection.new("Speech")
    section.parts.append(TimerPart.new(section.id, "Current", 15))
    custom = CustomTimerSchedule("a" * 32, "Event", [section], revision=45)
    part = section.parts[0]
    part.state = PartState.RUNNING
    part.first_started_epoch = part.started_at_epoch = 1000.25
    directory = tmp_path / "profiles/east/timer_schedules"
    write(directory / f"{custom.id}.json", dict(custom.to_dict(), version=1))
    write(directory / "selection.json", custom.id)
    with patch.object(legacy, "QSettings", side_effect=settings):
        yield LegacySource(lambda: registry, legacy._QtPreferences()), custom, directory


def test_explicit_import_keeps_all_weeks_and_profile_local_settings(tmp_path, source):
    adapter, custom, directory = source
    originals = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    path = tmp_path / "solin.sqlite3"
    with closing(ProfileRepository(path)) as profiles:
        assert profiles.load_catalog() == {}
        profiles.import_profiles(adapter.read())
        keys = {name: key for key, name in profiles.load_catalog().items()}
    assert {path: path.read_bytes() for path in originals} == originals
    with closing(sqlite3.connect(path)) as db:
        store = TimerStore(db, keys["East"])
        assert store.revision() == 1
        assert store.load_clock_config() == ClockConfig(mode=ClockMode.ANALOG, text_scale_pct=60)
        assert store.load_last_meeting_type() is MeetingType.WEEKEND
        assert store.load_pacing_mode() is PacingMode.AUTOMATIC
        assert not store.get_timer_visible()
        assert store.load_countdown() == CountdownSettings(MediaCountdownPresentation.YEARLY_TEXT, True, 90)
        for week in (WEEK, date(2035, 1, 1)):
            for kind in MeetingType:
                meeting = store.load_schedule(week, kind)
                assert meeting is not None
                assert meeting.parts[0].title_override == "Edited"
                assert meeting.parts[0].elapsed(5000) == 42.5
        assert store.custom.load_selection() == custom.id
        assert store.custom.load_schedule(custom.id) == custom
        west = TimerStore(db, keys["West"])
        assert west.revision() == 0
        assert not west.has_meeting(WEEK, MeetingType.MIDWEEK)
        assert west.custom.catalog() == ()
        assert west.load_countdown() == CountdownSettings()

    write(directory / f"{custom.id}.json", {"version": 999})
    with closing(ProfileRepository(path)) as profiles:
        profiles.import_profiles(adapter.read())
        profiles.remove(keys["East"])
        profiles.import_profiles(adapter.read())
        assert profiles.load_catalog() == {keys["West"]: "West"}


def test_revision_9_fills_only_missing_data_and_retries_after_rollback(tmp_path, source):
    adapter, custom, directory = source
    batch = adapter.read()
    path = tmp_path / "solin.sqlite3"
    write(directory.parent / "scene_profiles.json", {"schema_version": 999})
    with closing(ProfileRepository(path)) as profiles, closing(sqlite3.connect(path)) as db:
        key = profiles.create("Local")
        db.execute("PRAGMA foreign_keys=ON")
        store = TimerStore(db, key)
        local = build_default_schedule(WEEK, MeetingType.MIDWEEK)
        with db:
            db.execute("INSERT INTO legacy_profiles VALUES (?, ?, 8)", (batch[0].source_id, key))
            store.save_clock_config(ClockConfig())
            store.save_countdown(CountdownSettings())
            store.set_timer_visible(True)
            store.save_last_meeting_type(MeetingType.MIDWEEK)
            store.save_schedule(local)
            store.custom.save_schedule(CustomTimerSchedule(custom.id, "Local event"))
            store.custom.save_selection(None)
            store.bump_revision()
        db.execute("""CREATE TRIGGER reject BEFORE UPDATE ON legacy_profiles
                        BEGIN SELECT RAISE(ABORT, 'reject'); END""")
        with pytest.raises(sqlite3.IntegrityError):
            profiles.import_profiles(batch)
        assert db.execute("SELECT revision FROM legacy_profiles").fetchone() == (8,)
        assert store.revision() == 1
        assert not store.has_meeting(WEEK, MeetingType.WEEKEND)
        db.execute("DROP TRIGGER reject")
        profiles.import_profiles(batch)
        assert db.execute("SELECT revision FROM legacy_profiles WHERE profile_id=?", (key,)).fetchone() == (
            repository._IMPORT_REVISION,
        )
        assert store.revision() == 2
        assert store.has_meeting(WEEK, MeetingType.WEEKEND)
        assert store.load_pacing_mode() is PacingMode.AUTOMATIC
        assert store.load_schedule(WEEK, MeetingType.MIDWEEK) == local
        assert store.get_timer_visible()
        assert store.load_last_meeting_type() is MeetingType.MIDWEEK
        assert store.load_countdown() == CountdownSettings()
        assert store.load_clock_config() == ClockConfig()
        assert store.custom.catalog() == ((custom.id, "Local event", 0),)
        assert store.custom.load_selection() is None


@pytest.mark.parametrize("failure", ["version", "identity", "week", "selection"])
def test_invalid_source_never_marks_a_partial_import(tmp_path, source, failure):
    adapter, custom, directory = source
    batch = adapter.read()
    if failure == "week":
        batch[0].timer_values[f"schedule/{WEEK}/weekend"] = batch[0].timer_values[f"schedule/{WEEK}/midweek"]
    elif failure == "selection":
        write(directory / "selection.json", "../escape")
    else:
        document: dict[str, object] = dict(custom.to_dict(), version=1)
        if failure == "version":
            document["version"] = 2
        else:
            document["id"] = "b" * 32
        write(directory / f"{custom.id}.json", document)
    with closing(ProfileRepository(tmp_path / "solin.sqlite3")) as profiles:
        with pytest.raises(ValueError):
            profiles.import_profiles(tuple(reversed(batch)))
        assert profiles.load_catalog() == {}


def test_registry_week_enumeration_is_read_only_and_propagates_errors(tmp_path):
    if sys.platform != "win32":
        pytest.skip("Native Windows QSettings layout")
    registry = tmp_path / "profiles.json"
    write(registry, {"profiles": [{"id": "east", "name": "East"}]})
    schedule = build_default_schedule(WEEK, MeetingType.WEEKEND)
    raw = json.dumps(schedule.to_dict())
    with patch.object(legacy, "winreg") as winreg:
        winreg.QueryValueEx.side_effect = FileNotFoundError
        winreg.QueryInfoKey.return_value = (1, 1, 0)
        winreg.EnumKey.return_value = str(WEEK)
        winreg.EnumValue.return_value = ("weekend", raw, 1)
        source = LegacySource(lambda: registry, legacy._windows_preferences)
        (profile,) = source.read()
        assert profile.timer_values[f"schedule/{WEEK}/weekend"] == raw
        winreg.CreateKey.assert_not_called()
        winreg.EnumValue.side_effect = PermissionError
        with pytest.raises(PermissionError):
            source.read()
