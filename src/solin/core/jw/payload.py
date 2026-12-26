"""Validated fields shared by JW catalog responses. Unusable values become empty ones."""

import re
from collections.abc import Iterator

from .transport import validate_url

_LONGEST = (2**63 - 1) / 10_000_000  # Stored timings count 100 ns ticks in 64 bits
# Prefer landscape artwork, then whatever shape the item was published with.
_SHAPES = ("wss", "lsr", "sqr", "pnr", "lss", "sqs", "pns", "cvr")


def rows(value: object) -> Iterator[dict]:
    if isinstance(value, list):
        yield from (row for row in value if isinstance(row, dict))


def text(value: object) -> str:
    if not isinstance(value, str) or re.search(r"[\x00-\x1f\ud800-\udfff]", value):
        return ""
    return value.strip()


def line(value: object) -> str:
    """Display text published with stray line breaks."""
    return text(" ".join(value.split())) if isinstance(value, str) else ""


def url(value: object) -> str:
    link = text(value)
    if not link or " " in link:
        return ""
    try:
        validate_url(link)
    except ValueError:
        return ""
    return link


def seconds(*sources: dict) -> float:
    """First usable duration, in order of preference. Published values can be finer than a millisecond."""
    for source in sources:
        raw = source.get("duration")
        if isinstance(raw, bool) or not isinstance(raw, int | float | str):
            continue
        try:
            value = float(raw)
        except (ValueError, OverflowError):
            continue
        if 0 < value < _LONGEST:
            return value
    return 0.0


def duration_ms(*sources: dict) -> int:
    return round(seconds(*sources) * 1000)


def thumbnail(item: dict) -> str:
    image = item.get("trackImage")
    if direct := url(image.get("url") if isinstance(image, dict) else image):
        return direct
    images = item.get("images")
    if isinstance(images, dict):
        for shape in _SHAPES:
            section = images.get(shape)
            if isinstance(section, dict):
                for size in ("sm", "md", "lg", "xl"):
                    if candidate := url(section.get(size)):
                        return candidate
    return ""
