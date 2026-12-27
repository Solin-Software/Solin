"""One chapter's selection and its proposed coverage, independent of the dialog."""

from dataclasses import dataclass, field

from . import domain
from .domain import Chapter, Clip, Intervals


def range_label(first: int, last: int) -> str:
    return str(first) if first == last else f"{first}–{last}"


def reference(chapter: Chapter, clips: tuple[Clip, ...]) -> str:
    label = f"{chapter.title} {chapter.number}"
    portions = ", ".join(range_label(c.first, c.last) for c in clips if c.first)
    return f"{label}:{portions}" if portions else label


def numbers(intervals: Intervals) -> list[int]:
    return [v for first, last in intervals for v in range(first, last + 1)]


@dataclass(slots=True)
class Selection:
    chapter: Chapter
    whole: bool = False
    intervals: Intervals = ()
    anchor: int = 0
    text: dict[int, str] | None = None
    timeline: domain.Timeline = field(init=False)
    clips: tuple[Clip, ...] = field(init=False)

    def __post_init__(self) -> None:
        self.timeline = domain.Timeline(self.chapter)
        self.recalculate()

    @property
    def verses(self) -> tuple[int, ...]:
        return self.timeline.verses

    @property
    def selected(self) -> list[int]:
        return list(self.verses) if self.whole else numbers(self.intervals)

    def supply_text(self, text: dict[int, str]) -> None:
        self.text = text
        if not text:
            return
        spoken = frozenset(v for v, value in text.items() if value.strip())
        self.timeline = domain.Timeline(self.chapter, spoken)
        self.recalculate()

    def recalculate(self) -> None:
        if not self.whole and not self.intervals:
            self.clips = ()
            return
        self.clips = self.timeline.plan(self.intervals)

    def choose(self, verse: int) -> None:
        if verse not in self.verses:
            return
        if not self.anchor and verse in self.selected:
            self.intervals = self._without(verse)
            self.whole = False
        else:
            self.intervals = domain.select(self.intervals, self.anchor or verse, verse)
            self.anchor = 0 if self.anchor else verse
            if len(self.verses) > 1 and set(self.verses).issubset(self.selected):
                self.reset(True)
                return
        self.recalculate()

    def _without(self, verse: int) -> Intervals:
        """Split at selectable neighbors, skipping editorial gaps in the numbering."""
        ranges = ((self.verses[0], self.verses[-1]),) if self.whole else self.intervals
        remaining = []
        for first, last in ranges:
            if not first <= verse <= last:
                remaining.append((first, last))
                continue
            before = [v for v in self.verses if first <= v < verse]
            after = [v for v in self.verses if verse < v <= last]
            if before:
                remaining.append((before[0], before[-1]))
            if after:
                remaining.append((after[0], after[-1]))
        return tuple(remaining)

    def reset(self, whole: bool) -> None:
        self.anchor = 0
        self.whole = whole
        self.intervals = ()
        self.recalculate()

    def remove(self, index: int) -> None:
        if 0 <= index < len(self.intervals):
            self.intervals = self.intervals[:index] + self.intervals[index + 1 :]
            self.anchor = 0
            self.recalculate()

    @property
    def extra(self) -> list[int]:
        if self.whole or not self.clips:
            return []
        if any(not c.first for c in self.clips):
            covered = self.verses
        else:
            covered = numbers(tuple((c.first, c.last) for c in self.clips))
        return sorted(set(covered).difference(numbers(self.intervals)))

    @property
    def warning(self) -> str:
        warnings = {c.warning for c in self.clips}
        return next((w for w in ("chapter", "conflict", "group") if w in warnings), "")

    @property
    def preview(self) -> str:
        text = self.text
        if not text:
            return ""
        requested = numbers(self.intervals) if self.intervals else text
        return "\n\n".join(f"{v}\u2002{value}" for v in requested if (value := text.get(v)))
