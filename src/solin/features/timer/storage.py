"""Relational timer state. The caller owns the transaction and whole-session revision."""

import re
import sqlite3
from collections.abc import Iterator
from datetime import date

from .countdown_policy import CountdownSettings
from .custom_schedule import TimerOperationError
from .models import (
    AssignmentSetup,
    ClockConfig,
    CustomSectionIcon,
    CustomTimerSchedule,
    MeetingSchedule,
    MeetingType,
    TimerPart,
    TimerSchedule,
    TimerSection,
)
from .pacing_models import PacingMode, PacingRun, PacingTransitions, PacingWindow, ResolvedPacingWindow

CUSTOM_ID = re.compile(r"[0-9a-f]{32}")


def _check_id(schedule_id: str) -> None:
    if not isinstance(schedule_id, str) or not CUSTOM_ID.fullmatch(schedule_id):
        raise TimerOperationError("invalid", "Invalid timer schedule ID.")


def _rows(db: sqlite3.Connection, query: str, args: tuple) -> sqlite3.Cursor:
    cursor = db.cursor()
    cursor.row_factory = sqlite3.Row
    return cursor.execute(query, args)


class TimerStore:
    def __init__(self, db: sqlite3.Connection, profile_id: str) -> None:
        self._db = db
        self._profile_id = profile_id
        self.custom = CustomTimerStore(db, profile_id)

    def _value(self, field: str):
        row = self._db.execute(
            f"SELECT {field} FROM timer_state WHERE profile_id=?", (self._profile_id,)
        ).fetchone()
        return row[0] if row else None

    def _save(self, field: str, value: str | bool) -> None:
        self._db.execute(
            f"INSERT INTO timer_state(profile_id, {field}) VALUES (?, ?) "
            f"ON CONFLICT(profile_id) DO UPDATE SET {field}=excluded.{field}",
            (self._profile_id, value),
        )

    def revision(self) -> int:
        return self._value("revision") or 0

    def bump_revision(self) -> int:
        return self._db.execute(
            "INSERT INTO timer_state(profile_id, revision) VALUES (?, 1) "
            "ON CONFLICT(profile_id) DO UPDATE SET revision=revision+1 RETURNING revision",
            (self._profile_id,),
        ).fetchone()[0]

    def load_pacing_mode(self) -> PacingMode:
        return PacingMode(self._value("pacing_mode") or PacingMode.OFF)

    def save_pacing_mode(self, mode: PacingMode) -> None:
        self._save("pacing_mode", mode.value)

    def get_timer_visible(self) -> bool:
        return self._value("visible") != 0

    def set_timer_visible(self, visible: bool) -> None:
        self._save("visible", bool(visible))

    def load_last_meeting_type(self) -> MeetingType:
        return MeetingType(self._value("last_meeting_type") or MeetingType.MIDWEEK)

    def save_last_meeting_type(self, meeting_type: MeetingType) -> None:
        self._save("last_meeting_type", meeting_type.value)

    def load_clock_config(self) -> ClockConfig:
        row = _rows(self._db, "SELECT * FROM timer_clock WHERE profile_id=?", (self._profile_id,)).fetchone()
        return ClockConfig.from_dict(dict(row)).clamped() if row else ClockConfig()

    def save_clock_config(self, config: ClockConfig) -> None:
        self._db.execute(
            """INSERT OR REPLACE INTO timer_clock (
                profile_id, mode, analog_style, hour_format_24h, show_ampm, show_seconds,
                direction, part_timer_display, text_scale_pct, freeze_seconds
            ) VALUES (
                :profile_id, :mode, :analog_style, :hour_format_24h, :show_ampm, :show_seconds,
                :direction, :part_timer_display, :text_scale_pct, :freeze_seconds
            )""",
            dict(config.clamped().to_dict(), profile_id=self._profile_id),
        )

    def load_countdown(self) -> CountdownSettings:
        row = self._db.execute(
            "SELECT presentation, enabled, lead_seconds FROM timer_countdown WHERE profile_id=?",
            (self._profile_id,),
        ).fetchone()
        return CountdownSettings(*row).normalized() if row else CountdownSettings()

    def save_countdown(self, settings: CountdownSettings) -> None:
        value = settings.normalized()
        self._db.execute(
            "INSERT OR REPLACE INTO timer_countdown(profile_id, presentation, enabled, lead_seconds) "
            "VALUES (?, ?, ?, ?)",
            (self._profile_id, value.presentation.value, value.enabled, value.lead_seconds),
        )

    def has_meeting(self, week_monday: date, meeting_type: MeetingType) -> bool:
        return (
            self._db.execute(
                "SELECT 1 FROM timer_schedules WHERE profile_id=? AND week_monday=? AND meeting_type=?",
                (self._profile_id, week_monday.isoformat(), meeting_type.value),
            ).fetchone()
            is not None
        )

    def load_schedule(self, week_monday: date, meeting_type: MeetingType) -> MeetingSchedule | None:
        row = _rows(
            self._db,
            "SELECT * FROM timer_schedules WHERE profile_id=? AND week_monday=? AND meeting_type=?",
            (self._profile_id, week_monday.isoformat(), meeting_type.value),
        ).fetchone()
        if not row:
            return None
        schedule = MeetingSchedule(
            row["week_monday"],
            meeting_type,
            assignment_setup=AssignmentSetup(row["assignment_setup"]),
            workbook_title_language=row["workbook_title_language"],
        )
        _read_contents(self._db, row, schedule)
        return schedule

    def save_schedule(self, schedule: MeetingSchedule) -> None:
        _write_schedule(self._db, self._profile_id, schedule)


