"""Report timing, numbering and title contracts against detached engine samples."""

from dataclasses import replace
from datetime import datetime
from threading import Event

import pytest

from solin.features.timer.countdown_policy import CountdownSettings
from solin.features.timer.models import ClockConfig, MeetingType, PartState, Section, TimerPart
from solin.features.timer.pacing_models import PacingMode, PacingWindow
from solin.features.timer.part_titles import GENERIC_INDEXED_PART_TITLE
from solin.features.timer.report_data import Labels, build_report
from solin.features.timer.schedule_factory import build_default_schedule
from solin.features.timer.snapshots import Part, Plan, Reading
from solin.features.timer.state_machine import TimerStateMachine
from solin.features.timer.titles import part_title


def sample(mode: PacingMode, window: bool = True):
    date = datetime(2026, 12, 14, 19)
    now = date.timestamp()
    schedule = build_default_schedule(date.date(), MeetingType.MIDWEEK)
    if window:
        schedule.pacing_window = PacingWindow("19:00", "20:45")
    first, second, *_ = schedule.parts
    machine = TimerStateMachine()
    machine.set_schedule(schedule)
    assert machine.start_part(first.id, now=now)
    first.run_target_seconds = 45
    assert machine.adjust_elapsed(first.id, -10, now=now + 25)
    assert machine.start_part(second.id, now=now + 60)
    now += 90
    pacing = machine.pacing_state(mode, now)
    plan = Plan(
        revision=1,
        week=date.date(),
        meeting=schedule.meeting_type,
        custom=None,
        catalog=(),
        entries=tuple(map(Part.capture, schedule.parts)),
        window=schedule.pacing_window,
        run=schedule.pacing_run,
        pacing=pacing,
        clock=ClockConfig(),
        visible=False,
        countdown=CountdownSettings(),
        workbook_language=None,
    )
    return plan, Reading(machine.snapshot(now=now), pacing)


@pytest.mark.parametrize(
    "mode, window, paced",
    [
        (PacingMode.OFF, True, False),
        (PacingMode.MONITOR, False, False),
        (PacingMode.MONITOR, True, True),
        (PacingMode.AUTOMATIC, True, True),
    ],
)
def test_corrected_instants_live_sample_and_completed_counts(mode, window, paced):
    plan, reading = sample(mode, window)
    report = build_report(plan, reading, Labels.capture(plan), "pt_BR", Event())
    assert report
    first, live, pending, *_ = (row for block in report.blocks for row in block.rows)
    assert (first.start, first.finish, first.elapsed) == ("19:00:10", "19:01:00", "00:50")
    assert first.planned == "01:00"
    assert first.adjusted == ("00:45" if paced else "")
    assert first.delta == (5 if paced else -10)
    assert (live.state, live.elapsed, live.finish, live.delta) == (PartState.RUNNING, "00:30", "", -570)
    assert not pending.elapsed and pending.delta is None
    values = [value for _, value in report.summary]
    assert values[1:3] == (["0", "1"] if paced else ["1", "0"])
    assert len(values) == (6 if paced else 3)
    if paced:
        assert values[3].endswith("19:00")
        assert values[4].endswith("20:45")
        assert reading.pacing.projection
        end = datetime.fromtimestamp(reading.pacing.projection.adjusted_end_epoch)
        assert values[5].endswith(end.strftime("%H:%M"))


def test_weekly_comments_are_standalone_and_indexing_is_independent_of_numbering():
    plan, reading = sample(PacingMode.OFF)
    entries = list(plan.parts())
    index = next(i for i, part in enumerate(entries) if part.section_id == Section.MINISTRY)
    entries[index] = replace(entries[index], numbered=False)
    plan = replace(plan, entries=tuple(entries))
    report = build_report(plan, reading, Labels.capture(plan), "en_US", Event())
    assert report
    opening, treasures, ministry, living, closing = report.blocks
    for comment in (opening, closing):
        assert not comment.title and comment.rows[0].number is None
    assert "24:00" in treasures.total and treasures.rows[0].number == 1
    assert [row.number for row in ministry.rows] == [None, 4, 5]
    assert ministry.rows[1].title == part_title(entries[index + 1], 2)
    assert ministry.rows[0].title == living.rows[0].title != ministry.rows[1].title


def test_only_canonical_titles_are_interpolated():
    source = GENERIC_INDEXED_PART_TITLE
    part = TimerPart.new(Section.MINISTRY, source, 60)
    assert "2" in part_title(Part.capture(part), 2)
    part.workbook_title = source
    assert part_title(Part.capture(part), 2) == source
    part.title_override = "Custom %1"
    assert part_title(Part.capture(part), 2) == part.title_override
    assert part_title(Part.capture(TimerPart.new(None, source, 60)), 2) == source
