from __future__ import annotations

from datetime import date

import pytest

from solin.features.timer.models import (
    MAX_PLANNED_PART_SECONDS,
    AnalogClockStyle,
    ClockConfig,
    ClockMode,
    Direction,
    MeetingSchedule,
    MeetingType,
    PartKind,
    PartState,
    PartTimerDisplay,
    Section,
    TimerPart,
)
from solin.features.timer.part_titles import (
    BIBLE_READING_TITLE,
    CBS_TITLE,
    CONCLUDING_COMMENTS_TITLE,
    GENERIC_INDEXED_PART_TITLE,
    OPENING_COMMENTS_TITLE,
    PUBLIC_TALK_INDEXED_PART_TITLE,
    PUBLIC_TALK_TITLE,
    SPIRITUAL_GEMS_TITLE,
    TREASURES_INDEXED_PART_TITLE,
    TREASURES_TALK_TITLE,
    WATCHTOWER_STUDY_INDEXED_PART_TITLE,
    WATCHTOWER_STUDY_TITLE,
)
from solin.features.timer.schedule_factory import (
    build_default_schedule,
    configurable_count_for,
    normalize_schedule,
    schedule_has_timing_data,
    set_part_seconds,
    set_section_part_count,
)
from solin.features.timer.state_machine import TimerStateMachine

_WEEK = date(2026, 6, 1)


def test_midweek_default_section_totals():
    sch = build_default_schedule(_WEEK, MeetingType.MIDWEEK)
    assert [p.section for p in sch.parts] == [
        Section.OPENING_COMMENTS,
        Section.TREASURES,
        Section.TREASURES,
        Section.TREASURES,
        Section.MINISTRY,
        Section.MINISTRY,
        Section.MINISTRY,
        Section.LIVING,
        Section.LIVING,
        Section.LIVING,
        Section.CONCLUDING_COMMENTS,
    ]
    assert sch.parts[0].title == OPENING_COMMENTS_TITLE
    assert sch.parts[0].planned_seconds == 60
    assert sch.parts[-1].title == CONCLUDING_COMMENTS_TITLE
    assert sch.parts[-1].planned_seconds == 3 * 60
    assert sch.section_total_seconds(Section.MINISTRY) == 12 * 60
    assert sch.section_total_seconds(Section.LIVING) == 45 * 60
    assert sch.count_for(Section.TREASURES) == 3
    assert [p.title for p in sch.parts_in(Section.TREASURES)] == [
        TREASURES_TALK_TITLE,
        SPIRITUAL_GEMS_TITLE,
        BIBLE_READING_TITLE,
    ]
    assert [p.title for p in sch.parts_in(Section.MINISTRY)] == [
        GENERIC_INDEXED_PART_TITLE,
        GENERIC_INDEXED_PART_TITLE,
        GENERIC_INDEXED_PART_TITLE,
    ]
    living = sch.parts_in(Section.LIVING)
    assert [p.kind for p in living] == [PartKind.STANDARD, PartKind.STANDARD, PartKind.CBS]
    assert [p.title for p in living if p.kind is PartKind.STANDARD] == [
        GENERIC_INDEXED_PART_TITLE,
        GENERIC_INDEXED_PART_TITLE,
    ]
    assert living[-1].title == CBS_TITLE
    assert living[-1].planned_seconds == 30 * 60


def test_weekend_default_parts():
    sch = build_default_schedule(_WEEK, MeetingType.WEEKEND)
    sections = [p.section for p in sch.parts]
    assert sections == [Section.PUBLIC_TALK, Section.WATCHTOWER]
    assert [p.title for p in sch.parts] == [PUBLIC_TALK_TITLE, WATCHTOWER_STUDY_TITLE]
    assert sch.parts[0].planned_seconds == 30 * 60
    assert sch.parts[1].planned_seconds == 60 * 60


