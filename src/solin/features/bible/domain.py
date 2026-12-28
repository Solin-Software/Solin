"""Bible audio selection and absolute chapter timings."""

from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import dataclass
from itertools import accumulate, pairwise
from typing import Literal

type Intervals = tuple[tuple[int, int], ...]

_MIN_CUT_MS = 100
_MAX_VERSE = 176


@dataclass(frozen=True, slots=True)
class Marker:
    verse: int
    start_ms: int
    end_ms: int


@dataclass(frozen=True, slots=True)
class Chapter:
    """One recording, with the localized book name as its title."""

    book: int
    number: int
    title: str
    url: str
    checksum: str
    duration_ms: int
    markers: tuple[Marker, ...]


@dataclass(frozen=True, slots=True)
class Book:
    number: int
    title: str


@dataclass(frozen=True, slots=True)
class Clip:
    first: int
    last: int
    start_ms: int
    end_ms: int
    requested: Intervals
    warning: str = ""


def _verse(value: int) -> bool:
    return type(value) is int and 1 <= value <= _MAX_VERSE


def _normalize(intervals: Intervals) -> Intervals:
    ordered = []
    for first, last in intervals:
        if not _verse(first) or not _verse(last):
            raise ValueError("Invalid verse number")
        ordered.append((min(first, last), max(first, last)))
    merged: list[tuple[int, int]] = []
    for first, last in sorted(ordered):
        if merged and first <= merged[-1][1] + 1:
            merged[-1] = merged[-1][0], max(last, merged[-1][1])
        else:
            merged.append((first, last))
    return tuple(merged)


def select(intervals: Intervals, first: int, last: int) -> Intervals:
    """Add an inclusive range in either direction to this confirmation."""
    return _normalize((*intervals, (first, last)))


@dataclass(frozen=True, slots=True)
class Position:
    kind: Literal["intro", "gap", "verse", "group", "conflict"]
    first: int = 0
    last: int = 0


def _markers(chapter: Chapter) -> tuple[Marker, ...]:
    """Keep all occurrences. Invalid timing data cannot support individual cuts."""
    if (
        type(chapter.book) is not int
        or not 1 <= chapter.book <= 66
        or type(chapter.number) is not int
        or not 1 <= chapter.number <= 150
        or type(chapter.duration_ms) is not int
        or chapter.duration_ms <= 0
    ):
        raise ValueError("Invalid chapter identity or duration")
    for marker in chapter.markers:
        if (
            type(marker.verse) is not int
            or not 0 <= marker.verse <= 999
            or type(marker.start_ms) is not int
            or type(marker.end_ms) is not int
            or not 0 <= marker.start_ms < min(marker.end_ms, chapter.duration_ms)
        ):
            return ()
    return tuple(sorted(chapter.markers, key=lambda m: m.start_ms))


def _ordered(markers: tuple[Marker, ...], excluded: set[int]) -> set[int]:
    """Indices with all preceding numbers smaller and all following numbers larger."""
    eligible = [
        i for i, marker in enumerate(markers) if _verse(marker.verse) and marker.verse not in excluded
    ]
    lower, upper = -1, _MAX_VERSE + 1
    ordered = set(eligible)
    for i, j in zip(eligible, reversed(eligible), strict=True):
        if markers[i].verse <= lower:
            ordered.discard(i)
        if markers[j].verse >= upper:
            ordered.discard(j)
        lower = max(lower, markers[i].verse)
        upper = min(upper, markers[j].verse)
    return ordered


def _candidates(counts: Counter[int], spoken: frozenset[int] | None) -> tuple[int, ...]:
    if not counts:
        return ()
    if spoken is not None:
        return tuple(sorted(spoken))
    # A single missing number may be grouped. A distant anchor alone is
    # insufficient evidence to populate a long run of missing references.
    missing = {a + 1 for a, b in pairwise(sorted(counts)) if b == a + 2}
    return tuple(sorted(counts.keys() | missing))


def _combine(left: Clip, right: Clip, requested: Intervals) -> Clip:
    first = min(left.first, right.first)
    last = max(left.last, right.last)
    warning = ""
    if requested != ((first, last),):
        warning = "conflict" if "conflict" in (left.warning, right.warning) else "group"
    return Clip(
        first, last, min(left.start_ms, right.start_ms), max(left.end_ms, right.end_ms), requested, warning
    )


