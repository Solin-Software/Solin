"""Read installed timer documents during profile import."""

import json
import sqlite3
from dataclasses import dataclass
from datetime import date
from enum import Enum
from pathlib import Path

from .countdown_policy import CountdownSettings
from .models import ClockConfig, CustomTimerSchedule, MeetingSchedule, MeetingType
from .pacing_models import PacingMode
from .schedule_factory import normalize_schedule
from .storage import CUSTOM_ID, TimerStore

TIMER_FIELDS = ("clock_config", "pacing_mode", "timer_visible", "last_meeting_type")
COUNTDOWN_FIELDS = ("presentation", "automatic_enabled", "lead_seconds")


@dataclass(frozen=True, slots=True)
class LegacyTimer:
    clock: ClockConfig | None
    mode: PacingMode | None
    visible: bool | None
    meeting_type: MeetingType | None
    countdown: CountdownSettings | None
    meetings: tuple[MeetingSchedule, ...]
    custom: tuple[CustomTimerSchedule, ...]
    selection: str | None

    def apply(self, db: sqlite3.Connection, profile_id: str) -> None:
        """Check each destination under the caller's write lock, including explicit defaults."""
        store = TimerStore(db, profile_id)
        before = db.total_changes
        mode, visible, meeting_type = db.execute(
            "SELECT pacing_mode, visible, last_meeting_type FROM timer_state WHERE profile_id=?",
            (profile_id,),
        ).fetchone() or (None, None, None)
        if mode is None and self.mode is not None:
            store.save_pacing_mode(self.mode)
        if visible is None and self.visible is not None:
            store.set_timer_visible(self.visible)
        if meeting_type is None and self.meeting_type is not None:
            store.save_last_meeting_type(self.meeting_type)
        if (
            self.clock
            and not db.execute("SELECT 1 FROM timer_clock WHERE profile_id=?", (profile_id,)).fetchone()
        ):
            store.save_clock_config(self.clock)
        if (
            self.countdown
            and not db.execute("SELECT 1 FROM timer_countdown WHERE profile_id=?", (profile_id,)).fetchone()
        ):
            store.save_countdown(self.countdown)
        for meeting in self.meetings:
            if not store.has_meeting(date.fromisoformat(meeting.week_monday), meeting.meeting_type):
                store.save_schedule(meeting)
        if self.custom:
            existing = {key for key, _, _ in store.custom.catalog()}
            for schedule in self.custom:
                if schedule.id not in existing:
                    store.custom.save_schedule(schedule)
        if (
            self.selection
            and not db.execute("SELECT 1 FROM timer_selection WHERE profile_id=?", (profile_id,)).fetchone()
        ):
            store.custom.save_selection(self.selection)
        if db.total_changes != before:
            store.bump_revision()


def _meeting(key: str, raw: object) -> MeetingSchedule:
    if not isinstance(raw, str) or not isinstance(data := json.loads(raw), dict):
        raise ValueError("Invalid timer meeting document")
    schedule = MeetingSchedule.from_dict(data)
    week = date.fromisoformat(schedule.week_monday)
    if (
        week.weekday()
        or key != f"schedule/{week.isoformat()}/{schedule.meeting_type.value}"
        or schedule.week_monday != week.isoformat()
    ):
        raise ValueError("Timer meeting does not match its key")
    normalize_schedule(schedule)
    return schedule


def _custom(directory: Path) -> tuple[tuple[CustomTimerSchedule, ...], str | None]:
    try:
        paths = sorted(directory.iterdir())
    except FileNotFoundError:
        return (), None
    schedules = []
    selection = None
    for path in paths:
        if path.name == "selection.json":
            selection = json.loads(path.read_text(encoding="utf-8"))
            if selection is not None and (
                not isinstance(selection, str) or not CUSTOM_ID.fullmatch(selection)
            ):
                raise ValueError("Invalid timer selection")
        elif path.match("*.json") and CUSTOM_ID.fullmatch(path.stem):
            data = json.loads(path.read_text(encoding="utf-8"))
            if (
                not isinstance(data, dict)
                or type(data.get("version")) is not int
                or data["version"] != 1
                or data.get("id") != path.stem
            ):
                raise ValueError("Invalid custom timer version or identity")
            schedules.append(CustomTimerSchedule.from_dict(data))
    return tuple(schedules), selection


def _enabled(value: object) -> bool:
    return str(value).strip().casefold() in ("true", "1")


def _choice[T: Enum](value: object, default: T) -> T:
    try:
        return type(default)(value)
    except ValueError:
        return default


def _countdown(values: dict[str, object]) -> CountdownSettings | None:
    if not any(values.get(key) is not None for key in COUNTDOWN_FIELDS):
        return None
    defaults = CountdownSettings()
    try:
        lead = int(str(values.get("lead_seconds")))
    except ValueError:
        lead = defaults.lead_seconds
    return CountdownSettings(
        _choice(values.get("presentation"), defaults.presentation),
        _enabled(values.get("automatic_enabled")),
        lead,
    ).normalized()


def read_timer_source(root: Path, values: dict[str, object]) -> LegacyTimer:
    try:
        custom, selection = _custom(root / "timer_schedules")
        clock = values.get("clock_config")
        mode = values.get("pacing_mode")
        visible = values.get("timer_visible")
        kind = values.get("last_meeting_type")
        return LegacyTimer(
            ClockConfig.from_dict(json.loads(str(clock))).clamped() if clock else None,
            _choice(mode, PacingMode.OFF) if mode else None,
            _enabled(visible) if visible is not None else None,
            _choice(kind, MeetingType.MIDWEEK) if kind else None,
            _countdown(values),
            tuple(_meeting(key, value) for key, value in values.items() if key.startswith("schedule/")),
            custom,
            selection,
        )
    except (KeyError, AttributeError, TypeError, OverflowError) as error:
        raise ValueError("Invalid legacy timer data") from error
