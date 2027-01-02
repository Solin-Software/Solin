"""Portable timer plans and annual text edits across profile boundaries."""

import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import date
from pathlib import Path
from threading import Event

import pytest

from solin.features.profiles import schema
from solin.features.profiles.repository import ProfileRepository
from solin.features.profiles.transfer_timer import (
    read_timer,
    read_yeartext,
    validate_timer,
    validate_yeartext,
    write_timer,
    write_yeartext,
)
from solin.features.timer.countdown_policy import CountdownSettings
from solin.features.timer.models import (
    ClockConfig,
    ClockMode,
    CustomSectionIcon,
    CustomTimerSchedule,
    MediaCountdownPresentation,
    MeetingType,
    PartState,
    TimerPart,
    TimerSection,
)
from solin.features.timer.pacing_models import PacingMode, PacingRun, PacingTransitions, PacingWindow
from solin.features.timer.schedule_factory import build_default_schedule
from solin.features.timer.storage import TimerStore
from solin.features.yeartext.storage import Edition, Text


@contextmanager
def profiles_at(path: Path):
    with closing(ProfileRepository(path)) as profiles:
        source, target = profiles.create("East"), profiles.create("West")
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        schema.initialize(db)
        yield db, source, target, path


@pytest.fixture
def database(tmp_path: Path):
    with profiles_at(tmp_path / "profiles.sqlite3") as profiles:
        yield profiles


def plan() -> CustomTimerSchedule:
    section = TimerSection.new("Talks", icon=CustomSectionIcon.BOOK, color="#41b6c4")
    part = TimerPart.new(section.id, "First", 120, exclude_from_numbering=True)
    part.adjustment_weight = 50
    section.parts.append(part)
    window = PacingWindow("23:55", "00:15", 10, PacingTransitions(((part.id, 20),), 5))
    return CustomTimerSchedule(
        "a" * 32, "Event", [section, TimerPart.new(None, "End", 5)], pacing_window=window
    )


def test_timer_transfers_only_the_plan_and_restores_the_selection(database):
    db, source, target, _ = database
    store = TimerStore(db, source)
    week = date(2026, 3, 16)
    store.save_schedule(build_default_schedule(week, MeetingType.WEEKEND))
    store.bump_revision()
    assert read_timer(db, source) is None
    store.save_clock_config(ClockConfig(mode=ClockMode.ANALOG, show_seconds=False, text_scale_pct=75))
    store.save_countdown(CountdownSettings(MediaCountdownPresentation.YEARLY_TEXT, True, 90))
    store.set_timer_visible(False)
    store.save_pacing_mode(PacingMode.MONITOR)
    store.save_last_meeting_type(MeetingType.WEEKEND)
    schedule = plan()
    other = CustomTimerSchedule.new("Empty")
    store.custom.save_schedule(other)
    store.custom.save_schedule(schedule)
    store.custom.save_selection(schedule.id)
    expected = read_timer(db, source)

    running = store.custom.load_schedule(schedule.id)
    assert running is not None
    first, last = running.parts
    first.state = PartState.STOPPED
    first.actual_started_epoch = first.first_started_epoch = 10
    first.actual_stopped_epoch = 90
    first.accumulated_seconds = 80
    first.run_target_seconds = 95
    last.state = PartState.RUNNING
    last.started_at_epoch = last.first_started_epoch = 100
    running.pacing_run = PacingRun(None, frozenset((first.id,)), 100)
    running.revision = 42
    store.custom.save_schedule(running)
    store.bump_revision()
    before = db.total_changes
    raw = read_timer(db, source)
    assert raw == expected
    value = validate_timer(json.loads(json.dumps(raw)))
    assert value == raw and db.total_changes == before and not db.in_transaction
    assert read_timer(db, target) is None

    db.execute("BEGIN IMMEDIATE")
    write_timer(db, target, value)
    restored = TimerStore(db, target)
    assert restored.custom.load_selection() == schedule.id
    assert restored.custom.load_schedule(schedule.id) == schedule
    assert restored.custom.load_schedule(other.id) == other
    assert restored.load_clock_config() == store.load_clock_config()
    assert restored.load_countdown() == store.load_countdown()
    assert restored.load_pacing_mode() is PacingMode.MONITOR
    assert restored.load_last_meeting_type() is MeetingType.WEEKEND
    assert not restored.get_timer_visible() and not restored.has_meeting(week, MeetingType.WEEKEND)
    db.rollback()
    assert read_timer(db, target) is None
    assert store.custom.load_schedule(schedule.id) == running


def test_import_preserves_saved_plan_that_exceeds_its_pacing_window(database):
    db, source, _, path = database
    timer = TimerStore(db, source)
    schedule = plan()
    schedule.pacing_window = PacingWindow("10:00", "10:01")
    timer.custom.save_schedule(schedule)
    timer.custom.save_selection(schedule.id)
    timer.set_timer_visible(False)
    package = path.with_suffix(".solinprofile")
    with closing(ProfileRepository(path)) as profiles:
        profiles.export_profile(source, package)
        assert not profiles.inspect_profile(package).skipped
        key, _ = profiles.confirm_import()
    restored = TimerStore(db, key)
    assert restored.custom.load_selection() == schedule.id
    assert restored.custom.load_schedule(schedule.id) == schedule
    assert not restored.get_timer_visible()