@pytest.mark.parametrize("section", [Section.MINISTRY, Section.LIVING, Section.PUBLIC_TALK])
def test_planned_duration_only_changes_the_selected_part(section):
    meeting_type = MeetingType.WEEKEND if section is Section.PUBLIC_TALK else MeetingType.MIDWEEK
    schedule = build_default_schedule(_WEEK, meeting_type)
    part = schedule.parts_in(section)[0]
    others = {item.id: item.planned_seconds for item in schedule.parts if item is not part}

    assert set_part_seconds(part, 20 * 60)
    assert part.planned_seconds == 20 * 60
    assert {item.id: item.planned_seconds for item in schedule.parts if item is not part} == others
    assert set_part_seconds(part, 1)
    assert part.planned_seconds == 60
    assert set_part_seconds(part, MAX_PLANNED_PART_SECONDS + 60)
    assert part.planned_seconds == MAX_PLANNED_PART_SECONDS


def test_set_part_count_preserves_existing_parts_and_times():
    schedule = build_default_schedule(_WEEK, MeetingType.MIDWEEK)
    first, second, third = schedule.parts_in(Section.MINISTRY)
    assert set_part_seconds(second, 7 * 60)
    set_section_part_count(schedule, Section.MINISTRY, 5)
    ministry = schedule.parts_in(Section.MINISTRY)

    assert len(ministry) == 5
    assert ministry[:3] == [first, second, third]
    assert [part.planned_seconds for part in ministry] == [240, 420, 240, 240, 240]
    assert all(part.title == GENERIC_INDEXED_PART_TITLE for part in ministry)

    set_section_part_count(schedule, Section.MINISTRY, 2)
    assert schedule.parts_in(Section.MINISTRY) == [first, second]
    assert second.planned_seconds == 420
    assert schedule.parts_in(Section.LIVING)[-1].kind is PartKind.CBS


def test_set_living_part_count_preserves_cbs():
    sch = build_default_schedule(_WEEK, MeetingType.MIDWEEK)

    set_section_part_count(sch, Section.LIVING, 4)

    living = sch.parts_in(Section.LIVING)
    assert [p.kind for p in living] == [
        PartKind.STANDARD,
        PartKind.STANDARD,
        PartKind.STANDARD,
        PartKind.STANDARD,
        PartKind.CBS,
    ]
    assert configurable_count_for(sch, Section.LIVING) == 4
    assert [p.title for p in living if p.kind is PartKind.STANDARD] == [
        GENERIC_INDEXED_PART_TITLE,
        GENERIC_INDEXED_PART_TITLE,
        GENERIC_INDEXED_PART_TITLE,
        GENERIC_INDEXED_PART_TITLE,
    ]
    assert living[-1].title == CBS_TITLE
    assert living[-1].planned_seconds == 30 * 60


def test_set_treasures_part_count_uses_translatable_indexed_fallback():
    sch = build_default_schedule(_WEEK, MeetingType.MIDWEEK)

    set_section_part_count(sch, Section.TREASURES, 4)

    treasures = sch.parts_in(Section.TREASURES)
    assert [p.title for p in treasures[:3]] == [
        TREASURES_TALK_TITLE,
        SPIRITUAL_GEMS_TITLE,
        BIBLE_READING_TITLE,
    ]
    assert treasures[3].title == TREASURES_INDEXED_PART_TITLE


def test_set_weekend_part_count_uses_translatable_indexed_titles():
    sch = build_default_schedule(_WEEK, MeetingType.WEEKEND)

    set_section_part_count(sch, Section.PUBLIC_TALK, 2)
    set_section_part_count(sch, Section.WATCHTOWER, 2)

    assert [p.title for p in sch.parts_in(Section.PUBLIC_TALK)] == [
        PUBLIC_TALK_TITLE,
        PUBLIC_TALK_INDEXED_PART_TITLE,
    ]
    assert [p.title for p in sch.parts_in(Section.WATCHTOWER)] == [
        WATCHTOWER_STUDY_TITLE,
        WATCHTOWER_STUDY_INDEXED_PART_TITLE,
    ]


def test_state_machine_transitions_are_deterministic():
    state = TimerStateMachine()
    schedule = build_default_schedule(_WEEK, MeetingType.WEEKEND)
    first, second = schedule.parts
    state.set_schedule(schedule)

    assert state.start_part(first.id, now=100.0)
    assert first.started_at_epoch == 100.0
    assert state.start_part(second.id, now=145.0)
    assert first.state is PartState.STOPPED
    assert first.accumulated_seconds == 45.0
    assert second.started_at_epoch == 145.0

    assert state.stop_part(now=175.0)
    assert second.state is PartState.STOPPED
    assert second.accumulated_seconds == 30.0
    assert state.snapshot(now=200.0).active_part_id == second.id
    assert state.clear_stopped_part(second.id)
    assert not state.snapshot(now=200.0).active


