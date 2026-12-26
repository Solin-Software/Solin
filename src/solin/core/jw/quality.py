"""Shared JW video height preference and fallback order."""

import re
from collections.abc import Iterable

HEIGHTS: tuple[int, ...] = (1080, 720, 480, 360, 240, 180)
DEFAULT_HEIGHT = 720


def label_height(label: str) -> int:
    """Read the nominal JW tier, which can differ from the encoded frame height."""
    match = re.fullmatch(r"([0-9]{1,5})p?", label.strip(), re.IGNORECASE)
    return int(match[1]) if match else 0


def choose_height(available: Iterable[int], preferred: int) -> int:
    """Use the best height at or below the preference, then the nearest above."""
    below = above = 0
    for height in available:
        if height <= 0:
            continue
        if height == preferred:
            return height
        if below < height < preferred:
            below = height
        elif height > preferred and (not above or height < above):
            above = height
    return below or above