def test_later_section_failure_rolls_back_preferences_without_custom_schedules(database):
    db, source, target, _ = database
    TimerStore(db, source).set_timer_visible(False)
    timer = validate_timer(json.loads(json.dumps(read_timer(db, source))))
    yeartext = validate_yeartext(
        {"overrides": [{"year": 2026, "language": "E", "quote": "Edit", "reference": ""}]}
    )
    db.execute("""CREATE TRIGGER reject BEFORE INSERT ON yeartext_overrides
                  BEGIN SELECT RAISE(ABORT, 'write failed'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="write failed"), db:
        db.execute("BEGIN IMMEDIATE")
        write_timer(db, target, timer)
        assert not TimerStore(db, target).get_timer_visible()
        write_yeartext(db, target, yeartext)
    assert read_timer(db, target) is None and read_yeartext(db, target) is None


def test_yeartext_transfers_all_editions_without_official_cache(database):
    db, source, target, path = database
    stop = Event()
    official = Text("E", "Official")
    Edition(path, source, 2026, "E").write(official, False, stop)
    assert read_yeartext(db, source) is None
    edits = [
        (2026, Text("T", "Edição", "", True)),
        (2027, Text("T", "Nova", "Ref", True)),
        (2027, Text("E", "Edited", "", True)),
    ]
    for year, text in edits:
        Edition(path, source, year, text.language).write(text, False, stop)
    raw = read_yeartext(db, source)
    value = validate_yeartext(json.loads(json.dumps(raw)))
    assert value == raw and read_yeartext(db, target) is None
    db.execute("BEGIN IMMEDIATE")
    write_yeartext(db, target, value)
    assert read_yeartext(db, target) == value
    db.rollback()
    assert read_yeartext(db, target) is None
    db.execute("BEGIN IMMEDIATE")
    write_yeartext(db, target, value)
    db.commit()
    for year, text in [*edits, (2026, official)]:
        assert Edition(path, target, year, text.language).read(text.language, False, stop) == text


@pytest.fixture(scope="module")
def timer_document(tmp_path_factory: pytest.TempPathFactory) -> str:
    with profiles_at(tmp_path_factory.mktemp("timer") / "profiles.sqlite3") as (db, source, _, _):
        TimerStore(db, source).custom.save_schedule(plan())
        return json.dumps(read_timer(db, source), allow_nan=False)


@pytest.mark.parametrize(
    ("path", "invalid"),
    [
        (("version",), 2),
        (("visible",), 1),
        (("clock", "mode"), "future"),
        (("clock", "show_seconds"), 1),
        (("clock", "freeze_seconds"), 31),
        (("countdown", "enabled"), 0),
        (("countdown", "lead_seconds"), 600.0),
        (("countdown", "presentation"), "unknown"),
        (("selection",), "b" * 32),
        (("schedules", 0, "version"), 2),
        (("schedules", 0, "id"), "invalid"),
        (("schedules", 0, "entries", 0, "icon"), "future"),
        (("schedules", 0, "entries", 0, "color"), "red"),
        (("schedules", 0, "entries", 0, "parts"), [None]),
        (("schedules", 0, "entries", 1, "state"), "stopped"),
        (("schedules", 0, "entries", 1, "planned_seconds"), True),
        (("schedules", 0, "entries", 1, "planned_seconds"), -1),
        (("schedules", 0, "pacing_window"), {"start_epoch": 100, "end_epoch": 3701}),
        (("schedules", 0, "pacing_window", "transitions", "before_parts"), {"missing": 10}),
    ],
)
def test_reject_incompatible_or_lossy_timer_data(timer_document, path, invalid):
    raw = json.loads(timer_document)
    item = raw
    for key in path[:-1]:
        item = item[key]
    item[path[-1]] = invalid
    with pytest.raises(ValueError):
        validate_timer(raw)


def test_duplicate_schedule_or_edition_cannot_overwrite_another(database):
    db, source, _, path = database
    TimerStore(db, source).custom.save_schedule(plan())
    Edition(path, source, 2026, "E").write(Text("E", "Edit", custom=True), False, Event())
    for read, validate, key in (
        (read_timer, validate_timer, "schedules"),
        (read_yeartext, validate_yeartext, "overrides"),
    ):
        raw = json.loads(json.dumps(read(db, source)))
        raw[key] *= 2
        with pytest.raises(ValueError):
            validate(raw)


@pytest.mark.parametrize(
    "change",
    [
        {"year": True},
        {"year": 10000},
        {"language": " "},
        {"quote": "\n "},
        {"reference": None},
        {"quote": "\ud800"},
        {"version": 2},
    ],
)
def test_reject_incompatible_yeartext(change):
    edit = {"year": 2026, "language": "E", "quote": "Text", "reference": ""}
    with pytest.raises(ValueError):
        validate_yeartext({"overrides": [edit | change]})
