"""Validate public congregation directory responses before exposing them to Qt."""

import re
from dataclasses import dataclass

from .model import Meeting, Schedule

MAX_RESULTS = 20


@dataclass(frozen=True, slots=True)
class Match:
    guid: str
    name: str
    formatted_name: str


def _text(value: object) -> str:
    if not isinstance(value, str) or len(value) > 512 or not value.isprintable():
        return ""
    return value.strip()


def matches(data: object) -> tuple[Match, ...]:
    if not isinstance(data, list):
        raise ValueError("Invalid suggestion list")
    rows: list[Match] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        guid = _text(item.get("congregationGuid"))
        name = _text(item.get("name"))
        if guid and guid == item["congregationGuid"] and name:
            rows.append(Match(guid, name, _text(item.get("formattedName")) or name))
            if len(rows) == MAX_RESULTS:
                break
    if data and not rows:
        raise ValueError("No usable suggestions")
    return tuple(rows)


def schedule(data: object, guid: str) -> dict[str, dict[str, int | str]]:
    """Keep Sunday at zero. Only return published, valid slots."""
    if not isinstance(data, dict) or not isinstance(items := data.get("items"), list):
        raise ValueError("Invalid meeting search")
    for item in items:
        if not isinstance(item, dict) or not isinstance(meetings := item.get("congregationMeetings"), list):
            raise ValueError("Invalid meeting list")
        for meeting in meetings:
            if not isinstance(meeting, dict) or meeting.get("id") != guid:
                continue
            slots = {}
            for kind in ("midweek", "weekend"):
                day = meeting.get(f"{kind}MeetingDay")
                time = meeting.get(f"{kind}MeetingTime")
                if type(day) is not int or not isinstance(time, str):
                    continue
                if len(time) == 8 and re.fullmatch(r":[0-5][0-9]", time[5:]):
                    time = time[:5]
                try:
                    slot = Meeting(day, time)
                except ValueError:
                    continue
                slots[kind] = slot
            return Schedule(**slots).as_map() if slots else {}
    return {}
