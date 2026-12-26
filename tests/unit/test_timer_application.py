from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime, timedelta
from sqlite3 import OperationalError

import pytest

from solin.features.meetings.model import Meeting, Schedule
from solin.features.timer.application import (
    AssignmentAutofillScope,
    DetectedMeetingPart,
    TimerSession,
)
from solin.features.timer.custom_schedule import TimerDurationBudgetError, TimerOperationError
from solin.features.timer.models import (
    AssignmentSetup,
    ClockConfig,
    ClockMode,
    CustomTimerSchedule,
    Direction,
    MeetingSchedule,
    MeetingType,
    PartKind,
    PartState,
    Section,
)
from solin.features.timer.pacing_models import PacingMode, PacingWindow
from solin.features.timer.schedule_factory import build_default_schedule, configurable_parts_in
from solin.features.timer.state_machine import TimerStateMachine

_WEEK = date(2026, 6, 1)


class _Repository:
    def __init__(self) -> None:
        self.clock_config = ClockConfig(
            mode=ClockMode.ANALOG,
            text_scale_pct=250,
            freeze_seconds=-10,
        )
        self.timer_visible = True
        self.pacing_mode = PacingMode.OFF
        self.last_meeting_type = MeetingType.MIDWEEK
        self.schedules: dict[tuple[date, MeetingType], MeetingSchedule] = {}
        self.saved_clock_configs: list[ClockConfig] = []
        self.saved_meeting_types: list[MeetingType] = []
        self.saved_schedules: list[MeetingSchedule] = []

    def load_clock_config(self) -> ClockConfig:
        return self.clock_config

    def save_clock_config(self, config: ClockConfig) -> None:
        self.saved_clock_configs.append(config)
        self.clock_config = config

    def load_pacing_mode(self) -> PacingMode:
        return self.pacing_mode

    def save_pacing_mode(self, mode: PacingMode) -> None:
        self.pacing_mode = mode

    def get_timer_visible(self) -> bool:
        return self.timer_visible

    def set_timer_visible(self, visible: bool) -> None:
        self.timer_visible = visible

    def load_last_meeting_type(self) -> MeetingType:
        return self.last_meeting_type

    def save_last_meeting_type(self, meeting_type: MeetingType) -> None:
        self.saved_meeting_types.append(meeting_type)
        self.last_meeting_type = meeting_type

    def load_schedule(
        self,
        week_monday: date,
        meeting_type: MeetingType,
    ) -> MeetingSchedule | None:
        return self.schedules.get((week_monday, meeting_type))

    def save_schedule(self, schedule: MeetingSchedule) -> None:
        self.saved_schedules.append(schedule)
        self.schedules[(date.fromisoformat(schedule.week_monday), schedule.meeting_type)] = deepcopy(schedule)


def test_timer_session_loads_context_and_clamps_clock_config() -> None:
    repo = _Repository()
    persisted = build_default_schedule(_WEEK, MeetingType.MIDWEEK)
    repo.schedules[(_WEEK, MeetingType.MIDWEEK)] = persisted

    session = TimerSession(repo, current_week_monday=_WEEK)

    assert session.week_monday == _WEEK
    assert session.is_current_week
    assert session.meeting_type is MeetingType.MIDWEEK
    assert session.schedule is persisted
    assert session.clock_config.text_scale_pct == 100
    assert session.clock_config.freeze_seconds == 0


def test_timer_session_switches_week_and_meeting_type_through_repository() -> None:
    repo = _Repository()
    next_week = date(2026, 6, 8)
    weekend = build_default_schedule(next_week, MeetingType.WEEKEND)
    repo.schedules[(next_week, MeetingType.WEEKEND)] = weekend
    session = TimerSession(repo, current_week_monday=_WEEK)

    session.next_week()
    assert session.week_monday == next_week
    assert not session.is_current_week

    assert session.set_meeting_type(MeetingType.WEEKEND)
    assert session.meeting_type is MeetingType.WEEKEND
    assert session.schedule is weekend
    assert repo.saved_meeting_types == [MeetingType.WEEKEND]

    assert session.go_to_current_week(_WEEK) == -1
    assert session.week_monday == _WEEK
    assert session.is_current_week


def test_timer_session_persists_schedule_edits_only_for_idle_parts() -> None:
    repo = _Repository()
    session = TimerSession(repo, current_week_monday=_WEEK)
    part = session.schedule.parts_in(Section.MINISTRY)[0]
    original_seconds = part.planned_seconds

    assert session.adjust_part(part.id, 60)
    assert part.planned_seconds == original_seconds + 60
    assert repo.saved_schedules[-1] is session.schedule

    saved_count = len(repo.saved_schedules)
    part.state = PartState.RUNNING

    assert not session.set_part_seconds(part.id, 60)
    assert len(repo.saved_schedules) == saved_count


