"""Read BGRA preview frames and capture shared-memory diagnostics."""

from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass, field
import struct
import time

from solin.controllers.shared_memory_preview_egress import SharedMemoryPreviewEgressController
from solin.core.scenes.content_frame_channel import SharedFrameChannelReader, _SEQ_OFFSET
from solin.core.scenes.model import VideoPixelFormat


@dataclass(frozen=True, slots=True)
class BgraFrame:
    sequence: int
    width: int
    height: int
    pixels: bytes
    pixel_format: VideoPixelFormat = VideoPixelFormat.BGRA


@dataclass(slots=True)
class PixelWaitProbe:
    read_attempts: int = 0
    read_timeouts: int = 0
    frames: int = 0
    last_frame: BgraFrame | None = None
    empty_reads: Counter[str] = field(default_factory=Counter)
    channel_samples: deque[tuple[int, int, int]] = field(default_factory=lambda: deque(maxlen=8))
    read_total_ms: float = 0.0
    read_maximum_ms: float = 0.0

    def read_latest(self, subscriber: BgraEgress) -> BgraFrame | None:
        self.read_attempts += 1
        sequence_before = subscriber.channel_sequence()
        started = time.perf_counter()
        timed_out = False
        try:
            candidate = subscriber.read_latest()
        except TimeoutError:
            self.read_timeouts += 1
            timed_out = True
            candidate = None
        elapsed_ms = (time.perf_counter() - started) * 1000
        self.read_total_ms += elapsed_ms
        self.read_maximum_ms = max(self.read_maximum_ms, elapsed_ms)
        if candidate is not None:
            self.frames += 1
            self.last_frame = candidate
        else:
            sequence_after = subscriber.channel_sequence()
            last_delivered = subscriber._reader._last_seq
            sample = (sequence_before, sequence_after, last_delivered)
            if not self.channel_samples or self.channel_samples[-1] != sample:
                self.channel_samples.append(sample)
            # These snapshots bracket the public read, not its internal copy.
            # A stable unmatched header does not prove why that copy was rejected.
            if timed_out:
                return None
            if sequence_before != sequence_after:
                reason = "header_changed_during_read"
            elif sequence_before == 0:
                reason = "not_published"
            elif sequence_before & 1:
                reason = "observed_odd_sequence"
            elif sequence_before == last_delivered:
                reason = "already_delivered"
            else:
                reason = "stable_unaccepted"
            self.empty_reads[reason] += 1
        return candidate

    def observation(self, *, aspect_ratio: bool = False) -> dict[str, object]:
        frame = self.last_frame
        points = ((200, 900), (200, 200), (1700, 200), (1700, 900), (1200, 700))
        if aspect_ratio and frame is not None:
            points = ((frame.width // 2, frame.height // 2), (0, frame.height // 2),
                      (239, frame.height // 2), (240, frame.height // 2),
                      (1679, frame.height // 2), (1680, frame.height // 2),
                      (frame.width - 1, frame.height // 2))
        return {
            "read_attempts": self.read_attempts,
            "read_timeouts": self.read_timeouts,
            "frames": self.frames,
            "read_total_ms": round(self.read_total_ms, 3),
            "read_maximum_ms": round(self.read_maximum_ms, 3),
            "empty_reads": dict(self.empty_reads),
            "channel_samples_before_after_last": list(self.channel_samples),
            "last_frame": None if frame is None else {
                "sequence": frame.sequence,
                "size": (frame.width, frame.height),
                "pixels": [
                    (x, y, bgra_pixel(frame, x, y).hex())
                    for x, y in points
                ],
            },
        }


class BgraEgress:
    """Observe the app-owned libobs egress without depending on Qt dispatch."""

    def __init__(self, width: int, height: int, *, channel_id: str) -> None:
        self._controller = SharedMemoryPreviewEgressController(width, height, channel_id=channel_id)
        descriptor = self._controller.descriptor
        assert descriptor is not None
        self.descriptor = descriptor
        self._reader = SharedFrameChannelReader(descriptor.handle_token, width, height)

    def read_latest(self) -> BgraFrame | None:
        frame = self._reader.read_latest()
        if frame is None:
            return None
        assert frame.stride == frame.width * 4
        return BgraFrame(
            sequence=self._reader._last_seq,
            width=frame.width,
            height=frame.height,
            pixel_format=VideoPixelFormat.BGRA,
            pixels=frame.data,
        )

    def channel_sequence(self) -> int:
        assert self._reader._buf is not None
        return struct.unpack_from("<Q", self._reader._buf, _SEQ_OFFSET)[0]

    def close(self) -> None:
        self._reader.close()
        self._controller.close()


def bgra_pixel(frame: BgraFrame, x: int, y: int) -> bytes:
    offset = (y * frame.width + x) * 4
    return frame.pixels[offset : offset + 4]
