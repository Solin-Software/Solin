"""Local meeting occurrences shared by scheduled profile features."""

from dataclasses import dataclass
from datetime import datetime, time, timedelta

from .model import Meeting, Schedule

# A clock adjustment need not change the application's activation state.
CLOCK_RECHECK_MS = 30_000


@dataclass(frozen=True, slots=True)
class Occurrence:
    kind: str
    meeting: Meeting
    starts_at: datetime

    @property
    def slot_id(self) -> str:
        return f"{self.kind}:{self.starts_at.date()}:{self.meeting.time}"

    def matches(self, target: datetime) -> bool:
        return abs(int(target.timestamp()) - int(self.starts_at.timestamp())) <= 1

    def in_schedule(self, schedule: Schedule | None) -> bool:
        return schedule is not None and (self.kind, self.meeting) in schedule.meetings()


def remaining_ms(target: datetime, now: datetime) -> int:
    # Subtract integer microseconds so timestamp rounding cannot add a whole second.
    us = round(target.timestamp() * 1_000_000) - round(now.timestamp() * 1_000_000)
    return max(0, (us + 999) // 1000)


def next_occurrence(schedule: Schedule | None, now: datetime) -> Occurrence | None:
    if schedule is None:
        return None
    candidates: list[Occurrence] = []
    for kind, meeting in schedule.meetings():
        # Schedule uses Sunday zero, datetime.isoweekday() uses Sunday seven.
        day = now.date() + timedelta(days=(meeting.day - now.isoweekday()) % 7)
        start = datetime.combine(day, time.fromisoformat(meeting.time), now.tzinfo)
        if start.timestamp() <= now.timestamp():
            start += timedelta(days=7)
        candidates.append(Occurrence(kind, meeting, start))
    return min(candidates, key=lambda item: item.starts_at.timestamp())