class Timeline:
    """Index one recording for repeated absolute position queries and selection."""

    def __init__(self, chapter: Chapter, spoken: frozenset[int] | None = None):
        if spoken is not None and not all(_verse(v) for v in spoken):
            raise ValueError("Invalid verse number in text")
        self._duration = chapter.duration_ms
        self._markers = markers = _markers(chapter)
        self._starts = tuple(m.start_ms for m in markers)
        self._ends = tuple(accumulate((m.end_ms for m in markers), max))
        self._coverage: dict[int, Clip] = {}
        # Preserve non-verse catalog markers in time order so they interrupt
        # grouping without becoming selectable references.
        counts = Counter(m.verse for m in markers if _verse(m.verse))
        self.verses = _candidates(counts, spoken)
        unavailable = counts.keys() - self.verses
        repeated = {v for v, count in counts.items() if count > 1}
        isolated = {
            i
            for i, m in enumerate(markers)
            if _verse(m.verse)
            and m.verse not in unavailable
            and (i == 0 or self._ends[i - 1] <= m.start_ms)
            and (i + 1 == len(markers) or m.end_ms <= markers[i + 1].start_ms)
        }
        # A repeated label may straddle clean verses. Keep those direct cuts,
        # but only use globally ordered markers to bound the disputed region.
        reliable = isolated & _ordered(markers, repeated | unavailable)
        anchors = sorted(reliable & _ordered(markers, unavailable))
        for i in reliable:
            m = markers[i]
            self._coverage[m.verse] = Clip(m.verse, m.verse, m.start_ms, min(m.end_ms, self._duration), ())
        for i, j in pairwise(anchors):
            left, right = markers[i], markers[j]
            between = self.verses[
                bisect_right(self.verses, left.verse) : bisect_left(self.verses, right.verse)
            ]
            if not between:
                continue
            if j == i + 1:
                proposal = Clip(left.verse, between[-1], left.start_ms, left.end_ms, (), "group")
                self._coverage[left.verse] = proposal
            elif len(between) == 1 and between[0] not in counts:
                # Do not relabel an unrelated marker as an exact match.
                continue
            else:
                proposal = Clip(between[0], between[-1], left.end_ms, right.start_ms, (), "conflict")
            for verse in between:
                self._coverage.setdefault(verse, proposal)

    def exact_runs(self) -> tuple[tuple[Marker, ...], ...]:
        """Consecutive, individually timed verses. Never bridge a disputed marker."""
        runs: list[list[Marker]] = []
        previous: Marker | None = None
        for marker in self._markers:
            clip = self._coverage.get(marker.verse)
            if (
                not clip
                or clip.warning
                or marker.end_ms > self._duration
                or marker.end_ms - marker.start_ms < _MIN_CUT_MS
            ):
                previous = None
                continue
            if previous is None or marker.verse != previous.verse + 1:
                runs.append([])
            runs[-1].append(marker)
            previous = marker
        return tuple(tuple(run) for run in runs)

    def at(self, position_ms: int) -> Position:
        """Resolve a chapter-absolute time. Endpoints are exclusive, including at EOF."""
        if type(position_ms) is not int:
            raise ValueError("Expected integer milliseconds")
        if not self._markers or not 0 <= position_ms < self._duration:
            return Position("gap")
        i = bisect_right(self._starts, position_ms) - 1
        if i < 0:
            return Position("intro")
        if position_ms >= self._ends[i]:
            return Position("gap")
        marker = self._markers[i]
        if not marker.verse and i == 0:
            return Position("intro")
        clip = self._coverage.get(marker.verse)
        if not clip or clip.warning == "conflict":
            return Position("conflict")
        return Position("group" if clip.warning else "verse", clip.first, clip.last)

    def plan(self, intervals: Intervals) -> tuple[Clip, ...]:
        """Offer cuts or a warned chapter alternative preserving the entire request."""
        requested = _normalize(intervals)
        if not requested:
            return (Clip(0, 0, 0, self._duration, ()),)
        clips: list[Clip] = []
        for first, last in requested:
            left, right = self._coverage.get(first), self._coverage.get(last)
            if left is None or right is None:
                return (Clip(0, 0, 0, self._duration, requested, "chapter"),)
            clip = _combine(left, right, ((first, last),))
            while clips and clips[-1].end_ms > clip.start_ms:
                previous = clips.pop()
                clip = _combine(previous, clip, previous.requested + clip.requested)
            clips.append(clip)
        if any(c.end_ms - c.start_ms < _MIN_CUT_MS for c in clips):
            return (Clip(0, 0, 0, self._duration, requested, "chapter"),)
        return tuple(clips)
