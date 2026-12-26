"""Detached timer views. No mutable schedule or database handle crosses the worker boundary."""

from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import date

from .countdown_policy import CountdownSettings
from .models import (
    ClockConfig,
    CustomSectionIcon,
    CustomTimerSchedule,
    MeetingType,
    PartKind,
    PartState,
    TimerPart,
    TimerSchedule,
    TimerSection,
    TimerSnapshot,
)
from .pacing import PacingState, adjustment_weights
from .pacing_models import PacingRun, PacingWindow
from .schedule_factory import is_default_assignment


@dataclass(frozen=True, slots=True)
class Part:
    id: str
    title: str
    canonical_title: str
    customized: bool
    default_assignment: bool
    translatable: bool
    numbered: bool
    section_id: str | None
    kind: PartKind
    state: PartState
    planned_seconds: int
    target_seconds: int
    adjustment_weight: int
    started_at: float | None
    finished_at: float | None
    actual_start: float | None
    actual_stop: float | None
    accumulated_seconds: float
    anchor_epoch: float | None
    workbook_title: str | None
    pacing_weight: int

    @classmethod
    def capture(cls, part: TimerPart, pacing_weight: int = 0) -> "Part":
        return cls(
            part.id,
            part.effective_title,
            part.title,
            part.title_override is not None,
            is_default_assignment(part),
            part.uses_title_source,
            part.numbering_eligible,
            part.section_id,
            part.kind,
            part.state,
            part.planned_seconds,
            part.effective_seconds,
            part.adjustment_weight,
            part.first_started_epoch,
            part.finished_epoch,
            part.actual_started_epoch,
            part.actual_stopped_epoch,
            part.accumulated_seconds,
            part.started_at_epoch,
            part.workbook_title,
            pacing_weight,
        )


@dataclass(frozen=True, slots=True)
class Group:
    id: str
    title: str
    icon: CustomSectionIcon
    color: str | None
    parts: tuple[Part, ...]


@dataclass(frozen=True, slots=True)
class ScheduleInfo:
    id: str
    title: str
    revision: int


def capture_entries(schedule: TimerSchedule, *, paced: bool = False) -> tuple[Part | Group, ...]:
    entries = schedule.entries if isinstance(schedule, CustomTimerSchedule) else schedule.parts
    weights = adjustment_weights(schedule, list(schedule.iter_parts())) if paced else {}

    def capture(part: TimerPart) -> Part:
        return Part.capture(part, weights.get(part.id, 0))

    return tuple(
        Group(entry.id, entry.title, entry.icon, entry.color, tuple(map(capture, entry.parts)))
        if isinstance(entry, TimerSection)
        else capture(entry)
        for entry in entries
    )


@dataclass(frozen=True, slots=True)
class CustomScheduleSnapshot:
    info: ScheduleInfo
    entries: tuple[Part | Group, ...]
    window: PacingWindow | None

    @classmethod
    def capture(cls, schedule: CustomTimerSchedule) -> "CustomScheduleSnapshot":
        return cls(
            ScheduleInfo(schedule.id, schedule.title, schedule.revision),
            capture_entries(schedule),
            schedule.pacing_window,
        )


@dataclass(frozen=True, slots=True)
class Plan:
    revision: int
    week: date
    meeting: MeetingType
    custom: ScheduleInfo | None
    catalog: tuple[ScheduleInfo, ...]
    entries: tuple[Part | Group, ...]
    window: PacingWindow | None
    run: PacingRun | None
    pacing: PacingState
    clock: ClockConfig
    visible: bool
    countdown: CountdownSettings
    workbook_language: str | None

    def parts(self) -> Iterator[Part]:
        for entry in self.entries:
            if isinstance(entry, Group):
                yield from entry.parts
            else:
                yield entry


@dataclass(frozen=True, slots=True)
class Reading:
    timer: TimerSnapshot
    pacing: PacingState


@dataclass(frozen=True, slots=True)
class Anchor:
    """Sample display time in constant space, regardless of the number of entries."""

    timer: TimerSnapshot
    started: float | None
    banked: float
    hold_until: float | None

    def at(self, now: float) -> TimerSnapshot:
        if self.started is not None:
            elapsed = self.banked + max(0, now - self.started)
            remaining = self.timer.planned_seconds - elapsed
            return replace(
                self.timer,
                wall_clock_epoch=now,
                elapsed_seconds=elapsed,
                remaining_seconds=remaining,
                overrun=remaining < 0,
            )
        if self.hold_until is not None and now >= self.hold_until:
            return TimerSnapshot(active=False, wall_clock_epoch=now, direction=self.timer.direction)
        return replace(self.timer, wall_clock_epoch=now)
