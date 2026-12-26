"""Exact capture formats and bounds shared by native adapters and the helper wire."""

import logging
from collections.abc import Callable, Iterable, Iterator
from dataclasses import asdict, dataclass
from fractions import Fraction
from math import ceil, gcd
from operator import itemgetter

MAX_DEVICES = 64
MAX_MODES = 4096
RAW = "video/x-raw"
JPEG = "image/jpeg"
H264 = "video/x-h264"
RATES = tuple(map(Fraction, (60, 50, 30, 25, 24, 20, 15, 10, 5, 1))) + (
    Fraction(60000, 1001),
    Fraction(30000, 1001),
    Fraction(24000, 1001),
)

_MIN_INTERVAL = Fraction(1, 60)
_FORMAT_FIELDS = ("width", "height", "pixelFormat", "mediaType", "nativeFormat")
_format_key = itemgetter(*_FORMAT_FIELDS)


@dataclass(frozen=True, slots=True)
class FrameIntervals:
    """Frame durations in seconds. A step is relative to the shortest native duration."""

    shortest: Fraction
    longest: Fraction
    step: Fraction | None = None

    def __post_init__(self) -> None:
        if not 0 < self.shortest <= self.longest or self.step is not None and self.step <= 0:
            raise ValueError("Invalid frame interval range")

    def contains(self, interval: Fraction) -> bool:
        return self.shortest <= interval <= self.longest and (
            self.step is None or (interval - self.shortest) % self.step == 0
        )

    def _first(self) -> Fraction:
        if self.step is None:
            return max(self.shortest, _MIN_INTERVAL)
        offset = max(0, ceil((_MIN_INTERVAL - self.shortest) / self.step))
        return self.shortest + offset * self.step

    def samples(self) -> Iterator[Fraction]:
        found = False
        for fps in dict.fromkeys((*RATES, 1 / self.shortest, 1 / self.longest)):
            if fps <= 60 and self.contains(1 / fps):
                yield fps
                found = True
        # The fastest rate can exceed the budget and the upper bound can be off-grid.
        if not found and (first := self._first()) <= self.longest:
            yield 1 / first

    def has_extra(self, sampled: set[Fraction]) -> bool:
        first = self._first()
        if self.step is None:
            return first < self.longest
        # Count grid points analytically, even with a very small step.
        count = (self.longest - first) // self.step + 1
        return count > 1 and (count > len(sampled) or count > sum(self.contains(t) for t in sampled))


def valid_size(width: int, height: int) -> bool:
    return (
        type(width) is int
        and type(height) is int
        and 0 < min(width, height) <= 2160
        and max(width, height) <= 3840
    )


@dataclass(frozen=True, slots=True)
class Mode:
    width: int
    height: int
    fpsNumerator: int
    fpsDenominator: int
    pixelFormat: str
    mediaType: str
    nativeFormat: str

    def __post_init__(self) -> None:
        n, d = self.fpsNumerator, self.fpsDenominator
        if (
            not valid_size(self.width, self.height)
            or type(n) is not int
            or type(d) is not int
            or min(n, d) < 1
            or max(n, d) > 0x7FFFFFFF
            or n > 60 * d
            or gcd(n, d) != 1
            or self.mediaType not in (RAW, JPEG, H264)
            or not isinstance(self.pixelFormat, str)
            or not 0 < len(self.pixelFormat) <= 80
            or not isinstance(self.nativeFormat, str)
            or len(self.nativeFormat) > 4096
        ):
            raise ValueError("Invalid camera mode")

    @property
    def format_key(self) -> tuple:
        return self.width, self.height, self.pixelFormat, self.mediaType, self.nativeFormat

    @property
    def interval(self) -> Fraction:
        return Fraction(self.fpsDenominator, self.fpsNumerator)


def _read_fraction(pair: list) -> Fraction:
    if (
        not isinstance(pair, list)
        or len(pair) != 2
        or any(type(v) is not int or not 0 < v <= 0x7FFFFFFFFFFFFFFF for v in pair)
        or gcd(*pair) != 1
    ):
        raise ValueError("Invalid frame interval")
    return Fraction(*pair)


def _read_range(entry: dict) -> FrameIntervals:
    required = {*_FORMAT_FIELDS, "shortest", "longest"}
    if not isinstance(entry, dict) or not required <= entry.keys() <= required | {"step"}:
        raise ValueError("Invalid camera rate range")
    if not valid_size(entry["width"], entry["height"]):
        raise ValueError("Invalid rate range dimensions")
    return FrameIntervals(
        _read_fraction(entry["shortest"]),
        _read_fraction(entry["longest"]),
        _read_fraction(entry["step"]) if "step" in entry else None,
    )


