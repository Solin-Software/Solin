"""Local meeting times, manual targets and session-only automation policy."""

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from enum import StrEnum
from math import ceil

from ..meetings.model import Schedule
from ..meetings.occurrences import Occurrence, next_occurrence, remaining_ms
from .models import MediaCountdownPresentation

_DEFAULT_LEAD = 600


@dataclass(frozen=True, slots=True)
class CountdownSettings:
    presentation: MediaCountdownPresentation = MediaCountdownPresentation.CIRCULAR
    enabled: bool = False
    lead_seconds: int = _DEFAULT_LEAD

    def normalized(self) -> "CountdownSettings":
        try:
            presentation = MediaCountdownPresentation(self.presentation)
        except (TypeError, ValueError):
            presentation = MediaCountdownPresentation.CIRCULAR
        try:
            lead = int(self.lead_seconds)
        except (TypeError, ValueError, OverflowError):
            lead = _DEFAULT_LEAD
        return CountdownSettings(presentation, bool(self.enabled), max(10, min(7200, lead)))


def suggested_manual_target(schedule: Schedule | None, now: datetime) -> tuple[int, int, bool]:
    upcoming = next_occurrence(schedule, now)
    if upcoming and upcoming.starts_at.date() == now.date():
        return upcoming.starts_at.hour, upcoming.starts_at.minute, True
    return (now.hour + 1) % 24, 0, False


def clock_target(now: datetime, hour: int, minute: int) -> datetime:
    target = datetime.combine(now.date(), time(hour, minute), now.tzinfo)
    return target + timedelta(days=1) if target.timestamp() <= now.timestamp() else target


def duration_target(now: datetime, seconds: int) -> datetime:
    return datetime.fromtimestamp(now.timestamp() + max(10, min(86_399, seconds)), now.tzinfo)


class CountdownStatus(StrEnum):
    DETACHED = "detached"
    DISABLED = "disabled"
    SCHEDULE_REQUIRED = "schedule_required"
    READY = "ready"
    WAITING_FOR_PROJECTION = "waiting_for_projection"
    ACTIVE = "active"
    SUPPRESSED = "suppressed"
    MISSED = "missed"


class BlockingReason(StrEnum):
    NONE = ""
    NO_WINDOW = "no_window"
    IN_USE = "in_use"
    AUTOMATION_UNAVAILABLE = "automation_unavailable"


@dataclass(frozen=True, slots=True, eq=False)
class CountdownRun:
    """An ownership token, unique even for two requests with identical targets."""

    target: datetime
    presentation: MediaCountdownPresentation
    total: int
    occurrence: Occurrence | None = None


@dataclass(frozen=True, slots=True)
class DestinationState:
    has_window: bool
    busy: bool = False
    allow_manual: bool = True
    allow_automatic: bool = True
    current: CountdownRun | None = None

    @property
    def blocking_reason(self) -> BlockingReason:
        if not self.has_window:
            return BlockingReason.NO_WINDOW
        if self.busy or self.current is not None:
            return BlockingReason.IN_USE
        if not self.allow_automatic:
            return BlockingReason.AUTOMATION_UNAVAILABLE
        return BlockingReason.NONE


@dataclass(frozen=True, slots=True)
class Decision:
    status: CountdownStatus
    occurrence: Occurrence | None
    delay_ms: int | None = None
    reason: BlockingReason = BlockingReason.NONE


class Automation:
    """Track satisfaction and missed windows for one profile session."""

    def __init__(self) -> None:
        self._tracked: Occurrence | None = None
        self._suppressed: set[str] = set()
        self._notified: set[str] = set()
        self._missed_until = 0.0
        self._blocked = BlockingReason.NONE

    def started(self, occurrence: Occurrence) -> bool:
        if occurrence.slot_id in self._notified:
            return False
        self._notified.add(occurrence.slot_id)
        return True

    def release(self, run: CountdownRun, *, displaced: bool) -> None:
        if run.occurrence and not displaced:
            self._suppressed.add(run.occurrence.slot_id)

    def reset_tracking(self) -> None:
        self._tracked = None
        self._blocked = BlockingReason.NONE
        self._missed_until = 0.0

    def crossed(self, now: datetime, active: CountdownRun | None) -> tuple[Occurrence, BlockingReason] | None:
        previous = self._tracked
        if previous is None or now.timestamp() < previous.starts_at.timestamp():
            return None
        self._tracked = None
        # A nested event loop may reach zero before the destination confirms the run.
        if active and previous.matches(active.target):
            return None
        if previous.slot_id not in self._suppressed:
            self._missed_until = now.timestamp() + 60
            return previous, self._blocked
        return None

    def decide(
        self,
        settings: CountdownSettings,
        schedule: Schedule | None,
        now: datetime,
        state: DestinationState,
        active: CountdownRun | None,
    ) -> Decision:
        if settings.enabled and active and active.occurrence:
            self._tracked = None
            return Decision(CountdownStatus.ACTIVE, active.occurrence)

        upcoming = next_occurrence(schedule, now)
        if not settings.enabled:
            self.reset_tracking()
            return Decision(CountdownStatus.DISABLED, upcoming)
        if upcoming is None:
            self.reset_tracking()
            return Decision(CountdownStatus.SCHEDULE_REQUIRED, None)

        self._tracked = upcoming
        self._blocked = BlockingReason.NONE
        until_start = remaining_ms(upcoming.starts_at, now)
        if active and upcoming.matches(active.target):
            self._suppressed.add(upcoming.slot_id)
            return Decision(CountdownStatus.ACTIVE, upcoming, until_start)
        if upcoming.slot_id in self._suppressed:
            return Decision(CountdownStatus.SUPPRESSED, upcoming, until_start)

        until_open = until_start - settings.lead_seconds * 1000
        if until_open > 0:
            missed_ms = ceil((self._missed_until - now.timestamp()) * 1000)
            if 0 < missed_ms <= 60_000:
                return Decision(CountdownStatus.MISSED, upcoming, min(missed_ms, until_open))
            return Decision(CountdownStatus.READY, upcoming, until_open)
        self._blocked = state.blocking_reason
        return Decision(CountdownStatus.WAITING_FOR_PROJECTION, upcoming, until_start, self._blocked)

    def rejected(self, decision: Decision) -> Decision:
        self._blocked = BlockingReason.AUTOMATION_UNAVAILABLE
        return Decision(
            decision.status, decision.occurrence, min(1000, decision.delay_ms or 1000), self._blocked
        )
