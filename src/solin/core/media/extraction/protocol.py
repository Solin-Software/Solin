"""Validate the helper's JSON line and optional packed BGRA image."""

import json
from dataclasses import dataclass
from enum import StrEnum

_MAX_HEADER = 64 * 1024
MAX_WIDTH, MAX_HEIGHT = 640, 360
MAX_RESPONSE = _MAX_HEADER + 1 + MAX_WIDTH * MAX_HEIGHT * 4


class ImagePolicy(StrEnum):
    NONE = "none"
    COVER = "cover"
    FRAME = "frame"  # The helper prefers an embedded cover when available.


@dataclass(frozen=True, slots=True)
class BgraImage:
    width: int
    height: int
    pixels: bytes


@dataclass(frozen=True, slots=True)
class SilenceWindow:
    start_ms: int
    end_ms: int
    to_eof: bool
    peak_dbfs: int

    def __post_init__(self) -> None:
        if (
            type(self.start_ms) is not int
            or type(self.end_ms) is not int
            or not 0 <= self.start_ms < self.end_ms < 2**53 // 1000
            or type(self.to_eof) is not bool
            or type(self.peak_dbfs) is not int
            or not -120 <= self.peak_dbfs < 0
        ):
            raise ValueError("Invalid terminal silence window")

    def argument(self) -> str:
        return f"{self.start_ms},{self.end_ms},{int(self.to_eof)},{self.peak_dbfs}"


@dataclass(frozen=True, slots=True)
class TerminalSilence:
    """Conclusive analysis. A null boundary means audio continues to the end."""

    start_us: int | None


@dataclass(frozen=True, slots=True)
class Metadata:
    title: str
    duration: int
    has_video: bool
    image: BgraImage | None
    terminal_silence: TerminalSilence | None = None


def _silence(data: dict, window: SilenceWindow) -> TerminalSilence | None:
    if "terminal_silence" not in data:
        raise ValueError("Missing terminal silence analysis")
    result = data["terminal_silence"]
    if result is None:
        return None
    if not isinstance(result, dict) or "start_us" not in result:
        raise ValueError("Invalid terminal silence analysis")
    start = result["start_us"]
    if start is not None and (
        type(start) is not int or not window.start_ms * 1000 <= start < window.end_ms * 1000
    ):
        raise ValueError("Invalid terminal silence boundary")
    return TerminalSilence(start)


def _image(image: object, pixels: bytes, policy: ImagePolicy) -> BgraImage | None:
    if image is None and not pixels:
        return None
    if policy is ImagePolicy.NONE or not isinstance(image, dict):
        raise ValueError("Unexpected media image")
    kind = image.get("kind")
    if kind != "cover" and not (policy is ImagePolicy.FRAME and kind == "frame"):
        raise ValueError("Unexpected media image")
    width, height = image.get("width"), image.get("height")
    stride, size = image.get("stride"), image.get("bytes")
    if (
        type(width) is not int
        or type(height) is not int
        or not 1 <= width <= MAX_WIDTH
        or not 1 <= height <= MAX_HEIGHT
        or type(stride) is not int
        or stride != width * 4
        or type(size) is not int
        or size != stride * height
        or size != len(pixels)
    ):
        raise ValueError("Invalid BGRA image layout")
    return BgraImage(width, height, pixels)


def decode(payload: bytes, *, policy: ImagePolicy, window: SilenceWindow | None = None) -> Metadata:
    if len(payload) > MAX_RESPONSE:
        raise ValueError("Oversized media response")
    header, newline, pixels = payload.partition(b"\n")
    if not newline or len(header) > _MAX_HEADER:
        raise ValueError("Invalid media response header")
    data = json.loads(header.decode("utf-8"))
    if (
        not isinstance(data, dict)
        or type(data.get("protocol")) is not int
        or data["protocol"] != 1
        or data.get("status") != "ok"
        or "image" not in data
    ):
        raise ValueError("Invalid media response")
    title, duration = data.get("title"), data.get("duration_ms")
    audio, video = data.get("has_audio"), data.get("has_video")
    if not isinstance(title, str) or type(duration) is not int or not 0 <= duration < 2**63:
        raise ValueError("Invalid media metadata")
    if type(audio) is not bool or type(video) is not bool or not (audio or video):
        raise ValueError("Expected an audio or video stream")
    silence = _silence(data, window) if window else None
    return Metadata(title, duration, video, _image(data["image"], pixels, policy), silence)