def _sample_intervals(modes: Iterable[Mode]) -> dict[tuple, set[Fraction]]:
    samples: dict[tuple, set[Fraction]] = {}
    for mode in modes:
        samples.setdefault(mode.format_key, set()).add(mode.interval)
    return samples


def validate_ranges(entries: list, modes: Iterable[Mode]) -> None:
    if not isinstance(entries, list) or len(entries) > MAX_MODES:
        raise ValueError("Invalid camera rate ranges")
    if not entries:
        return
    samples = _sample_intervals(modes)
    for entry in entries:
        intervals = _read_range(entry)
        known = samples.get(_format_key(entry))
        if not known or not intervals.has_extra(known):
            raise ValueError("Unusable camera rate range")


def _matching_ranges(device: dict, mode: dict) -> Iterator[dict]:
    entries = device.get("rateRanges", [])
    if not device.get("modes") or not isinstance(entries, list) or len(entries) > MAX_MODES:
        return
    key = _format_key(mode)
    for entry in entries:
        if _format_key(entry) == key:
            yield entry


def allows_custom_rate(device: dict, mode: dict) -> bool:
    """Discovery only publishes ranges with choices beyond the exact samples."""
    try:
        return next(_matching_ranges(device, mode), None) is not None
    except (AttributeError, KeyError, TypeError):
        return False


def supports_mode(device: dict, mode: dict) -> bool:
    """Accept an exact sample or an alternate FPS on this format's native interval grid."""
    try:
        selected = Mode(**mode)
        return mode in device["modes"] or any(
            _read_range(entry).contains(selected.interval) for entry in _matching_ranges(device, mode)
        )
    except (AttributeError, KeyError, TypeError, ValueError):
        return False


class Capabilities:
    """Collect bounded samples and advertise only unsampled choices."""

    def __init__(self, modes: Iterable[Mode] = ()):
        self.custom_size = False
        self._modes: dict[Mode, None] = {}
        self._ranges: dict[tuple[tuple, FrameIntervals], None] = {}
        for mode in modes:
            self.add(mode)

    def add(self, mode: Mode) -> None:
        self._modes[mode] = None
        if len(self._modes) > MAX_MODES:
            raise RuntimeError("Camera mode limit exceeded")

    def add_range(
        self, width: int, height: int, pixel: str, media: str, native: str, intervals: FrameIntervals
    ) -> None:
        mode = None
        for fps in intervals.samples():
            mode = Mode(width, height, fps.numerator, fps.denominator, pixel, media, native)
            self.add(mode)
        if mode is not None and intervals.shortest != intervals.longest:
            self._ranges[mode.format_key, intervals] = None
            if len(self._ranges) > MAX_MODES:
                raise RuntimeError("Camera rate range limit exceeded")

    def _rate_ranges(self) -> Iterator[dict]:
        if not self._ranges:
            return
        samples = _sample_intervals(self._modes)
        for key, intervals in self._ranges:
            if not intervals.has_extra(samples[key]):
                continue
            entry: dict = dict(zip(_FORMAT_FIELDS, key, strict=True))
            for field in ("shortest", "longest", "step"):
                if value := getattr(intervals, field):
                    entry[field] = [value.numerator, value.denominator]
            yield entry

    def snapshot(self) -> dict:
        result: dict = {"modes": [asdict(mode) for mode in self._modes]}
        if self.custom_size:
            result["customSize"] = True
        if ranges := list(self._rate_ranges()):
            result["rateRanges"] = ranges
        return result


def device(identifier: str, name: str, query: Callable[[], Iterable[Mode] | Capabilities]) -> dict:
    """A broken capability query must not hide the device or truncate its modes."""
    try:
        result = query()
        capabilities = result if isinstance(result, Capabilities) else Capabilities(result)
        data = capabilities.snapshot()
    except Exception:  # noqa: BLE001 - isolate a failing native driver
        logging.warning("Camera capabilities unavailable", exc_info=True)
        data = {"modes": []}
    return {"id": identifier, "name": name or identifier, **data}


def automatic(modes: list[dict]) -> dict:
    """Prefer fluid video, detail and 16:9 in that order, preserving native ties."""

    def score(mode: dict):
        rate = Fraction(mode["fpsNumerator"], mode["fpsDenominator"])
        width, height = mode["width"], mode["height"]
        return (min(rate, Fraction(299, 10)), width * height, -abs(Fraction(width, height) - Fraction(16, 9)))

    eligible = (
        mode
        for mode in modes
        if mode["width"] <= 1920
        and mode["height"] <= 1080
        and mode["fpsNumerator"] * 1000 <= 30030 * mode["fpsDenominator"]
    )
    return dict(max(eligible, key=score, default={}))
