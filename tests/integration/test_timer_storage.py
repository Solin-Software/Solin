"""Profile-scoped timer persistence and transaction boundaries."""

import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest

from solin.features.profiles import schema
from solin.features.profiles.repository import ProfileRepository
from solin.features.timer.countdown_policy import CountdownSettings
from solin.features.timer.custom_schedule import TimerOperationError
from solin.features.timer.models import (
    AssignmentSetup,
    ClockConfig,
    ClockMode,
    CustomSectionIcon,
    CustomTimerSchedule,
    Direction,
    MediaCountdownPresentation,
    MeetingType,
    PartState,
    TimerPart,
    TimerSection,
)
from solin.features.timer.pacing_models import (
    PacingMode,
    PacingRun,
    PacingTransitions,
    PacingWindow,
    ResolvedPacingWindow,
)
from solin.features.timer.schedule_factory import build_default_schedule
from solin.features.timer.storage import TimerStore

WEEK = date(2026, 3, 16)


@pytest.fixture
def database(tmp_path: Path):
    path = tmp_path / "solin.sqlite3"
    with closing(ProfileRepository(path)) as profiles:
        first, second = profiles.create("East"), profiles.create("West")
    with closing(sqlite3.connect(path)) as db:
        schema.initialize(db)
        yield db, first, second


def test_defaults_are_read_only_and_profile_revision_rolls_back_with_settings(database):
    db, first, second = database
    store = TimerStore(db, first)
    before = db.total_changes
    assert store.revision() == 0
    assert store.get_timer_visible()
    assert store.load_clock_config() == ClockConfig()
    assert store.load_countdown() == CountdownSettings()
    assert store.load_last_meeting_type() is MeetingType.MIDWEEK
    assert store.load_pacing_mode() is PacingMode.OFF
    assert not store.has_meeting(WEEK, MeetingType.WEEKEND)
    assert store.custom.catalog() == ()
    assert db.total_changes == before

    clock = ClockConfig(mode=ClockMode.ANALOG, direction=Direction.UP, text_scale_pct=500, freeze_seconds=-1)
    countdown = CountdownSettings(MediaCountdownPresentation.YEARLY_TEXT, True, 99999)
    with db:
        store.save_clock_config(clock)
        store.save_countdown(countdown)
        store.set_timer_visible(False)
        store.save_last_meeting_type(MeetingType.WEEKEND)
        store.save_pacing_mode(PacingMode.AUTOMATIC)
        assert store.revision() == 0
        assert store.bump_revision() == 1

    store.set_timer_visible(True)
    store.save_countdown(CountdownSettings())
    assert store.bump_revision() == 2
    db.rollback()
    restored = TimerStore(db, first)
    assert restored.revision() == 1
    assert not restored.get_timer_visible()
    assert restored.load_clock_config() == clock.clamped()
    assert restored.load_countdown() == countdown.normalized()
    assert restored.load_last_meeting_type() is MeetingType.WEEKEND
    assert restored.load_pacing_mode() is PacingMode.AUTOMATIC
    other = TimerStore(db, second)
    assert other.revision() == 0 and other.get_timer_visible()
    assert other.load_countdown() == CountdownSettings()