def test_state_machine_ignores_invalid_transitions():
    state = TimerStateMachine()
    schedule = build_default_schedule(_WEEK, MeetingType.WEEKEND)
    part = schedule.parts[0]
    state.set_schedule(schedule)

    assert not state.start_part("missing", now=100.0)
    assert not state.stop_part(part.id, now=100.0)
    assert not state.reset_part("missing")
    assert not state.clear_stopped_part(part.id)


def test_state_machine_restores_running_part_and_canonical_title():
    state = TimerStateMachine()
    schedule = build_default_schedule(_WEEK, MeetingType.MIDWEEK)
    running = schedule.parts_in(Section.MINISTRY)[1]
    running.state = PartState.RUNNING
    running.started_at_epoch = 100.0

    state.set_schedule(schedule)
    snapshot = state.snapshot(now=160.0)

    assert snapshot.active_part_id == running.id
    assert snapshot.active_part_title == GENERIC_INDEXED_PART_TITLE
    assert snapshot.elapsed_seconds == 60.0


def test_elapsed_adjustments_correct_start_and_preserve_plan_across_overrun():
    state = TimerStateMachine()
    schedule = build_default_schedule(_WEEK, MeetingType.MIDWEEK)
    part = schedule.parts_in(Section.MINISTRY)[0]
    planned = [candidate.planned_seconds for candidate in schedule.parts]
    state.set_schedule(schedule)
    state.start_part(part.id, now=100.0)

    assert state.adjust_elapsed(part.id, part.planned_seconds, now=110.25)
    assert state.snapshot(now=110.25).overrun
    assert state.snapshot(now=110.25).remaining_seconds == -10.25
    assert state.adjust_elapsed(part.id, -60, now=120.5)
    assert state.snapshot(now=120.5).remaining_seconds == 39.5
    assert not state.snapshot(now=120.5).overrun
    assert part.first_started_epoch == 100.0 - part.planned_seconds + 60
    assert [candidate.planned_seconds for candidate in schedule.parts] == planned

    # Stopping or switching parts freezes the adjusted result exactly once.
    other = schedule.parts[0]
    state.start_part(other.id, now=130.75)
    assert part.state is PartState.STOPPED
    assert part.accumulated_seconds == part.planned_seconds - 29.25
    state.start_part(part.id, now=140.0)
    assert state.snapshot(now=140.0).elapsed_seconds == 0.0


@pytest.mark.parametrize("legacy_result", [False, True])
def test_elapsed_adjustment_cannot_cross_latest_recorded_end(legacy_result):
    schedule = build_default_schedule(_WEEK, MeetingType.MIDWEEK)
    current, earlier, previous = schedule.parts[:3]
    machine = TimerStateMachine()
    machine.set_schedule(schedule)
    assert machine.start_part(earlier.id, now=100.0)
    assert machine.stop_part(earlier.id, now=120.0)
    assert machine.start_part(previous.id, now=130.0)
    assert machine.stop_part(previous.id, now=160.0)
    if legacy_result:
        previous.actual_started_epoch = previous.actual_stopped_epoch = None

    # Chronology follows the recorded parts, even when a part is run out of order.
    assert machine.start_part(current.id, now=220.0)
    assert not machine.adjust_elapsed(current.id, 61, now=230.0)
    assert machine.adjust_elapsed(current.id, 60, now=230.0)
    assert current.first_started_epoch == 160.0

    restored = MeetingSchedule.from_dict(schedule.to_dict())
    machine.set_schedule(restored)
    assert not machine.adjust_elapsed(current.id, 1, now=240.0)
    assert machine.adjust_elapsed(current.id, -1, now=240.0)
    assert machine.adjust_elapsed(current.id, 1, now=241.0)
    assert machine.snapshot(now=242.0).elapsed_seconds == 82.0


