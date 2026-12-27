"""Persistent media metadata independent of the destination and current file location."""

from dataclasses import asdict, dataclass, replace
from typing import Self


def ticks(value: object) -> int:
    return value if type(value) is int and 0 <= value < 2**63 else 0


def verse_ranges(value: object) -> tuple[tuple[int, int], ...]:
    """Read ordered, inclusive intervals without expanding individual verses."""
    if not isinstance(value, (list, tuple)):
        raise ValueError("Expected verse intervals")
    result: list[tuple[int, int]] = []
    previous = 0
    for pair in value:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError("Invalid verse interval")
        first, last = pair
        if not previous < ticks(first) <= ticks(last) <= 999:
            raise ValueError("Invalid verse order")
        result.append((first, last))
        previous = last
    return tuple(result)


@dataclass(frozen=True, slots=True)
class MediaDetails:
    start_trim_ticks: int = 0
    end_trim_ticks: int = 0
    base_duration_ticks: int = 0
    key_symbol: str = ""
    track: int = 0
    issue_tag: int = 0
    doc_id: int = 0
    meps_language: int = 0
    language: str = ""
    original_filename: str = ""
    source_url: str = ""
    end_action: int | None = None
    accuracy: int | None = None
    title_pending: bool = False
    book_number: int = 0
    checksum: str = ""
    requested_verses: tuple[tuple[int, int], ...] = ()

    @property
    def trimmed(self) -> bool:
        return bool(self.start_trim_ticks or self.end_trim_ticks)

    @property
    def resolvable(self) -> bool:
        return bool(self.key_symbol or self.doc_id)

    @property
    def is_nwt(self) -> bool:
        return self.key_symbol.strip().lower() == "nwt"

    @property
    def has_chapter(self) -> bool:
        return self.is_nwt and 1 <= self.book_number <= 66 and 1 <= self.track <= 150

    def chapter_recording(self, url: str, checksum: str, duration_ticks: int) -> Self | None:
        """Keep a cut pending if the recording changed or the interval no longer fits."""
        if self.checksum:
            if self.checksum.lower() != checksum.lower():
                return None
        elif self.trimmed:
            # Compare independent timebases before adopting the recording's duration.
            if self.base_duration_ticks <= 0 or duration_ticks <= 0:
                return None
            if abs(self.base_duration_ticks - duration_ticks) >= 10_000:
                return None
        base = self.base_duration_ticks or duration_ticks
        if self.trimmed and base - self.start_trim_ticks - self.end_trim_ticks < 1_000_000:
            return None
        return replace(self, checksum=checksum, source_url=url, base_duration_ticks=base)

    def duration(self, original_ms: int) -> int:
        if not self.trimmed:
            return original_ms
        return max(
            0,
            ((self.base_duration_ticks or original_ms * 10000) - self.start_trim_ticks - self.end_trim_ticks)
            // 10000,
        )

    def cut(self, start: int, end: int, base: int) -> Self:
        if (ticks(start), ticks(end), ticks(base)) != (start, end, base) or base - start - end < 1_000_000:
            raise ValueError("Invalid playback range")
        return replace(self, start_trim_ticks=start, end_trim_ticks=end, base_duration_ticks=base)

    def record(self) -> dict:
        record = {
            k: v for k, v in asdict(self).items() if v or (k in ("accuracy", "end_action") and v is not None)
        }
        if self.requested_verses:
            record["requested_verses"] = [list(pair) for pair in self.requested_verses]
        return record

    @classmethod
    def from_item(cls, item: dict) -> Self:
        def integer(field: str) -> int:
            value = item.get(field)
            if isinstance(value, str) and value.isdecimal() and len(value) < 20:
                value = int(value)
            return ticks(value)

        def text(field: str) -> str:
            value = item.get(field)
            return value if isinstance(value, str) else ""

        a, b, d = (integer(k) for k in ("start_trim_ticks", "end_trim_ticks", "base_duration_ticks"))
        if d and (a or b) and d - a - b < 1_000_000 and text("key_symbol").strip().lower() == "nwt":
            raise ValueError("Invalid chapter playback range")
        if d and a + b >= d:
            a = b = 0
        return cls(
            a,
            b,
            d,
            text("key_symbol"),
            integer("track"),
            integer("issue_tag"),
            integer("doc_id") or integer("meps_doc_id"),
            integer("meps_language") or integer("language"),
            text("language"),
            text("original_filename"),
            text("source_url"),
            *(item[k] if type(item.get(k)) is int else None for k in ("end_action", "accuracy")),
            title_pending=item.get("title_pending") is True,
            book_number=integer("book_number"),
            checksum=text("checksum"),
            requested_verses=verse_ranges(item.get("requested_verses", ())),
        )