def test_timer_session_updates_clock_and_visibility_through_repository() -> None:
    repo = _Repository()
    session = TimerSession(repo, current_week_monday=_WEEK)

    assert session.update_clock("unknown", "ignored") is None
    assert repo.saved_clock_configs == []

    config = session.update_clock("direction", Direction.UP.value)
    assert config is not None
    assert config.direction is Direction.UP
    assert repo.saved_clock_configs == [config]

    assert session.timer_visible() is True
    session.set_timer_visible(False)
    assert session.timer_visible() is False


def _detected_parts() -> list[DetectedMeetingPart]:
    return [
        DetectedMeetingPart(section, kind, seconds, f"Workbook {section.value} {number}")
        for section, kind, durations in [
            (Section.OPENING_COMMENTS, PartKind.STANDARD, (120,)),
            (Section.TREASURES, PartKind.STANDARD, (660, 540, 240)),
            (Section.MINISTRY, PartKind.STANDARD, (180, 240, 300, None)),
            (Section.LIVING, PartKind.STANDARD, (900,)),
            (Section.LIVING, PartKind.CBS, (1500,)),
            (Section.CONCLUDING_COMMENTS, PartKind.STANDARD, (240,)),
        ]
        for number, seconds in enumerate(durations, start=1)
    ]


@pytest.mark.parametrize("scope", list(AssignmentAutofillScope))
def test_autofill_applies_only_enabled_parts_and_persists_once(scope) -> None:
    repo = _Repository()
    session = TimerSession(repo, _WEEK)
    before = session.schedule.to_dict()
    ministry_ids = [part.id for part in session.schedule.parts_in(Section.MINISTRY)]

    applied = session.apply_detected_assignments(
        _WEEK,
        _detected_parts(),
        scope,
        workbook_language="E",
    )

    if scope is AssignmentAutofillScope.OFF:
        assert not applied
        assert session.schedule.to_dict() == before
        assert repo.saved_schedules == []
        return

    assert applied
    schedule = session.schedule
    assert repo.saved_schedules == [schedule]
    assert isinstance(schedule, MeetingSchedule)
    assert schedule.assignment_setup is AssignmentSetup.DETECTED
    assert not session.can_autofill_assignments(_WEEK)
    ministry = schedule.parts_in(Section.MINISTRY)
    assert [p.id for p in ministry[:3]] == ministry_ids
    assert [p.planned_seconds for p in ministry] == [180, 240, 300, 240]
    assert [p.planned_seconds for p in configurable_parts_in(schedule, Section.LIVING)] == [900]
    assert [p.effective_title for p in ministry] == [
        part.title for part in _detected_parts() if part.section is Section.MINISTRY
    ]
    extended = scope is AssignmentAutofillScope.ALL_MIDWEEK_DURATIONS
    assert schedule.parts_in(Section.LIVING)[-1].planned_seconds == (1500 if extended else 1800)
    assert schedule.parts_in(Section.TREASURES)[0].planned_seconds == (660 if extended else 600)
    assert schedule.parts[0].planned_seconds == (120 if extended else 60)
    assert schedule.parts[-1].planned_seconds == (240 if extended else 180)


@pytest.mark.parametrize("change", ["none", "duration", "count", "live"])
def test_legacy_autofill_checks_schedule_values_and_timing_without_ids(change) -> None:
    repo = _Repository()
    original = build_default_schedule(_WEEK, MeetingType.MIDWEEK)
    if change == "duration":
        original.parts[0].planned_seconds += 60
    elif change == "count":
        original.parts.pop(4)
    elif change == "live":
        original.parts[0].state = PartState.STOPPED
        original.parts[0].accumulated_seconds = 32
    legacy = original.to_dict()
    legacy.pop("assignment_setup")
    repo.schedules[(_WEEK, MeetingType.MIDWEEK)] = MeetingSchedule.from_dict(legacy)

    session = TimerSession(repo, _WEEK)

    assert session.can_autofill_assignments(_WEEK) is (change == "none")


