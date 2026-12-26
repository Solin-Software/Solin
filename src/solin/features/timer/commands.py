"""Typed inputs shared by the local operator and future remote clients."""

from dataclasses import dataclass
from typing import Literal

from .application import AssignmentAutofillScope, DetectedMeetingPart
from .countdown_policy import CountdownSettings
from .models import MeetingType, Section
from .pacing_models import PacingMode


@dataclass(frozen=True, slots=True)
class Run:
    action: Literal["start", "stop", "reset", "reset_all", "adjust"]
    part_id: str | None = None
    delta: int = 0


@dataclass(frozen=True, slots=True)
class EditPart:
    part_id: str
    title: str | None = None
    seconds: int | None = None
    restore_title: bool = False


@dataclass(frozen=True, slots=True)
class ResizeSection:
    section: Section
    count: int


@dataclass(frozen=True, slots=True)
class Week:
    target: Literal["previous", "current", "next"]


@dataclass(frozen=True, slots=True)
class SelectMeeting:
    kind: MeetingType


@dataclass(frozen=True, slots=True)
class CreateSchedule:
    title: str
    first_part_title: str | None = None
    first_part_seconds: int = 0
    select: bool = False


@dataclass(frozen=True, slots=True)
class CustomSchedule:
    action: Literal["select", "delete", "duplicate"]
    schedule_id: str
    revision: int
    title: str = ""
    select_copy: bool = False
    replace_active: bool = False


@dataclass(frozen=True, slots=True)
class EditSchedule:
    schedule_id: str
    revision: int
    action: str
    values: dict[str, object]


@dataclass(frozen=True, slots=True)
class ReplaceEntries:
    schedule_id: str
    revision: int
    entries: list[dict[str, object]]


@dataclass(frozen=True, slots=True)
class SetTiming:
    schedule_id: str
    revision: int
    start_time: str | None
    end_time: str | None
    untracked_seconds: int | None = None
    update_untracked: bool = False
    weights: dict[str, int] | None = None
    before_parts: dict[str, int | None] | None = None
    closing_seconds: int | None = None
    update_closing: bool = False


@dataclass(frozen=True, slots=True)
class SetClock:
    key: str
    value: str | int | bool


@dataclass(frozen=True, slots=True)
class SetVisible:
    visible: bool


@dataclass(frozen=True, slots=True)
class SetPacing:
    mode: PacingMode


@dataclass(frozen=True, slots=True)
class SetCountdown:
    settings: CountdownSettings


type Command = (
    Run
    | EditPart
    | ResizeSection
    | Week
    | SelectMeeting
    | CreateSchedule
    | CustomSchedule
    | EditSchedule
    | ReplaceEntries
    | SetTiming
    | SetClock
    | SetVisible
    | SetPacing
    | SetCountdown
)


@dataclass(frozen=True, slots=True)
class ApplyWorkbook:
    parts: tuple[DetectedMeetingPart, ...]
    scope: AssignmentAutofillScope