@pytest.mark.parametrize("delta", [-60, 60])
def test_elapsed_adjustment_ignores_non_running_parts_and_missing_schedule(delta):
    state = TimerStateMachine()
    assert not state.adjust_elapsed("missing", delta, now=100.0)
    schedule = build_default_schedule(_WEEK, MeetingType.WEEKEND)
    part = schedule.parts[0]
    state.set_schedule(schedule)
    before = schedule.to_dict()
    assert not state.adjust_elapsed(part.id, delta, now=100.0)
    assert not state.adjust_elapsed("missing", delta, now=100.0)
    assert schedule.to_dict() == before
    state.start_part(part.id, now=100.0)
    state.stop_part(part.id, now=120.0)
    before = schedule.to_dict()
    assert not state.adjust_elapsed(part.id, delta, now=130.0)
    assert schedule.to_dict() == before


def test_elapsed_adjustment_noops_and_floor_do_not_delay_the_next_tick():
    state = TimerStateMachine()
    schedule = build_default_schedule(_WEEK, MeetingType.WEEKEND)
    part = schedule.parts[0]
    state.set_schedule(schedule)
    state.start_part(part.id, now=100.0)
    before = schedule.to_dict()
    assert not state.adjust_elapsed(part.id, 0, now=110.0)
    assert not state.adjust_elapsed(part.id, -60, now=100.0)
    assert schedule.to_dict() == before
    assert state.adjust_elapsed(part.id, -60, now=110.5)
    assert state.snapshot(now=110.5).elapsed_seconds == 0.0
    assert part.first_started_epoch == 110.5
    assert state.snapshot(now=111.75).elapsed_seconds == 1.25


@pytest.mark.parametrize("delta", [-1, 1])
def test_adjusted_duration_preserves_legacy_boundaries_after_restore(delta):
    state = TimerStateMachine()
    schedule = build_default_schedule(_WEEK, MeetingType.WEEKEND)
    part = schedule.parts[0]
    state.set_schedule(schedule)
    state.start_part(part.id, now=100.0)
    assert state.adjust_elapsed(part.id, delta, now=160.0)
    state.stop_part(part.id, now=280.0)

    restored = MeetingSchedule.from_dict(schedule.to_dict())
    assert restored.parts[0].first_started_epoch == 100.0 - delta
    assert restored.parts[0].finished_epoch == 280.0
    assert restored.parts[0].elapsed(300.0) == 180.0 + delta


def test_corrected_start_continues_to_match_elapsed_after_restoring_and_readjusting():
    state = TimerStateMachine()
    schedule = build_default_schedule(_WEEK, MeetingType.WEEKEND)
    part = schedule.parts[0]
    state.set_schedule(schedule)
    state.start_part(part.id, now=100.0)
    assert state.adjust_elapsed(part.id, 1, now=160.25)

    restored_schedule = MeetingSchedule.from_dict(schedule.to_dict())
    restored_part = restored_schedule.parts[0]
    restored = TimerStateMachine()
    restored.set_schedule(restored_schedule)
    assert restored_part.first_started_epoch == 99.0
    assert restored.snapshot(now=170.5).elapsed_seconds == 71.5
    assert restored.adjust_elapsed(part.id, -1, now=170.5)
    assert restored_part.first_started_epoch == 100.0
    assert restored.snapshot(now=170.5).elapsed_seconds == 70.5


def test_part_roundtrip_preserves_runstate():
    part = TimerPart.new(
        Section.LIVING,
        CBS_TITLE,
        30 * 60,
        kind=PartKind.CBS,
    )
    part.state = PartState.RUNNING
    part.started_at_epoch = 123456.0
    part.accumulated_seconds = 12.0
    restored = TimerPart.from_dict(part.to_dict())
    assert restored == part
    assert restored.kind is PartKind.CBS


def test_part_roundtrip_defaults_missing_kind_to_standard():
    part = TimerPart.new(Section.LIVING, "Part 1", 300)
    raw = part.to_dict()
    raw.pop("kind")

    restored = TimerPart.from_dict(raw)

    assert restored.kind is PartKind.STANDARD


def test_clock_config_roundtrip():
    cfg = ClockConfig(
        mode=ClockMode.ANALOG,
        analog_style=AnalogClockStyle.CLASSIC,
        hour_format_24h=False,
        show_ampm=True,
        show_seconds=False,
        direction=Direction.UP,
        part_timer_display=PartTimerDisplay.CLOCK_TIMER,
        text_scale_pct=75,
    )
    assert ClockConfig.from_dict(cfg.to_dict()) == cfg