def test_an_already_detected_week_backfills_titles_without_changing_its_schedule() -> None:
    repo = _Repository()
    saved = build_default_schedule(_WEEK, MeetingType.MIDWEEK)
    saved.assignment_setup = AssignmentSetup.DETECTED
    repo.schedules[(_WEEK, MeetingType.MIDWEEK)] = MeetingSchedule.from_dict(saved.to_dict())
    session = TimerSession(repo, _WEEK)
    before = [(part.id, part.planned_seconds) for part in session.schedule.parts]
    detected = _detected_parts()

    assert session.needs_workbook(_WEEK, "E")
    assert session.apply_detected_assignments(
        _WEEK,
        detected,
        AssignmentAutofillScope.VARIABLE_SECTIONS,
        workbook_language="E",
    )
    assert [(part.id, part.planned_seconds) for part in session.schedule.parts] == before
    assert session.schedule.parts[0].effective_title == detected[0].title
    # This fixture has a different number of ministry assignments than the saved week.
    assert all(part.workbook_title is None for part in session.schedule.parts_in(Section.MINISTRY))
    assert not session.needs_workbook(_WEEK, "E")


def test_autofill_is_ineligible_in_the_past_or_for_weekend() -> None:
    repo = _Repository()
    session = TimerSession(repo, _WEEK)
    assert session.can_autofill_assignments(_WEEK)
    session.previous_week()
    assert not session.can_autofill_assignments(_WEEK)
    session.next_week()
    session.next_week()
    assert session.can_autofill_assignments(_WEEK)
    assert not session.can_autofill_assignments(_WEEK + timedelta(weeks=2))
    assert session.set_meeting_type(MeetingType.WEEKEND)
    assert not session.can_autofill_assignments(_WEEK)


def test_unknown_part_count_does_not_partially_apply_or_prevent_retry() -> None:
    repo = _Repository()
    session = TimerSession(repo, _WEEK)
    before = session.schedule.to_dict()
    detected = [part for part in _detected_parts() if part.section is not Section.LIVING]

    assert not session.apply_detected_assignments(
        _WEEK,
        detected,
        AssignmentAutofillScope.VARIABLE_SECTIONS,
        workbook_language="E",
    )
    assert session.schedule.to_dict() == before
    assert repo.saved_schedules == []
    assert session.can_autofill_assignments(_WEEK)


def test_manual_edits_protect_week_even_after_values_are_restored() -> None:
    repo = _Repository()
    session = TimerSession(repo, _WEEK)
    part = session.schedule.parts[0]
    planned = part.planned_seconds
    assert not session.set_part_seconds(part.id, planned)
    assert session.can_autofill_assignments(_WEEK)
    assert session.set_part_seconds(part.id, planned + 60)
    assert session.set_part_seconds(part.id, planned)
    persisted = MeetingSchedule.from_dict(session.schedule.to_dict())
    repo.schedules[(_WEEK, MeetingType.MIDWEEK)] = persisted

    restored = TimerSession(repo, _WEEK)

    assert not restored.can_autofill_assignments(_WEEK)