def test_weekly_history_preserves_frozen_and_planned_pacing_separately(database):
    db, first, second = database
    store = TimerStore(db, first)
    schedule = build_default_schedule(WEEK, MeetingType.MIDWEEK)
    schedule.assignment_setup = AssignmentSetup.DETECTED
    schedule.workbook_title_language = "T"
    part = schedule.parts[0]
    part.title_override = "Local"
    part.workbook_title = "Workbook"
    part.state = PartState.STOPPED
    part.first_started_epoch = 12.75
    part.accumulated_seconds = 92.125
    part.actual_started_epoch = 12.0
    part.actual_stopped_epoch = 105.25
    part.run_target_seconds = 85
    part.adjustment_weight = 50
    part.exclude_from_numbering = True
    schedule.pacing_window = PacingWindow("23:00", "01:00", 0, PacingTransitions(((part.id, 4),), 12))
    frozen = ResolvedPacingWindow(10, 6000, 42, PacingTransitions(((part.id, 9),), 0))
    schedule.pacing_run = PacingRun(frozen, frozenset((part.id, "removed")), 105.25, 5230.5)
    weekend = build_default_schedule(WEEK, MeetingType.WEEKEND)
    with db:
        store.save_schedule(schedule)
        store.save_schedule(weekend)
    assert store.has_meeting(WEEK, MeetingType.MIDWEEK)
    assert store.load_schedule(WEEK, MeetingType.MIDWEEK) == schedule
    assert store.load_schedule(WEEK, MeetingType.WEEKEND) == weekend
    assert TimerStore(db, second).load_schedule(WEEK, MeetingType.MIDWEEK) is None

    schedule.pacing_run = PacingRun(None, frozenset(), 0)
    schedule.pacing_window = None
    schedule.parts.pop()
    with db:
        store.save_schedule(schedule)
    assert store.load_schedule(WEEK, MeetingType.MIDWEEK) == schedule
    with pytest.raises(sqlite3.IntegrityError), db:
        store.save_schedule(weekend)
        schedule.parts.append(part)
        store.save_schedule(schedule)
    schedule.parts.pop()
    assert store.load_schedule(WEEK, MeetingType.MIDWEEK) == schedule


def test_custom_order_nested_sections_selection_and_profile_deletion(database):
    db, first, second = database
    store = TimerStore(db, first).custom
    other = TimerStore(db, second).custom
    section = TimerSection.new("Main", icon=CustomSectionIcon.BOOK, color="#aabbcc")
    running = TimerPart.new(section.id, "Current", 18, exclude_from_numbering=True)
    running.state = PartState.RUNNING
    running.first_started_epoch = 12.5
    running.started_at_epoch = 15.5
    running.accumulated_seconds = 3.0
    section.parts.append(running)
    # Like the source document, the containing section owns the nested part.
    section.parts.append(TimerPart.new(None, "Nested", 60))
    schedule = CustomTimerSchedule(
        "b" * 32,
        "Straße",
        [TimerPart.new(None, "Intro", 1), section, TimerSection.new("Empty"), TimerPart.new(None, "End", 99)],
        revision=8,
    )
    earlier = CustomTimerSchedule("a" * 32, "STRASSE")
    with db:
        store.save_schedule(schedule)
        store.save_schedule(earlier)
        store.save_selection(schedule.id)
        restored = store.load_schedule(schedule.id)
        assert restored is not None and restored.parts[2].section == section.id
        section.parts[1].section = section.id
        schedule.revision += 1
        store.save_schedule(schedule)
        other.save_schedule(CustomTimerSchedule(schedule.id, "West"))
        other.save_selection(schedule.id)
    reads = set()

    def record(action, table, column, database_name, trigger):
        if action == sqlite3.SQLITE_READ:
            reads.add(table)
        return sqlite3.SQLITE_OK

    db.set_authorizer(record)
    try:
        assert store.catalog() == ((earlier.id, earlier.title, 0), (schedule.id, schedule.title, 9))
    finally:
        db.set_authorizer(None)
    assert reads == {"timer_schedules"}
    assert store.list_schedules() == (earlier, schedule)
    assert store.load_selection() == schedule.id
    with pytest.raises(TimerOperationError):
        store.delete_schedule("../invalid")
    with pytest.raises(sqlite3.IntegrityError), db:
        other.save_selection(earlier.id)
    assert other.load_selection() == schedule.id
    with db:
        db.execute("DELETE FROM profiles WHERE id=?", (first,))
    assert store.list_schedules() == ()
    assert store.load_selection() is None
    assert other.catalog() == ((schedule.id, "West", 0),)
    with db:
        other.delete_schedule(schedule.id)
    assert other.load_selection() is None
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_upgrade_from_v18_preserves_existing_profiles(database):
    db, first, _ = database
    for table in (
        "selection",
        "entries",
        "reached",
        "transitions",
        "schedules",
        "state",
        "clock",
        "countdown",
    ):
        db.execute(f"DROP TABLE timer_{table}")
    db.execute("PRAGMA user_version=18")
    schema.initialize(db)
    assert db.execute("PRAGMA user_version").fetchone() == (schema._VERSION,)
    assert db.execute("SELECT name FROM profiles WHERE id=?", (first,)).fetchone() == ("East",)
    assert TimerStore(db, first).revision() == 0
