"""Shared verse gestures with separate recording policies for audio and timed pages."""

from dataclasses import dataclass, field

from . import domain
from .domain import Chapter, Clip, Intervals, Marker


def range_label(first: int, last: int) -> str:
    return str(first) if first == last else f"{first}–{last}"


def reference(chapter: Chapter, clips: tuple[Clip, ...]) -> str:
    label = f"{chapter.title} {chapter.number}"
    portions = ", ".join(range_label(c.first, c.last) for c in clips if c.first)
    return f"{label}:{portions}" if portions else label


def numbers(intervals: Intervals) -> list[int]:
    return [v for first, last in intervals for v in range(first, last + 1)]


@dataclass(slots=True, kw_only=True)
class VerseSelection:
    verses: tuple[int, ...] = ()
    whole: bool = False
    intervals: Intervals = ()
    anchor: int = 0

    @property
    def grid_verses(self) -> tuple[int, ...]:
        return self.verses

    @property
    def selected(self) -> list[int]:
        if self.whole:
            return list(self.verses)
        if not self.intervals:
            return []
        wanted = set(numbers(self.intervals))
        return [number for number in self.verses if number in wanted]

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

    def remove(self, index: int) -> None:
        if 0 <= index < len(self.intervals):
            self.intervals = self.intervals[:index] + self.intervals[index + 1 :]
            self.anchor = 0


@dataclass(slots=True)
class ChapterSelection(VerseSelection):
    chapter: Chapter
    text: dict[int, str] | None = None

    def _preview(self, requested: list[int]) -> str:
        text = self.text or {}
        return "\n\n".join(f"{v}\u2002{value}" for v in requested if (value := text.get(v)))


@dataclass(slots=True)
class AudioSelection(ChapterSelection):
    timeline: domain.Timeline = field(init=False)
    _planned: tuple[domain.Timeline, Intervals] | None = field(
        default=None, init=False, repr=False, compare=False
    )
    _clips: tuple[Clip, ...] = field(default=(), init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        self.timeline = domain.Timeline(self.chapter)
        self.verses = self.timeline.verses

    def supply_text(self, text: dict[int, str]) -> None:
        self.text = text
        if not text:
            return
        spoken = frozenset(v for v, value in text.items() if value.strip())
        self.timeline = domain.Timeline(self.chapter, spoken)
        self.verses = self.timeline.verses

    @property
    def clips(self) -> tuple[Clip, ...]:
        if not self.whole and not self.intervals:
            return ()
        key = self.timeline, self.intervals
        if key != self._planned:
            self._clips = self.timeline.plan(self.intervals)
            self._planned = key
        return self._clips

    @property
    def extra(self) -> list[int]:
        if self.whole or not (clips := self.clips):
            return []
        if any(not c.first for c in clips):
            covered = self.verses
        else:
            covered = numbers(tuple((c.first, c.last) for c in clips))
        return sorted(set(covered).difference(numbers(self.intervals)))

    @property
    def warning(self) -> str:
        warnings = {c.warning for c in self.clips}
        return next((w for w in ("chapter", "conflict", "group") if w in warnings), "")

    @property
    def preview(self) -> str:
        return self._preview(numbers(self.intervals) if self.intervals else list(self.text or {}))


@dataclass(slots=True)
class VideoSelection(ChapterSelection):
    """Only exact markers participate in gestures, even for Select All."""

    _grid: tuple[int, ...] = field(init=False)
    _runs: tuple[tuple[Marker, ...], ...] = field(default=(), init=False)

    def __post_init__(self) -> None:
        self._grid = domain.Timeline(self.chapter).verses

    def supply_text(self, text: dict[int, str]) -> None:
        self.reset(False)
        self.text = text
        spoken = frozenset(v for v, value in text.items() if value.strip())
        timeline = domain.Timeline(self.chapter, spoken)
        self._grid = tuple(sorted(spoken)) if text else self._grid
        self._runs = timeline.exact_runs()
        self.verses = tuple(marker.verse for run in self._runs for marker in run)

    @property
    def grid_verses(self) -> tuple[int, ...]:
        return self._grid

    def reset(self, whole: bool) -> None:
        VerseSelection.reset(self, whole and bool(self.verses))

    def choose(self, verse: int) -> None:
        VerseSelection.choose(self, verse)
        if self.intervals:
            # A range may cross disabled tiles. Show only the runs that will be exported.
            self.intervals = tuple((run[0].verse, run[-1].verse) for run in self.runs)

    @property
    def runs(self) -> tuple[tuple[Marker, ...], ...]:
        if self.whole:
            return self._runs
        return tuple(
            run[max(0, first - start) : last - start + 1]
            for run in self._runs
            for start in (run[0].verse,)
            for first, last in self.intervals
            if first <= run[-1].verse and last >= start
        )

    @property
    def coverage(self) -> str:
        ranges = ", ".join(range_label(run[0].verse, run[-1].verse) for run in self.runs)
        return f"{self.chapter.title} {self.chapter.number}:{ranges}" if ranges else ""

    @property
    def preview(self) -> str:
        return self._preview(self.selected or list(self.grid_verses))