def test_meeting_part_edit_is_atomic_and_increments_revision_once(monkeypatch) -> None:
    repo = _Repository()
    session = TimerSession(repo, current_week_monday=_WEEK)
    part = next(p for p in session.schedule.parts if p.planned_seconds >= 120)
    original = (part.title_override, part.planned_seconds)
    revision = session.meeting_revision
    for invalid in (0, 86400, 80000):
        with pytest.raises(TimerOperationError):
            session.edit_part(part.id, "Invalid edit", invalid)
        assert (part.title_override, part.planned_seconds) == original
        assert session.meeting_revision == revision
        assert repo.saved_schedules == []

    def failed_write(_schedule):
        raise OSError("storage unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(repo, "save_schedule", failed_write)
        with pytest.raises(OSError):
            session.edit_part(part.id, "Failed edit", original[1] - 60)
    assert (part.title_override, part.planned_seconds) == original
    assert session.meeting_revision == revision
    assert session.edit_part(part.id, "New title", original[1] - 60)
    assert (part.title_override, part.planned_seconds) == ("New title", original[1] - 60)
    assert session.meeting_revision == revision + 1
    assert len(repo.saved_schedules) == 1
    with monkeypatch.context() as patch:
        patch.setattr(repo, "save_schedule", failed_write)
        with pytest.raises(OSError):
            session.edit_part(part.id, None, original[1], restore_title=True)
    assert (part.title_override, part.planned_seconds) == ("New title", original[1] - 60)
    assert session.meeting_revision == revision + 1
    assert session.edit_part(part.id, None, original[1], restore_title=True)
    assert (part.title_override, part.planned_seconds) == (None, original[1])


def test_viewed_week_does_not_redefine_current_week():
    actual = _WEEK + timedelta(weeks=1)
    session = TimerSession(
        _Repository(),
        _WEEK,
        current_week=lambda: actual,
        meeting_schedule=lambda: Schedule(weekend=Meeting(0, "10:00")),
    )
    assert not session.is_current_week
    assert session.set_meeting_type(MeetingType.WEEKEND)
    assert session.schedule.pacing_window is None
    session.next_week()
    assert session.is_current_week
    window = session.schedule.pacing_window
    assert window and (window.start_time, window.end_time) == ("10:00", "11:45")


def test_meeting_window_follows_profile_only_until_start_and_after_last_reset():
    repo = _Repository()
    profile: Schedule | None = Schedule(midweek=Meeting(3, "19:30"))

    def reopen():
        return TimerSession(repo, _WEEK, meeting_schedule=lambda: profile)

    session = reopen()
    original = PacingWindow("19:30", "21:15")
    assert session.schedule.pacing_window == original
    machine = TimerStateMachine()
    machine.set_schedule(session.schedule)
    part = session.schedule.parts_in(Section.MINISTRY)[-1]
    now = datetime(2026, 6, 3, 19, 45).timestamp()
    assert machine.commit_transition(
        lambda: machine.start_part(part.id, now=now), session.record_schedule_change
    )
    with pytest.raises(TimerOperationError):
        session.set_section_count(Section.MINISTRY, 1)
    with pytest.raises(TimerOperationError):
        session.next_week()
    assert machine.commit_transition(lambda: machine.stop_part(now=now + 30), session.record_schedule_change)
    profile = Schedule(midweek=Meeting(3, "20:00"))
    session = reopen()
    assert session.schedule.pacing_window == original
    machine.set_schedule(session.schedule)
    saves = len(repo.saved_schedules)
    assert machine.commit_transition(lambda: machine.reset_part(part.id), session.record_schedule_change)
    assert len(repo.saved_schedules) == saves + 1
    assert reopen().schedule.pacing_window == PacingWindow("20:00", "21:45")
    profile = None
    assert session.refresh_meeting_window()
    assert reopen().schedule.pacing_window is None


def test_historical_over_budget_meeting_can_only_reduce_duration():
    repo = _Repository()
    saved = build_default_schedule(_WEEK, MeetingType.MIDWEEK)
    first, second = saved.parts[:2]
    first.state = PartState.STOPPED
    first.accumulated_seconds = 120
    first.run_target_seconds = 90
    second.planned_seconds = 7000
    repo.schedules[(_WEEK, MeetingType.MIDWEEK)] = saved
    session = TimerSession(repo, _WEEK, meeting_schedule=lambda: Schedule(midweek=Meeting(3, "19:30")))
    assert session.set_part_seconds(second.id, 6900)
    with pytest.raises(TimerDurationBudgetError):
        session.set_part_seconds(second.id, 7000)
    assert second.planned_seconds == 6900
    assert session.set_part_seconds(second.id, 600)
    assert session.schedule.pacing_window is None
    assert first.accumulated_seconds == 120 and first.effective_seconds == 90


def test_over_budget_workbook_leaves_the_week_available_for_retry():
    repo = _Repository()
    session = TimerSession(repo, _WEEK)
    detected = _detected_parts()
    detected.append(DetectedMeetingPart(Section.LIVING, PartKind.STANDARD, 2000, "Extra"))
    assert not session.apply_detected_assignments(
        _WEEK, detected, AssignmentAutofillScope.VARIABLE_SECTIONS, workbook_language="E"
    )
    assert session.can_autofill_assignments(_WEEK)
    assert not repo.saved_schedules


class _CustomRepository:
    def __init__(self) -> None:
        self.schedules: dict[str, CustomTimerSchedule] = {}
        self.selection: str | None = None

    def list_schedules(self) -> tuple[CustomTimerSchedule, ...]:
        return deepcopy(tuple(self.schedules.values()))

    def save_schedule(self, schedule: CustomTimerSchedule) -> None:
        self.schedules[schedule.id] = deepcopy(schedule)

    def load_schedule(self, schedule_id: str) -> CustomTimerSchedule | None:
        return deepcopy(self.schedules.get(schedule_id))

    def delete_schedule(self, schedule_id: str) -> None:
        del self.schedules[schedule_id]

    def load_selection(self) -> str | None:
        return self.selection

    def save_selection(self, schedule_id: str | None) -> None:
        self.selection = schedule_id


def test_live_save_preserves_adjusted_anchors_and_failed_switch_keeps_active_part(monkeypatch):
    repo = _Repository()
    custom = _CustomRepository()
    session = TimerSession(repo, _WEEK, custom)
    schedule = session.create_custom_schedule(
        "Talks", first_part_title="One", first_part_seconds=10, select=True
    )
    assert session.edit_custom_schedule(
        schedule.id, schedule.revision, "add_part", title="Two", planned_seconds=50
    )
    assert isinstance(session.schedule, CustomTimerSchedule)
    first, second = session.schedule.parts
    machine = TimerStateMachine()
    machine.set_schedule(session.schedule)
    assert machine.commit_transition(
        lambda: machine.start_part(first.id, now=10), session.record_schedule_change
    )
    assert machine.commit_transition(
        lambda: machine.adjust_elapsed(first.id, 3, now=15.5), session.record_schedule_change
    )
    session = TimerSession(repo, _WEEK, custom)
    machine.set_schedule(session.schedule)
    assert machine.snapshot(now=20).elapsed_seconds == 13
    assert machine.snapshot(now=20).overrun
    assert isinstance(session.schedule, CustomTimerSchedule)
    with pytest.raises(TimerOperationError):
        session.select_meeting_schedule()
    with pytest.raises(TimerOperationError):
        session.delete_custom_schedule(schedule.id, session.schedule.revision, replace_active=True)
    before = custom.load_schedule(schedule.id)

    def fail(_schedule):
        raise OperationalError("write failed")

    with monkeypatch.context() as patch:
        patch.setattr(custom, "save_schedule", fail)
        with pytest.raises(OperationalError):
            machine.commit_transition(
                lambda: machine.start_part(second.id, now=21), session.record_schedule_change
            )
    assert session.schedule == before
    assert machine.snapshot(now=22).active_part_id == first.id
    assert machine.commit_transition(lambda: machine.stop_part(now=22), session.record_schedule_change)
    assert isinstance(session.schedule, CustomTimerSchedule)
    duplicate = session.duplicate_custom_schedule(schedule.id, "Copy", session.schedule.revision)
    assert duplicate.parts[0].id != first.id
    assert duplicate.parts[0].state is PartState.IDLE and duplicate.pacing_run is None
    assert session.delete_custom_schedule(schedule.id, session.schedule.revision, replace_active=True)
    assert TimerSession(repo, _WEEK, custom).schedule == duplicate
    assert session.delete_custom_schedule(duplicate.id, duplicate.revision, replace_active=True)
    assert custom.selection is None
    assert isinstance(TimerSession(repo, _WEEK, custom).schedule, MeetingSchedule)


def test_stale_revision_and_invalid_edits_leave_custom_schedule_untouched():
    custom = _CustomRepository()
    session = TimerSession(_Repository(), _WEEK, custom)
    initial = session.create_custom_schedule(
        "Talks", first_part_title="One", first_part_seconds=120, select=True
    )
    part_id = initial.parts[0].id
    assert session.edit_part(part_id, "Updated", 180)
    saved = custom.load_schedule(initial.id)
    assert saved and saved.revision == initial.revision + 1
    with pytest.raises(TimerOperationError) as stale:
        session.edit_custom_schedule(initial.id, initial.revision, "delete_part", part_id=part_id)
    assert stale.value.code == "schedule_stale"
    with pytest.raises(TimerOperationError):
        session.edit_part(part_id, "Rejected", 86400)
    assert session.schedule == saved == custom.load_schedule(initial.id)


def test_extended_custom_window_still_respects_frozen_budget_until_reset():
    custom = _CustomRepository()
    repo = _Repository()
    session = TimerSession(repo, _WEEK, custom)
    schedule = session.create_custom_schedule(
        "Talks", first_part_title="One", first_part_seconds=120, select=True
    )
    session.edit_custom_schedule(schedule.id, schedule.revision, "add_part", title="Two", planned_seconds=120)
    assert isinstance(session.schedule, CustomTimerSchedule)
    first, second = session.schedule.parts
    session.replace_custom_timing_settings(
        schedule.id, session.schedule.revision, start_time="19:30", end_time="19:34"
    )
    machine = TimerStateMachine()
    machine.set_schedule(session.schedule)
    now = datetime(2026, 6, 3, 19, 30).timestamp()
    machine.commit_transition(lambda: machine.start_part(first.id, now=now), session.record_schedule_change)
    machine.commit_transition(lambda: machine.stop_part(now=now + 120), session.record_schedule_change)
    session = TimerSession(repo, _WEEK, custom)
    assert isinstance(session.schedule, CustomTimerSchedule)
    session.replace_custom_timing_settings(
        schedule.id, session.schedule.revision, start_time="19:30", end_time="19:45"
    )
    with pytest.raises(TimerDurationBudgetError) as error:
        session.set_part_seconds(second.id, 720)
    assert error.value.available_seconds == 240
    machine.set_schedule(session.schedule)
    assert machine.commit_transition(machine.reset_all, session.record_schedule_change)
    assert session.set_part_seconds(second.id, 720)
