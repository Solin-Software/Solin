"""One operator command per SQLite transaction on the profile storage worker."""

import sqlite3
from dataclasses import dataclass, replace
from datetime import date

from ..meetings.model import Schedule
from . import commands as cmd
from .application import TimerSession
from .custom_schedule import TimerDurationBudgetError, TimerOperationError
from .models import CustomTimerSchedule, MeetingSchedule, MeetingType, PartState
from .pacing import DEFAULT_ALLOW_PACING_EXTENSION
from .pacing_models import PacingMode
from .snapshots import Anchor, Plan, ScheduleInfo, capture_entries
from .state_machine import TimerStateMachine
from .storage import TimerStore


@dataclass(frozen=True, slots=True)
class TimerRequest:
    profile_id: str
    week: date
    current_week: date
    schedule: Schedule | None
    language: str
    now: float
    command: cmd.Command | cmd.ApplyWorkbook | None = None
    revision: int | None = None
    previous: Anchor | None = None
    allow_extension: bool = DEFAULT_ALLOW_PACING_EXTENSION


@dataclass(frozen=True, slots=True)
class TimerResult:
    request: TimerRequest
    plan: Plan | None = None
    anchor: Anchor | None = None
    error: str = ""
    message: str = ""
    available_seconds: int | None = None
    requested_seconds: int | None = None
    created_schedule_id: str | None = None


def _transition(machine: TimerStateMachine, session: TimerSession, command: cmd.Run, now: float) -> None:
    part_id = command.part_id
    match command.action:
        case "start" if part_id:
            changed = machine.start_part(
                part_id, now=now, automatic=session.pacing_mode is PacingMode.AUTOMATIC
            )
        case "stop":
            changed = machine.stop_part(part_id, now=now)
        case "adjust" if part_id and type(command.delta) is int:
            changed = machine.adjust_elapsed(part_id, command.delta, now=now)
        case "reset" if part_id:
            changed = machine.reset_part(part_id, now=now)
        case "reset_all" if part_id is None:
            changed = machine.reset_all()
        case _:
            raise TimerOperationError("invalid", "Invalid timer transition.")
    if not changed:
        raise TimerOperationError("blocked", "The part cannot make this transition.")
    session.record_schedule_change()


def _apply(session: TimerSession, store: TimerStore, request: TimerRequest) -> str | None:
    match request.command:
        case cmd.Week("previous"):
            session.previous_week()
        case cmd.Week("next"):
            session.next_week()
        case cmd.Week("current"):
            session.go_to_current_week(request.current_week)
        case cmd.SelectMeeting(kind) if isinstance(kind, MeetingType):
            session.select_meeting_schedule()
            session.set_meeting_type(kind)
        case cmd.EditPart() as edit:
            session.edit_part(edit.part_id, edit.title, edit.seconds, restore_title=edit.restore_title)
        case cmd.ResizeSection(section, count):
            if not session.set_section_count(section, count):
                raise TimerOperationError("blocked", "The number of parts cannot be changed.")
        case cmd.CreateSchedule() as new:
            return session.create_custom_schedule(
                new.title,
                first_part_title=new.first_part_title,
                first_part_seconds=new.first_part_seconds,
                select=new.select,
            ).id
        case cmd.CustomSchedule("select", key, revision):
            session.select_custom_schedule(key, expected_revision=revision)
        case cmd.CustomSchedule("duplicate", key, revision, title, select_copy):
            return session.duplicate_custom_schedule(key, title, revision, select=select_copy).id
        case cmd.CustomSchedule("delete", key, revision, replace_active=allow):
            session.delete_custom_schedule(key, revision, replace_active=allow)
        case cmd.EditSchedule(key, revision, action, values):
            session.edit_custom_schedule(key, revision, action, **values)
        case cmd.ReplaceEntries(key, revision, entries):
            session.replace_custom_schedule_entries(key, revision, entries)
        case cmd.SetTiming() as timing:
            session.replace_custom_timing_settings(
                timing.schedule_id,
                timing.revision,
                start_time=timing.start_time,
                end_time=timing.end_time,
                untracked_seconds=timing.untracked_seconds,
                update_untracked=timing.update_untracked,
                weights=timing.weights,
                before_parts=timing.before_parts,
                closing_seconds=timing.closing_seconds,
                update_closing=timing.update_closing,
            )
        case cmd.SetClock(key, value):
            if session.update_clock(key, value) is None:
                raise TimerOperationError("invalid", "Invalid clock preference.")
        case cmd.SetVisible(visible) if type(visible) is bool:
            session.set_timer_visible(visible)
        case cmd.SetPacing(mode):
            session.set_pacing_mode(mode)
        case cmd.SetCountdown(settings):
            store.save_countdown(settings.normalized())
        case cmd.ApplyWorkbook(parts, scope):
            session.apply_detected_assignments(
                request.current_week, parts, scope, workbook_language=request.language
            )
        case None:
            return
        case _:
            raise TimerOperationError("invalid", "Unknown timer command.")


