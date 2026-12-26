"""Project a single committed plan and clock reading into a printable schedule."""

from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from itertools import groupby
from math import floor
from threading import Event

from PySide6.QtCore import QCoreApplication, QDate, QDateTime, QLocale

from solin.core.clock_text import clock_text

from .models import CUSTOM_SECTION_COLOR_PRESETS, PartState, Section
from .pacing_models import PacingMode
from .snapshots import Group, Part, Plan, Reading
from .titles import capture_part_titles, meeting_title, section_title

_COLORS = dict(CUSTOM_SECTION_COLOR_PRESETS)
_ACCENTS: dict[str, str] = {
    Section.TREASURES: _COLORS["teal"],
    Section.MINISTRY: _COLORS["gold"],
    Section.LIVING: _COLORS["crimson"],
    Section.PUBLIC_TALK: _COLORS["amber"],
    Section.WATCHTOWER: _COLORS["indigo"],
}


@dataclass(frozen=True, slots=True)
class Labels:
    title: str
    meeting: str
    part: Callable[[Part, int], str]
    sections: dict[str, str]
    states: dict[PartState, str]
    columns: tuple[str, ...]
    summary: tuple[str, ...]
    total: str
    adjusted: str
    page: str

    @classmethod
    def capture(cls, plan: Plan) -> "Labels":
        return cls(
            plan.custom.title if plan.custom else QCoreApplication.translate("Timer", "Meeting timer report"),
            meeting_title(plan.meeting),
            capture_part_titles(),
            {key: section_title(key) for key in _ACCENTS},
            {
                PartState.IDLE: QCoreApplication.translate("Timer", "Not started"),
                PartState.RUNNING: QCoreApplication.translate("Timer", "Running"),
                PartState.STOPPED: QCoreApplication.translate("Timer", "Completed"),
            },
            (
                "#",
                QCoreApplication.translate("Timer", "Part"),
                QCoreApplication.translate("Timer", "Planned"),
                QCoreApplication.translate("Timer", "Started"),
                QCoreApplication.translate("Timer", "Finished"),
                QCoreApplication.translate("Timer", "Duration"),
                "±",
                QCoreApplication.translate("Timer", "Status"),
            ),
            (
                QCoreApplication.translate("Timer", "Generated"),
                QCoreApplication.translate("Timer", "Within time"),
                QCoreApplication.translate("Timer", "Over time"),
                QCoreApplication.translate("Timer", "Planned start"),
                QCoreApplication.translate("Timer", "Planned end"),
                QCoreApplication.translate("Timer", "Estimated end"),
            ),
            QCoreApplication.translate("Timer", "Total %1"),
            QCoreApplication.translate("Timer", "Adjusted"),
            QCoreApplication.translate("Timer", "Page %1"),
        )


def duration(seconds: float) -> str:
    hours, remainder = divmod(round(seconds), 3600)
    minutes, seconds = divmod(remainder, 60)
    prefix = f"{hours}:" if hours else ""
    return f"{prefix}{minutes:02}:{seconds:02}"


@dataclass(frozen=True, slots=True)
class Row:
    number: int | None
    title: str
    planned: str
    adjusted: str
    start: str
    finish: str
    elapsed: str
    delta: int | None
    state: PartState


@dataclass(frozen=True, slots=True)
class Block:
    title: str
    accent: str | None
    total: str
    rows: list[Row]


@dataclass(frozen=True, slots=True)
class Report:
    labels: Labels
    subtitle: str
    summary: list[tuple[str, str]]
    blocks: list[Block]


def _groups(plan: Plan, labels: Labels) -> Iterator[tuple[str, str | None, tuple[Part, ...]]]:
    if plan.custom:
        for entry in plan.entries:
            if isinstance(entry, Group):
                if entry.parts:
                    yield entry.title, entry.color, entry.parts
            else:
                yield "", None, (entry,)
    else:
        for key, parts in groupby(plan.parts(), lambda part: part.section_id or ""):
            yield labels.sections.get(key, ""), _ACCENTS.get(key), tuple(parts)


def build_report(plan: Plan, reading: Reading, labels: Labels, language: str, stop: Event) -> Report | None:
    locale = QLocale(language)
    short = QLocale.FormatType.ShortFormat

    def clock(epoch: float | None) -> str:
        if epoch is None:
            return ""
        return clock_text(locale, QDateTime.fromSecsSinceEpoch(floor(epoch)).time())

    def stamp(epoch: float) -> str:
        return locale.toString(QDateTime.fromSecsSinceEpoch(floor(epoch)), short)

    timer = reading.timer
    window = plan.run.window if plan.run else plan.window
    paced = reading.pacing.mode is not PacingMode.OFF and window is not None
    blocks = []
    within = over = number = 0
    indices: Counter[str | None] = Counter()
    for title, accent, parts in _groups(plan, labels):
        rows = []
        total = 0
        for part in parts:
            if stop.is_set():
                return None
            total += part.planned_seconds
            indices[part.section_id] += 1
            if part.numbered:
                number += 1
            target = part.target_seconds if paced else part.planned_seconds
            elapsed = part.accumulated_seconds
            delta = None
            if part.state is PartState.RUNNING:
                if timer.active_part_id != part.id or timer.state is not PartState.RUNNING:
                    raise ValueError("Inconsistent live timer reading")
                elapsed = timer.elapsed_seconds
            if part.state is not PartState.IDLE:
                delta = round(elapsed - target)
                if part.state is PartState.STOPPED:
                    if delta > 0:
                        over += 1
                    else:
                        within += 1
            rows.append(
                Row(
                    number if part.numbered else None,
                    labels.part(part, indices[part.section_id]),
                    duration(part.planned_seconds),
                    duration(target) if target != part.planned_seconds else "",
                    clock(part.started_at),
                    clock(part.finished_at),
                    duration(elapsed) if delta is not None else "",
                    delta,
                    part.state,
                )
            )
        blocks.append(Block(title, accent, labels.total.replace("%1", duration(total)), rows))

    if not blocks:
        return None
    subtitle = ""
    if not plan.custom:
        monday = QDate(plan.week.year, plan.week.month, plan.week.day)
        week = f"{locale.toString(monday, short)} – {locale.toString(monday.addDays(6), short)}"
        subtitle = f"{labels.meeting}    ·    {week}"
    values = [stamp(timer.wall_clock_epoch), locale.toString(within), locale.toString(over)]
    projection = reading.pacing.projection
    if paced and projection:
        values.extend(
            map(stamp, (projection.start_epoch, projection.end_epoch, projection.adjusted_end_epoch))
        )
    return Report(labels, subtitle, list(zip(labels.summary, values, strict=False)), blocks)
