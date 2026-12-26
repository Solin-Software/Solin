"""Local weekly meeting times. Day zero is Sunday, just as in Qt Quick."""

import re
from collections.abc import Iterator
from dataclasses import dataclass

_TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")


@dataclass(frozen=True, slots=True)
class Meeting:
    day: int
    time: str

    def __post_init__(self) -> None:
        if type(self.day) is not int or not 0 <= self.day <= 6:
            raise ValueError("Invalid meeting day")
        if not isinstance(self.time, str) or not _TIME.fullmatch(self.time):
            raise ValueError("Invalid meeting time")


@dataclass(frozen=True, slots=True)
class Schedule:
    midweek: Meeting | None = None
    weekend: Meeting | None = None

    def __post_init__(self) -> None:
        if self.midweek is None and self.weekend is None:
            raise ValueError("Empty meeting schedule")
        for meeting in (self.midweek, self.weekend):
            if meeting is not None and not isinstance(meeting, Meeting):
                raise ValueError("Invalid meeting")

    @classmethod
    def from_map(cls, value: dict) -> "Schedule":
        return cls(**{kind: Meeting(**slot) for kind, slot in value.items()})

    def meetings(self) -> Iterator[tuple[str, Meeting]]:
        if self.midweek:
            yield "midweek", self.midweek
        if self.weekend:
            yield "weekend", self.weekend

    def as_map(self) -> dict:
        return {kind: {"day": slot.day, "time": slot.time} for kind, slot in self.meetings()}