def test_clock_config_defaults_to_signature_analog_style():
    assert ClockConfig().analog_style is AnalogClockStyle.SIGNATURE
    assert ClockConfig.from_dict({"mode": "analog"}).analog_style is AnalogClockStyle.SIGNATURE
    assert ClockConfig.from_dict({"mode": "analog"}).part_timer_display is PartTimerDisplay.TIMER


def test_clock_config_clamps_display_size():
    assert ClockConfig(text_scale_pct=5).clamped().text_scale_pct == 10
    assert ClockConfig(text_scale_pct=250).clamped().text_scale_pct == 100


def test_schedule_roundtrip():
    sch = build_default_schedule(_WEEK, MeetingType.MIDWEEK)
    restored = MeetingSchedule.from_dict(sch.to_dict())
    assert restored == sch


def test_normalize_schedule_adds_current_midweek_parts_to_unused_saved_schedule():
    sch = build_default_schedule(_WEEK, MeetingType.MIDWEEK)
    sch.parts = [
        p
        for p in sch.parts
        if p.section not in {Section.OPENING_COMMENTS, Section.CONCLUDING_COMMENTS}
        and p.kind is not PartKind.CBS
    ]

    changed = normalize_schedule(sch)

    living = sch.parts_in(Section.LIVING)
    assert changed
    assert sch.parts[0].section is Section.OPENING_COMMENTS
    assert sch.parts[0].title == OPENING_COMMENTS_TITLE
    assert sch.parts[0].planned_seconds == 60
    assert [p.kind for p in living] == [PartKind.STANDARD, PartKind.STANDARD, PartKind.CBS]
    assert living[-1].title == CBS_TITLE
    assert living[-1].planned_seconds == 30 * 60
    assert sch.parts[-1].section is Section.CONCLUDING_COMMENTS
    assert sch.parts[-1].title == CONCLUDING_COMMENTS_TITLE
    assert sch.parts[-1].planned_seconds == 3 * 60
    assert not normalize_schedule(sch)


def test_normalize_schedule_does_not_insert_current_midweek_parts_into_used_schedule():
    sch = build_default_schedule(_WEEK, MeetingType.MIDWEEK)
    sch.parts = [
        p
        for p in sch.parts
        if p.section not in {Section.OPENING_COMMENTS, Section.CONCLUDING_COMMENTS}
        and p.kind is not PartKind.CBS
    ]
    living = sch.parts_in(Section.LIVING)
    living[0].state = PartState.STOPPED
    living[0].first_started_epoch = 1_700_000_000.0
    living[0].accumulated_seconds = 45

    changed = normalize_schedule(sch)

    assert not changed
    assert [p.kind for p in sch.parts_in(Section.LIVING)] == [
        PartKind.STANDARD,
        PartKind.STANDARD,
    ]
    assert all(p.section is not Section.OPENING_COMMENTS for p in sch.parts)
    assert all(p.section is not Section.CONCLUDING_COMMENTS for p in sch.parts)


def test_normalize_schedule_can_fix_existing_cbs_metadata_after_timing():
    sch = build_default_schedule(_WEEK, MeetingType.MIDWEEK)
    cbs = sch.parts_in(Section.LIVING)[-1]
    cbs.kind = PartKind.STANDARD
    cbs.first_started_epoch = 1_700_000_000.0
    cbs.accumulated_seconds = 30
    cbs.state = PartState.STOPPED

    changed = normalize_schedule(sch)

    assert changed
    assert cbs.kind is PartKind.CBS
    assert cbs.state is PartState.STOPPED
    assert cbs.first_started_epoch == 1_700_000_000.0
    assert cbs.accumulated_seconds == 30


def test_schedule_has_timing_data_detects_live_and_historical_state():
    sch = build_default_schedule(_WEEK, MeetingType.MIDWEEK)
    assert not schedule_has_timing_data(sch)

    sch.parts[0].first_started_epoch = 1_700_000_000.0
    assert schedule_has_timing_data(sch)

    sch.parts[0].first_started_epoch = None
    sch.parts[0].accumulated_seconds = 0.5
    assert schedule_has_timing_data(sch)

    sch.parts[0].accumulated_seconds = 0.0
    sch.parts[0].started_at_epoch = 1_700_000_000.0
    assert schedule_has_timing_data(sch)

    sch.parts[0].started_at_epoch = None
    sch.parts[0].state = PartState.RUNNING
    assert schedule_has_timing_data(sch)


