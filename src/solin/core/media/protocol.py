"""Length-prefixed control messages. No audio, images or graphics handles on stdout."""

import json
import os
import struct
import sys
from dataclasses import dataclass, field
from typing import BinaryIO

from .framing import ImageTransform
from .recording import explicit_device

VERSION = 20
_TICKS_PER_MS = 10_000
TRIM_CONTROLS = ("preview", "pause", "play", "seek", "stop", "volume")
BACKGROUND_COMMANDS = ("background_open", "background_update")
SCENE_COMMANDS = ("scenes", "scene_draft", "cameras_changed")
EDITOR = "@scenes"
FEED_PREFIX = "@feed:"
THUMBNAIL_PREFIX = FEED_PREFIX + "thumbnail:"
MAX_FEEDS = 12
PERSISTENT_SURFACES = ("output", "editor", "feed")
PROGRAM_COMMANDS = (
    "trim",
    *PERSISTENT_SURFACES,
    "idle",
    "recording",
    "meeting",
    *SCENE_COMMANDS,
    *BACKGROUND_COMMANDS,
)
# Reserve the operator surface independently of the audience window budget.
MAX_OUTPUTS = 31
MAX_TARGET_LENGTH = 128
SURFACE_COMMANDS = ("preview", *PERSISTENT_SURFACES)
SIDECAR_ARGUMENT = "--media-sidecar"
OPEN_COMMANDS = ("open", "open_content")
_HEADER = struct.Struct(">I")
# Two 3 MiB scene collections, one shared 1 MiB catalog and the routing envelope.
MAX_FRAME_BYTES = 8 * 1024 * 1024


HALL_LEVELS = ("auto", "off", "6", "12", "18", "24")


@dataclass(frozen=True, slots=True)
class HallAudio:
    """Only controls safe to update on an already authorized capture."""

    device: str
    delay_ms: int
    level: str

    def __post_init__(self) -> None:
        if (
            (self.device != "" and not explicit_device(self.device))
            or type(self.delay_ms) is not int
            or not 0 <= self.delay_ms <= 5000
            or self.level not in HALL_LEVELS
        ):
            raise ValueError("Invalid hall audio controls")


@dataclass(frozen=True, slots=True)
class MeetingOutputSettings:
    """Local Program publisher. Only the bridge receives the WHIP credential."""

    bridge: str
    whip_url: str
    token: str = field(repr=False)
    width: int = 640
    height: int = 360
    video_kbps: int = 450
    audio_only: bool = False
    fec: bool = True
    hall_feed_mode: str = "system_default"
    hall_feed_device: str = ""
    hall_feed_delay_ms: int = 0
    hall_level: str = "auto"
    echo_ref_port: int = 0

    def audio(self) -> HallAudio:
        return HallAudio(
            self.hall_feed_device if self.hall_feed_mode == "device" else "",
            self.hall_feed_delay_ms,
            self.hall_level,
        )


def queue_trim(pending: list[dict], command: dict) -> list[dict]:
    """Bound a private decoder backlog. Return superseded opens for lease retirement."""
    action = command["operation"]
    removed = []
    for item in pending.copy():
        if item["type"] != "trim":
            continue
        previous = item["operation"]
        if action in ("open", "stop") or action == previous or {action, previous} == {"pause", "play"}:
            pending.remove(item)
            if previous == "open":
                removed.append(item)
    pending.append(command)
    return removed


def surface_target(message: dict) -> str:
    if message["type"] == "preview":
        return ""
    if message["type"] == "editor":
        return EDITOR
    target = message.get("target")
    if not isinstance(target, str) or not target or target == EDITOR or len(target) > MAX_TARGET_LENGTH:
        raise ValueError("Invalid output identifier")
    if target.startswith(FEED_PREFIX) != (message["type"] == "feed") or target == FEED_PREFIX:
        raise ValueError("Reserved surface identifier")
    return target


def has_composition(command: dict) -> bool:
    return any(command.get(key) for key in ("liveId", "sceneId", "programId", "prepareId", "feeds", "roomId"))


def _trim_ticks(ticks: object) -> int:
    if type(ticks) is not int or not 0 <= ticks < 2**63:
        raise ValueError("Invalid media trim offset")
    return ticks


def decode_trim_ms(ticks: object) -> int:
    """Round a removed edge up to keep the millisecond window inside the selection."""
    ticks = _trim_ticks(ticks)
    return (ticks + _TICKS_PER_MS - 1) // _TICKS_PER_MS


def fixed_end_ms(base_duration_ticks: object, end_trim_ticks: object) -> int | None:
    """Subtract before rounding. A free end or a missing base depends on decoded duration."""
    base = _trim_ticks(base_duration_ticks)
    tail = _trim_ticks(end_trim_ticks)
    return (base - tail) // _TICKS_PER_MS if base and tail else None


def encode_framing(transform: ImageTransform | None) -> dict[str, float] | None:
    if transform is None:
        return None
    return dict(zoom=transform.zoom, x=transform.norm_x, y=transform.norm_y)


def decode_framing(fields: dict) -> ImageTransform:
    return ImageTransform(fields["zoom"], fields["x"], fields["y"])


def reserve_protocol_stream() -> BinaryIO:
    """Isolate the control pipe from native plugin diagnostics before loading OBS."""
    stdout = sys.stdout.fileno()
    descriptor = os.dup(stdout)
    try:
        if sys.stderr is not None:
            os.dup2(sys.stderr.fileno(), stdout)
        else:
            with open(os.devnull, "wb") as sink:
                os.dup2(sink.fileno(), stdout)
        return os.fdopen(descriptor, "wb")
    except BaseException:
        os.close(descriptor)
        raise


def encode(message: dict) -> bytes:
    body = json.dumps(message, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if len(body) > MAX_FRAME_BYTES:
        raise ValueError("Oversized media command")
    return _HEADER.pack(len(body)) + body


def write_message(stream: BinaryIO, message: dict) -> None:
    stream.write(encode(message))
    stream.flush()


def frame_size(header: bytes | bytearray) -> int:
    (length,) = _HEADER.unpack_from(header)
    if not 0 < length <= MAX_FRAME_BYTES:
        raise ValueError("Invalid media frame length")
    return length


def decode(body: bytes | bytearray) -> dict:
    data = json.loads(body.decode("utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("type"), str):
        raise ValueError("Malformed media message")
    return data


def read_message(stream: BinaryIO) -> dict | None:
    """Read one buffered stdin message, distinguishing clean EOF from truncation."""
    header = stream.read(_HEADER.size)
    if not header:
        return None
    if len(header) != _HEADER.size:
        raise EOFError("Truncated message header")
    length = frame_size(header)
    body = stream.read(length)
    if len(body) != length:
        raise EOFError("Truncated media message")
    return decode(body)
