"""Only delivered frames count as progress, including repeats of static images."""

from collections.abc import Callable
from time import monotonic

type Observe = Callable[[float], bool]


class OutputFailure(RuntimeError):
    """A stable output error code suitable for the control channel."""


class Progress:
    def __init__(self) -> None:
        self._started = monotonic()
        self._last: float | None = None

    def delivered(self, now: float) -> None:
        self._last = now

    def ready(self, now: float, error: str = "") -> bool:
        last = self._last
        if now - (self._started if last is None else last) >= 2.0:
            raise OutputFailure(error or "output_no_frames")
        return last is not None