class CustomTimerStore:
    def __init__(self, db: sqlite3.Connection, profile_id: str) -> None:
        self._db = db
        self._profile_id = profile_id

    def catalog(self) -> tuple[tuple[str, str, int], ...]:
        rows = self._db.execute(
            "SELECT custom_id, title, revision FROM timer_schedules WHERE profile_id=? AND custom_id IS NOT NULL",
            (self._profile_id,),
        )
        return tuple(
            sorted(
                ((key, title, revision) for key, title, revision in rows),
                key=lambda item: (item[1].casefold(), item[0]),
            )
        )

    def list_schedules(self) -> tuple[CustomTimerSchedule, ...]:
        return tuple(
            schedule for key, _, _ in self.catalog() if (schedule := self.load_schedule(key)) is not None
        )

    def load_schedule(self, schedule_id: str) -> CustomTimerSchedule | None:
        _check_id(schedule_id)
        row = _rows(
            self._db,
            "SELECT * FROM timer_schedules WHERE profile_id=? AND custom_id=?",
            (self._profile_id, schedule_id),
        ).fetchone()
        if not row:
            return None
        schedule = CustomTimerSchedule(schedule_id, row["title"], revision=row["revision"])
        _read_contents(self._db, row, schedule)
        return schedule

    def save_schedule(self, schedule: CustomTimerSchedule) -> None:
        _check_id(schedule.id)
        _write_schedule(self._db, self._profile_id, schedule)

    def delete_schedule(self, schedule_id: str) -> None:
        _check_id(schedule_id)
        deleted = self._db.execute(
            "DELETE FROM timer_schedules WHERE profile_id=? AND custom_id=?",
            (self._profile_id, schedule_id),
        )
        if not deleted.rowcount:
            raise TimerOperationError("not_found", "The timer schedule no longer exists.")

    def load_selection(self) -> str | None:
        row = self._db.execute(
            "SELECT custom_id FROM timer_selection WHERE profile_id=?", (self._profile_id,)
        ).fetchone()
        return row[0] if row else None

    def save_selection(self, schedule_id: str | None) -> None:
        if schedule_id is not None:
            _check_id(schedule_id)
        self._db.execute(
            "INSERT OR REPLACE INTO timer_selection(profile_id, custom_id) VALUES (?, ?)",
            (self._profile_id, schedule_id),
        )


def _entries(schedule: TimerSchedule) -> Iterator[tuple[TimerSection | TimerPart, str | None]]:
    if isinstance(schedule, MeetingSchedule):
        for part in schedule.parts:
            yield part, part.section_id
    else:
        for entry in schedule.entries:
            yield entry, None
            if isinstance(entry, TimerSection):
                for part in entry.parts:
                    yield part, entry.id


