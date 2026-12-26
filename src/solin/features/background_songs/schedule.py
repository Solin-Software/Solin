"""A regular meeting owns the automatic session only on its local calendar day."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from ..meetings.model import Schedule
from ..meetings.occurrences import Occurrence, next_occurrence, remaining_ms


@dataclass(frozen=True, slots=True)
class Window:
    occurrence: Occurrence
    cutoff: datetime
    until_fade_ms: int
    stop_in_ms: int

    @property
    def key(self) -> str:
        return self.occurrence.slot_id

    def on_time(self, now: datetime) -> bool:
        # The strictly future occurrence query drops the slot just as a zero-lead
        # stop becomes due. Accept its clock second, never replay a missed event.
        return self.cutoff == self.occurrence.starts_at and now.replace(microsecond=0) == self.cutoff

    def next_check(self, now: datetime, *, suppressed: bool) -> int:
        if not suppressed and self.stop_in_ms:
            return self.until_fade_ms or self.stop_in_ms
        return remaining_ms(self.occurrence.starts_at, now)


def today(
    schedule: Schedule | None, now: datetime, fade_seconds: int, stop_before_seconds: int
) -> Window | None:
    slot = next_occurrence(schedule, now)
    if not slot or slot.starts_at.date() != now.date():
        return None
    cutoff = slot.starts_at - timedelta(seconds=stop_before_seconds)
    stop = remaining_ms(cutoff, now)
    return Window(slot, cutoff, max(0, stop - fade_seconds * 1000), stop)