def test_snapshot_roundtrip_preserves_canonical_display_fields():
    from solin.features.timer.models import TimerSnapshot

    snap = TimerSnapshot(
        active=True,
        wall_clock_epoch=1_700_000_000.25,
        direction=Direction.DOWN,
        active_part_id="part-1",
        active_part_title="Demo",
        active_section=Section.TREASURES,
        planned_seconds=5,
        elapsed_seconds=3,
        remaining_seconds=2,
        state=PartState.STOPPED,
    )

    restored = TimerSnapshot.from_dict(snap.to_dict())

    assert restored == snap
    assert restored.display_seconds() == 3


def test_is_part_duration_editable_respects_part_state_even_for_single_part_sections():
    from solin.features.timer.schedule_factory import is_part_duration_editable

    sch = build_default_schedule(_WEEK, MeetingType.MIDWEEK)
    opening = sch.parts[0]
    ministry_parts = sch.parts_in(Section.MINISTRY)
    living_parts = sch.parts_in(Section.LIVING)
    cbs = next(p for p in living_parts if p.kind is PartKind.CBS)

    assert is_part_duration_editable(opening) is True
    assert all(is_part_duration_editable(p) for p in ministry_parts)
    assert is_part_duration_editable(cbs) is True

    # Running and stopped parts cannot have their planned duration altered.
    opening.state = PartState.RUNNING
    assert is_part_duration_editable(opening) is False
    opening.state = PartState.STOPPED
    assert is_part_duration_editable(opening) is False
    opening.state = PartState.IDLE
    assert is_part_duration_editable(opening) is True

    set_section_part_count(sch, Section.LIVING, 1)
    living_after = sch.parts_in(Section.LIVING)
    single_living = next(p for p in living_after if p.kind is not PartKind.CBS)
    cbs_after = next(p for p in living_after if p.kind is PartKind.CBS)
    assert is_part_duration_editable(single_living) is True
    assert is_part_duration_editable(cbs_after) is True

    set_section_part_count(sch, Section.MINISTRY, 1)
    assert is_part_duration_editable(sch.parts_in(Section.MINISTRY)[0]) is True
    set_section_part_count(sch, Section.MINISTRY, 2)
    assert all(is_part_duration_editable(p) for p in sch.parts_in(Section.MINISTRY))


def test_normalize_timer_title_rejects_unicode_line_separators():
    from solin.features.timer.models import normalize_timer_title

    assert normalize_timer_title("  Opening Remarks  ") == "Opening Remarks"
    for bad in ("Line\nBreak", "Line\rBreak", "Line\u2028Break", "Line\u2029Break", "Line\u0085Break"):
        with pytest.raises(ValueError):
            normalize_timer_title(bad)


@pytest.mark.parametrize(
    "invalid",
    [
        {"state": "running", "started_at_epoch": None},
        {"state": "running", "started_at_epoch": float("inf")},
        {"state": "stopped", "accumulated_seconds": -1},
        {"first_started_epoch": float("nan")},
    ],
)
def test_invalid_persisted_progress_is_rejected_before_restoring_an_anchor(invalid):
    raw = build_default_schedule(_WEEK, MeetingType.WEEKEND).to_dict()
    raw["parts"][0].update(invalid)
    with pytest.raises(ValueError):
        MeetingSchedule.from_dict(raw)


@pytest.mark.parametrize("duplicate_id", [False, True])
def test_meeting_restore_requires_unambiguous_active_part(duplicate_id):
    raw = build_default_schedule(_WEEK, MeetingType.WEEKEND).to_dict()
    first, second = raw["parts"]
    first.update(state="running", started_at_epoch=100)
    if duplicate_id:
        second["id"] = first["id"]
    else:
        second.update(state="running", started_at_epoch=110)
    with pytest.raises(ValueError):
        MeetingSchedule.from_dict(raw)