def _write_schedule(db: sqlite3.Connection, profile_id: str, schedule: TimerSchedule) -> None:
    # Keep the schedule row (and its selection) stable across edits.
    plan = schedule.pacing_window
    run = schedule.pacing_run
    frozen = run.window if run else None
    meeting = schedule if isinstance(schedule, MeetingSchedule) else None
    custom = schedule if isinstance(schedule, CustomTimerSchedule) else None
    key = db.execute(
        """INSERT INTO timer_schedules(
            profile_id, week_monday, meeting_type, assignment_setup, workbook_title_language,
            custom_id, title, revision, start_time, end_time, untracked_seconds, closing_seconds,
            boundary_epoch, completed_projection_epoch, start_epoch, end_epoch,
            run_untracked_seconds, run_closing_seconds
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT DO UPDATE SET
            assignment_setup=excluded.assignment_setup, workbook_title_language=excluded.workbook_title_language,
            title=excluded.title, revision=excluded.revision, start_time=excluded.start_time, end_time=excluded.end_time,
            untracked_seconds=excluded.untracked_seconds, closing_seconds=excluded.closing_seconds,
            boundary_epoch=excluded.boundary_epoch, completed_projection_epoch=excluded.completed_projection_epoch,
            start_epoch=excluded.start_epoch, end_epoch=excluded.end_epoch,
            run_untracked_seconds=excluded.run_untracked_seconds, run_closing_seconds=excluded.run_closing_seconds
        RETURNING id""",
        (
            profile_id,
            meeting.week_monday if meeting else None,
            meeting.meeting_type.value if meeting else None,
            meeting.assignment_setup.value if meeting else None,
            meeting.workbook_title_language if meeting else None,
            custom.id if custom else None,
            custom.title if custom else None,
            custom.revision if custom else None,
            plan.start_time if plan else None,
            plan.end_time if plan else None,
            plan.untracked_seconds if plan else None,
            plan.transitions.closing_seconds if plan else None,
            run.boundary_epoch if run else None,
            run.completed_projection_epoch if run else None,
            frozen.start_epoch if frozen else None,
            frozen.end_epoch if frozen else None,
            frozen.untracked_seconds if frozen else None,
            frozen.transitions.closing_seconds if frozen else None,
        ),
    ).fetchone()[0]
    for table in ("timer_entries", "timer_transitions", "timer_reached"):
        db.execute(f"DELETE FROM {table} WHERE schedule_id=?", (key,))
    for is_frozen, window in ((False, plan), (True, frozen)):
        if window:
            db.executemany(
                "INSERT INTO timer_transitions(schedule_id, frozen, part_id, seconds) VALUES (?, ?, ?, ?)",
                (
                    (key, is_frozen, part_id, seconds)
                    for part_id, seconds in window.transitions.before_part_seconds
                ),
            )
    if run:
        db.executemany(
            "INSERT INTO timer_reached(schedule_id, part_id) VALUES (?, ?)",
            ((key, part_id) for part_id in run.reached_ids),
        )
    for position, (item, section) in enumerate(_entries(schedule)):
        if isinstance(item, TimerSection):
            db.execute(
                "INSERT INTO timer_entries(schedule_id, position, id, title, icon, color) VALUES (?, ?, ?, ?, ?, ?)",
                (key, position, item.id, item.title, item.icon.value, item.color),
            )
        else:
            db.execute(
                """INSERT INTO timer_entries(
                    schedule_id, position, id, title, section, kind, planned_seconds, state,
                    started_at_epoch, first_started_epoch, accumulated_seconds, title_override, workbook_title,
                    exclude_from_numbering, adjustment_weight, actual_started_epoch, actual_stopped_epoch, run_target_seconds
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    key,
                    position,
                    item.id,
                    item.title,
                    section,
                    item.kind.value,
                    item.planned_seconds,
                    item.state.value,
                    item.started_at_epoch,
                    item.first_started_epoch,
                    item.accumulated_seconds,
                    item.title_override,
                    item.workbook_title,
                    item.exclude_from_numbering,
                    item.adjustment_weight,
                    item.actual_started_epoch,
                    item.actual_stopped_epoch,
                    item.run_target_seconds,
                ),
            )


def _read_contents(db: sqlite3.Connection, row: sqlite3.Row, schedule: TimerSchedule) -> None:
    key = row["id"]

    def transitions(frozen: bool) -> PacingTransitions:
        estimates = db.execute(
            "SELECT part_id, seconds FROM timer_transitions WHERE schedule_id=? AND frozen=?", (key, frozen)
        )
        return PacingTransitions(
            tuple((part_id, seconds) for part_id, seconds in estimates),
            row["run_closing_seconds" if frozen else "closing_seconds"],
        )

    if row["start_time"] is not None:
        schedule.pacing_window = PacingWindow(
            row["start_time"], row["end_time"], row["untracked_seconds"], transitions(False)
        )
    if row["boundary_epoch"] is not None:
        window = None
        if row["start_epoch"] is not None:
            window = ResolvedPacingWindow(
                row["start_epoch"], row["end_epoch"], row["run_untracked_seconds"], transitions(True)
            )
        reached = db.execute("SELECT part_id FROM timer_reached WHERE schedule_id=?", (key,))
        schedule.pacing_run = PacingRun(
            window,
            frozenset(item[0] for item in reached),
            row["boundary_epoch"],
            row["completed_projection_epoch"],
        )

    parent = None
    for entry in _rows(db, "SELECT * FROM timer_entries WHERE schedule_id=? ORDER BY position", (key,)):
        if entry["icon"] is not None and isinstance(schedule, CustomTimerSchedule):
            parent = TimerSection(
                entry["id"], entry["title"], icon=CustomSectionIcon(entry["icon"]), color=entry["color"]
            )
            schedule.entries.append(parent)
            continue
        part = TimerPart.from_dict(dict(entry, exclude_from_numbering=bool(entry["exclude_from_numbering"])))
        if isinstance(schedule, MeetingSchedule):
            schedule.parts.append(part)
        elif entry["section"] is None:
            schedule.entries.append(part)
            parent = None
        elif parent is not None and parent.id == entry["section"]:
            part.section = parent.id
            parent.parts.append(part)
        else:
            raise sqlite3.DatabaseError("Invalid timer section reference")
