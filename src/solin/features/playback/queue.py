"""One fixed sequence of occurrences and a cursor with an independent shuffle cycle."""

from dataclasses import dataclass
from enum import IntEnum
from random import randrange

from solin.core.media.framing import IDENTITY_IMAGE_TRANSFORM, ImageTransform
from solin.core.media.protocol import decode_trim_ms, fixed_end_ms


@dataclass(frozen=True, slots=True)
class Track:
    key: str
    path: str
    title: str
    duration: int
    media_type: str
    artwork: str = ""
    framing: ImageTransform = IDENTITY_IMAGE_TRANSFORM
    context: str = ""
    start_trim_ticks: int = 0
    end_trim_ticks: int = 0
    song: bool = False
    base_duration_ticks: int = 0
    checksum: str = ""

    @property
    def playable_duration(self) -> int:
        """Round both boundaries inward to match the millisecond transport."""
        start = decode_trim_ms(self.start_trim_ticks)
        end = fixed_end_ms(self.base_duration_ticks, self.end_trim_ticks)
        if end is not None:
            return max(0, end - start)
        remaining = max(0, self.duration - start)
        tail = decode_trim_ms(self.end_trim_ticks)
        return remaining - tail if tail < remaining else remaining


class Order(IntEnum):
    OFF = 0
    NEXT = 1
    RANDOM = 2


class Queue:
    def __init__(self, tracks: tuple[Track, ...], index: int, order: int):
        if not 0 <= index < len(tracks):
            raise ValueError("Invalid starting track")
        self.tracks = tracks
        self.index = index
        self.set_order(order)

    def set_order(self, order: int) -> None:
        self.order = Order(order)
        self.remaining = list(range(len(self.tracks))) if self.order == Order.RANDOM else []
        self.select(self.index)

    def select(self, index: int) -> None:
        self.index = index % len(self.tracks)
        if self.index in self.remaining:
            self.remaining.remove(self.index)

    def advance(self, repeat: bool) -> bool:
        if self.order == Order.OFF or len(self.tracks) == 1:
            return repeat
        if self.order == Order.NEXT:
            if self.index + 1 == len(self.tracks) and not repeat:
                return False
            self.select(self.index + 1)
            return True

        # Keep the last occurrence out of the first draw of the new cycle.
        restart = not self.remaining
        if restart:
            if not repeat:
                return False
            self.set_order(self.order)
        slot = randrange(len(self.remaining))
        previous, self.index = self.index, self.remaining[slot]
        self.remaining[slot] = self.remaining[-1]
        self.remaining.pop()
        if restart:
            self.remaining.append(previous)
        return True
