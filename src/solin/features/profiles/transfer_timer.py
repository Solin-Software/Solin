"""Portable timer plans and year text edits. The profile importer owns the transaction."""

import sqlite3
from collections.abc import Iterable

from ..timer.countdown_policy import CountdownSettings
from ..timer.models import ClockConfig, CustomTimerSchedule, MeetingType, TimerPart, TimerSection
from ..timer.pacing_models import PacingMode
from ..timer.storage import CUSTOM_ID, TimerStore
from .model import MEDIA_LANGUAGE


def _text(value: object) -> str:
    if not isinstance(value, str) or "\x00" in value:
        raise ValueError("Invalid profile text")
    value.encode("utf-8")  # Reject lone JSON surrogates before binding to SQLite.
    return value


def _part(part: TimerPart) -> dict:
    # Only planned fields travel. Even a stopped part can carry a frozen run target.
    return {
        "id": part.id,
        "title": part.title,
        "planned_seconds": part.planned_seconds,
        "adjustment_weight": part.adjustment_weight,
        "exclude_from_numbering": part.exclude_from_numbering,
        **({"workbook_title": part.workbook_title} if part.workbook_title is not None else {}),
    }


def _plan(schedule: CustomTimerSchedule) -> dict:
    return {
        "id": schedule.id,
        "title": schedule.title,
        "pacing_window": schedule.pacing_window.to_dict() if schedule.pacing_window else None,
        "entries": [
            {
                "type": "section",
                "id": entry.id,
                "title": entry.title,
                "icon": entry.icon.value,
                "color": entry.color,
                "parts": [_part(part) for part in entry.parts],
            }
            if isinstance(entry, TimerSection)
            else dict(_part(entry), type="part")
            for entry in schedule.entries
        ],
    }


def _timer_data(
    clock: ClockConfig,
    countdown: CountdownSettings,
    visible: bool,
    pacing_mode: PacingMode,
    last_meeting_type: MeetingType,
    schedules: Iterable[CustomTimerSchedule],
    selection: str | None,
) -> dict:
    return {
        "clock": clock.to_dict(),
        "countdown": {
            "presentation": countdown.presentation.value,
            "enabled": countdown.enabled,
            "lead_seconds": countdown.lead_seconds,
        },
        "visible": visible,
        "pacing_mode": pacing_mode.value,
        "last_meeting_type": last_meeting_type.value,
        "schedules": [_plan(schedule) for schedule in schedules],
        "selection": selection,
    }


def read_timer(db: sqlite3.Connection, key: str) -> dict | None:
    store = TimerStore(db, key)
    schedules = store.custom.list_schedules()
    if (
        not schedules
        and not db.execute(
            """SELECT 1 FROM timer_state WHERE profile_id=?1 AND
               (visible IS NOT NULL OR pacing_mode IS NOT NULL OR last_meeting_type IS NOT NULL)
           UNION ALL SELECT 1 FROM timer_clock WHERE profile_id=?1
           UNION ALL SELECT 1 FROM timer_countdown WHERE profile_id=?1 LIMIT 1""",
            (key,),
        ).fetchone()
    ):
        return None
    return _timer_data(
        store.load_clock_config(),
        store.load_countdown(),
        store.get_timer_visible(),
        store.load_pacing_mode(),
        store.load_last_meeting_type(),
        schedules,
        store.custom.load_selection(),
    )


def _schedule(data: dict) -> CustomTimerSchedule:
    if not isinstance(data, dict) or not CUSTOM_ID.fullmatch(_text(data["id"])):
        raise ValueError("Invalid custom timer ID")
    # The legacy epoch migration depends on the host time zone and can discard seconds.
    window_data = data.get("pacing_window")
    if window_data is not None and (
        not isinstance(window_data, dict) or not {"start_time", "end_time"} <= window_data.keys()
    ):
        raise ValueError("Expected a date-independent timer window")
    schedule = CustomTimerSchedule.from_dict(dict(data, revision=0))
    window = schedule.pacing_window
    if window:
        parts = {part.id for part in schedule.iter_parts()}
        if any(key not in parts for key, _ in window.transitions.before_part_seconds):
            raise ValueError("Unknown timer transition target")
        if schedule.planned_total_seconds() > window.duration_seconds:
            raise ValueError("Timer parts exceed the planned window")
    return schedule


