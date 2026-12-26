"""Worker-owned native capabilities for one Zoom share operation."""

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol

type Point = tuple[int, int]
type Cancelled = Callable[[], bool]
CLICK_INTERVAL_MS = 120


@dataclass(frozen=True, slots=True)
class Window:
    handle: int
    pid: int
    x: int
    y: int
    width: int
    height: int
    window_class: str = ""

    @property
    def area(self) -> int:
        return self.width * self.height

    def candidate(self, point: Point) -> bool:
        x, y = point
        return (
            self.window_class.casefold() != "monitornumberindicatorwnd"
            and self.width >= 600
            and self.height >= 400
            and self.x <= x < self.x + self.width
            and self.y <= y < self.y + self.height
        )


_ALIASES = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "shift": "shift",
    "alt": "alt",
    "option": "alt",
    "meta": "meta",
    "cmd": "meta",
    "command": "meta",
    "win": "meta",
    "windows": "meta",
}


@dataclass(frozen=True, slots=True)
class Chord:
    modifiers: tuple[str, ...]
    key: str

    @property
    def name(self) -> str:
        return self.key.lower().replace(" ", "")


def parse_hotkey(text: str, *, apple: bool = False) -> Chord | None:
    """Use the first Qt PortableText chord, including literal comma and plus keys."""
    text = text.strip()
    first, sep, _ = text.partition(",")
    if sep and (not first or first.rstrip().endswith("+")):
        first += ","
    first = first.strip()
    if first == "+" or first.endswith("++"):
        first = first[:-1] + "Plus"
    *prefix, key = (token.strip() for token in first.split("+"))
    if not key or not key.isprintable() or key.casefold() in _ALIASES:
        return None
    modifiers: list[str] = []
    for token in prefix:
        modifier = _ALIASES.get(token.casefold())
        if apple and token.casefold() in {"cmd", "command"}:
            modifier = "ctrl"
        if modifier is None:
            return None
        if modifier not in modifiers:
            modifiers.append(modifier)
    return Chord(tuple(modifiers), key)


def never_cancelled() -> bool:
    return False


class Desktop(Protocol):
    """Unknown ownership or enumeration must abort, never look like dialog exit."""

    def session(self) -> AbstractContextManager[None]: ...
    def cursor(self) -> Point | None: ...
    def windows(self) -> dict[int, Window] | None: ...
    def owns(self, window: Window, point: Point) -> bool | None: ...
    def send(self, chord: Chord, cancelled: Cancelled) -> bool: ...
    def double_click(self, point: Point, cancelled: Cancelled) -> bool: ...