def _capture_anchor(machine: TimerStateMachine, session: TimerSession, request: TimerRequest) -> Anchor:
    sample = machine.snapshot(now=request.now)
    if sample.state is PartState.STOPPED:
        return Anchor(sample, None, 0, request.now + session.clock_config.freeze_seconds)
    if sample.active_part_id:
        part = session.schedule.part_by_id(sample.active_part_id)
        assert part is not None
        return Anchor(sample, part.started_at_epoch, part.accumulated_seconds, None)

    # A preference edit must neither restart nor discard a pending result hold.
    previous = request.previous
    if previous and previous.hold_until and previous.hold_until > request.now:
        held = previous.timer
        if (
            held.active_part_id
            and (part := session.schedule.part_by_id(held.active_part_id))
            and part.state is PartState.STOPPED
        ):
            return replace(
                previous,
                timer=replace(held, direction=sample.direction, active_part_title=part.effective_title),
            )
    return Anchor(sample, None, 0, None)


def execute(db: sqlite3.Connection, request: TimerRequest) -> TimerResult:
    """Caller commits before publishing the receipt. Failed candidates are discarded."""
    if request.command is None or isinstance(request.command, cmd.Run):
        return _execute(db, request)

    # Opening a schedule can itself persist a new pacing window. Roll back the
    # whole edit before returning structured validation details to the caller.
    db.execute("SAVEPOINT timer_edit")
    try:
        return _execute(db, request)
    except TimerOperationError as error:
        db.execute("ROLLBACK TO timer_edit")
        budget = error if isinstance(error, TimerDurationBudgetError) else None
        return TimerResult(
            request,
            error=error.code,
            message=str(error),
            available_seconds=budget.available_seconds if budget else None,
            requested_seconds=budget.requested_seconds if budget else None,
        )
    finally:
        db.execute("RELEASE timer_edit")


def _execute(db: sqlite3.Connection, request: TimerRequest) -> TimerResult:
    store = TimerStore(db, request.profile_id)
    if request.revision is not None and request.revision != store.revision():
        raise TimerOperationError("schedule_stale", "Reload the timer before editing.")
    changes = db.total_changes
    session = TimerSession(
        store,
        request.week,
        store.custom,
        meeting_schedule=lambda: request.schedule,
        current_week=lambda: request.current_week,
    )
    machine = TimerStateMachine(allow_pacing_extension=request.allow_extension)
    created_id = None
    if isinstance(request.command, cmd.Run):
        machine.set_schedule(session.schedule)
        _transition(machine, session, request.command, request.now)
    else:
        created_id = _apply(session, store, request)
        machine.set_schedule(session.schedule)
    machine.set_direction(session.clock_config.direction)

    schedule = session.schedule
    # Persist the generated identities once. Later commands rehydrate by key.
    if isinstance(schedule, MeetingSchedule) and not store.has_meeting(
        session.week_monday, session.meeting_type
    ):
        store.save_schedule(schedule)
    if db.total_changes != changes:
        store.bump_revision()
    pacing = machine.pacing_state(session.pacing_mode, request.now)
    plan = Plan(
        revision=store.revision(),
        week=session.week_monday,
        meeting=session.meeting_type,
        custom=ScheduleInfo(schedule.id, schedule.title, schedule.revision)
        if isinstance(schedule, CustomTimerSchedule)
        else None,
        catalog=tuple(ScheduleInfo(*row) for row in store.custom.catalog()),
        entries=capture_entries(schedule, paced=pacing.projection is not None),
        window=schedule.pacing_window,
        run=schedule.pacing_run,
        pacing=pacing,
        clock=session.clock_config,
        visible=session.timer_visible(),
        countdown=store.load_countdown(),
        workbook_language=request.language
        if session.needs_workbook(request.current_week, request.language)
        else None,
    )
    return TimerResult(
        request, plan, _capture_anchor(machine, session, request), created_schedule_id=created_id
    )