def _require_exact(raw: object, canonical: object) -> None:
    """Storage readers tolerate unknown fields and coerce values. Imports must be lossless."""
    if type(raw) is not type(canonical):
        raise ValueError("Invalid timer value type")
    if isinstance(canonical, dict) and isinstance(raw, dict):
        if raw.keys() != canonical.keys():
            raise ValueError("Unsupported timer fields")
        for key, value in canonical.items():
            _require_exact(raw[key], value)
    elif isinstance(canonical, list) and isinstance(raw, list):
        for item, value in zip(raw, canonical, strict=True):
            _require_exact(item, value)
    elif raw != canonical:
        raise ValueError("Unsupported timer value")
    elif isinstance(raw, str):
        _text(raw)


def validate_timer(raw: object) -> dict:
    if not isinstance(raw, dict) or not isinstance(raw.get("schedules"), list):
        raise ValueError("Invalid timer settings")
    try:
        schedules = [_schedule(item) for item in raw["schedules"]]
        ids = {schedule.id for schedule in schedules}
        selection = raw["selection"]
        if len(ids) != len(schedules) or (selection is not None and selection not in ids):
            raise ValueError("Duplicate timer schedule or missing selection")
        canonical = _timer_data(
            ClockConfig.from_dict(raw["clock"]).clamped(),
            CountdownSettings(**raw["countdown"]).normalized(),
            bool(raw["visible"]),
            PacingMode(raw["pacing_mode"]),
            MeetingType(raw["last_meeting_type"]),
            schedules,
            selection,
        )
    except (AttributeError, KeyError, TypeError, OverflowError, RecursionError) as error:
        raise ValueError("Invalid timer settings") from error
    _require_exact(raw, canonical)
    return canonical


def write_timer(db: sqlite3.Connection, key: str, value: dict) -> None:
    """Apply a validated section to a new profile with its own revisions."""
    store = TimerStore(db, key)
    store.save_clock_config(ClockConfig.from_dict(value["clock"]))
    store.save_countdown(CountdownSettings(**value["countdown"]))
    store.set_timer_visible(value["visible"])
    store.save_pacing_mode(PacingMode(value["pacing_mode"]))
    store.save_last_meeting_type(MeetingType(value["last_meeting_type"]))
    for item in value["schedules"]:
        store.custom.save_schedule(_schedule(item))
    store.custom.save_selection(value["selection"])
    store.bump_revision()


def read_yeartext(db: sqlite3.Connection, key: str) -> dict | None:
    rows = db.execute(
        "SELECT year, language, quote, reference FROM yeartext_overrides "
        "WHERE profile_id=? ORDER BY year, language",
        (key,),
    )
    overrides = [
        {"year": year, "language": language, "quote": quote, "reference": reference}
        for year, language, quote, reference in rows
    ]
    return {"overrides": overrides} if overrides else None


def validate_yeartext(raw: object) -> dict:
    if not isinstance(raw, dict) or raw.keys() != {"overrides"} or not isinstance(raw["overrides"], list):
        raise ValueError("Invalid year text settings")
    editions = set()
    overrides = []
    for item in raw["overrides"]:
        if not isinstance(item, dict) or item.keys() != {"year", "language", "quote", "reference"}:
            raise ValueError("Invalid year text override")
        year, language = item["year"], _text(item["language"])
        if type(year) is not int or not 1 <= year <= 9999 or not MEDIA_LANGUAGE.fullmatch(language):
            raise ValueError("Invalid year text edition")
        if (year, language) in editions or not _text(item["quote"]).strip():
            raise ValueError("Duplicate or empty year text override")
        _text(item["reference"])
        editions.add((year, language))
        overrides.append(item.copy())
    return {"overrides": overrides}


def write_yeartext(db: sqlite3.Connection, key: str, value: dict) -> None:
    # Edition.write owns a separate connection and transaction. Only copy profile-owned rows here.
    db.executemany(
        "INSERT INTO yeartext_overrides(profile_id, year, language, quote, reference) "
        "VALUES (:profile_id, :year, :language, :quote, :reference)",
        (dict(item, profile_id=key) for item in value["overrides"]),
    )
