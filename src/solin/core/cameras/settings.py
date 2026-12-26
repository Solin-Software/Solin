"""Translate explicit document modes into native libobs plugin settings."""

import base64
import sys
from urllib.parse import quote, urlsplit

from .diagnostics import CaptureError, CaptureIssue
from .modes import Mode
from .vault import resolve


def local(identifier: str, mode: Mode | None, *, platform: str = sys.platform) -> tuple[str, dict]:
    """Send all controlled keys on each update, including a reset to Automatic."""
    if not identifier or "\0" in identifier:
        raise ValueError("Missing camera identifier")
    settings: dict
    if platform == "win32":
        settings = dict(
            video_device_id=identifier,
            last_video_device_id=identifier,
            res_type=0,
            resolution="",
            frame_interval=-1,
            video_format=0,
        )
        if mode:
            pixel = mode.pixelFormat
            if not pixel.isascii() or not pixel.isdecimal() or not 1 < int(pixel) <= 0x7FFFFFFF:
                raise ValueError("Invalid DirectShow video format")
            n, d = mode.fpsNumerator, mode.fpsDenominator
            settings.update(
                res_type=1,
                resolution=f"{mode.width}x{mode.height}",
                frame_interval=(10_000_000 * d + n // 2) // n,
                video_format=int(pixel),
            )
        return "dshow_input", settings
    if platform == "darwin":
        settings = dict(
            device=identifier,
            use_preset=True,
            preset="AVCaptureSessionPresetHigh",
            supported_format="",
            frame_rate=dict(numerator=0, denominator=1),
        )
        if mode:
            decoded = base64.b64decode(mode.nativeFormat, validate=True).decode("ascii")
            size, ranges, colorspace, subtype = decoded.split(" ")
            code = int(subtype) & 0xFFFFFFFF
            raw = code.to_bytes(4, "big")
            pixel = raw.decode("ascii") if all(32 <= byte < 127 for byte in raw) else f"0x{code:08x}"
            if (
                size != f"{mode.width}x{mode.height}"
                or not ranges
                or int(colorspace) not in range(6)
                or pixel != mode.pixelFormat
            ):
                raise ValueError("Mismatched AVFoundation format")
            settings.update(
                use_preset=False,
                supported_format=mode.nativeFormat,
                frame_rate=dict(numerator=mode.fpsNumerator, denominator=mode.fpsDenominator),
            )
        return "macos-avcapture", settings
    if platform.startswith("linux"):
        settings = dict(device_id=identifier, pixelformat=-1, resolution=-1, framerate=-1)
        if mode:
            if len(mode.pixelFormat) != 4 or not mode.pixelFormat.isascii():
                raise ValueError("Invalid V4L2 FourCC")
            settings.update(
                pixelformat=int.from_bytes(mode.pixelFormat.encode(), "little"),
                resolution=(mode.width << 32) | mode.height,
                framerate=(mode.fpsDenominator << 32) | mode.fpsNumerator,
            )
        return "v4l2_input", settings
    raise RuntimeError("Unsupported camera backend")


def network(camera: dict) -> dict:
    """Only the private decoder receives the transient authenticated address."""
    uri = camera["uri"]
    parsed = urlsplit(uri)
    latency = camera["latency"]
    transport = camera["transport"]
    if (
        parsed.scheme not in ("rtsp", "rtsps")
        or not parsed.hostname
        or parsed.port == 0
        or parsed.username is not None
        or "\0" in uri
        or any(c.isspace() for c in uri)
        or transport not in ("tcp", "udp")
        or type(latency) is not int
        or not 0 <= latency <= 10_000
    ):
        raise ValueError("Invalid RTSP connection")
    if reference := camera["credentialRef"]:
        pair = resolve(camera["profileId"], reference)
        if pair is None:
            raise CaptureError(CaptureIssue.CREDENTIALS)
        username, password = pair
        login = quote(username, safe="")
        if password:
            login += ":" + quote(password, safe="")
        uri = parsed._replace(netloc=f"{login}@{parsed.netloc}").geturl()
    return dict(
        is_local_file=False,
        input=uri,
        ffmpeg_options=f"rtsp_transport={transport} max_delay={latency * 1000} allowed_media_types=video",
        reconnect_delay_sec=2,
        buffering_mb=0,
        live_video_only=True,
        restart_on_activate=False,
        log_changes=False,
    )
