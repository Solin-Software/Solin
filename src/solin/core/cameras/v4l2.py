"""Nonblocking V4L2 metadata. Probe intervals for each size separately."""

import errno
import glob
import os
import re
from ctypes import Structure
from fractions import Fraction
from functools import partial
from importlib import import_module
from typing import Protocol, cast

from .modes import (
    H264,
    JPEG,
    MAX_DEVICES,
    MAX_MODES,
    RAW,
    Capabilities,
    FrameIntervals,
    Mode,
    device,
    valid_size,
)

_V4L2_CAP_VIDEO_CAPTURE = 0x00000001
_V4L2_CAP_DEVICE_CAPS = 0x80000000
_V4L2_BUF_TYPE_VIDEO_CAPTURE = 1
_DISCRETE, _CONTINUOUS, _STEPWISE = 1, 2, 3
# OBS v4l2-helpers.h conversion table and two encoded inputs.
_SUPPORTED_FOURCC = frozenset(
    {
        "YVYU",
        "YUYV",
        "UYVY",
        "NV12",
        "YU12",
        "YV12",
        "XR24",
        "AR24",
        "BGR3",
        "MJPG",
        "H264",
    }
)
_USUAL_SIZES = (
    (320, 240),
    (640, 480),
    (800, 600),
    (1024, 768),
    (1280, 720),
    (1280, 960),
    (1920, 1080),
    (1920, 1200),
    (2560, 1440),
    (3840, 2160),
)


class _V4l2Ioctl(Protocol):
    def ioctl(self, fd: int, request: int, arg: Structure, /) -> int: ...


def _build_v4l2():
    """Build the kernel ABI's structures, including the interval union."""
    import ctypes

    u32 = ctypes.c_uint32

    class Capability(ctypes.Structure):
        _fields_ = [
            ("driver", ctypes.c_char * 16),
            ("card", ctypes.c_char * 32),
            ("bus_info", ctypes.c_char * 32),
            ("version", u32),
            ("capabilities", u32),
            ("device_caps", u32),
            ("reserved", u32 * 3),
        ]

    class Format(ctypes.Structure):
        _fields_ = [
            ("index", u32),
            ("type", u32),
            ("flags", u32),
            ("description", ctypes.c_char * 32),
            ("pixelformat", u32),
            ("reserved", u32 * 4),
        ]

    class Size(ctypes.Structure):
        _fields_ = [("width", u32), ("height", u32)]

    class SizeRange(ctypes.Structure):
        _fields_ = [
            ("min_width", u32),
            ("max_width", u32),
            ("step_width", u32),
            ("min_height", u32),
            ("max_height", u32),
            ("step_height", u32),
        ]

    class SizeUnion(ctypes.Union):
        _fields_ = [("discrete", Size), ("stepwise", SizeRange)]

    class SizeEnum(ctypes.Structure):
        _fields_ = [
            ("index", u32),
            ("pixel_format", u32),
            ("type", u32),
            ("u", SizeUnion),
            ("reserved", u32 * 2),
        ]

    class Rational(ctypes.Structure):
        _fields_ = [("numerator", u32), ("denominator", u32)]

    class IntervalRange(ctypes.Structure):
        _fields_ = [("min", Rational), ("max", Rational), ("step", Rational)]

    class IntervalUnion(ctypes.Union):
        _fields_ = [("discrete", Rational), ("stepwise", IntervalRange)]

    class IntervalEnum(ctypes.Structure):
        _fields_ = [
            ("index", u32),
            ("pixel_format", u32),
            ("width", u32),
            ("height", u32),
            ("type", u32),
            ("u", IntervalUnion),
            ("reserved", u32 * 2),
        ]

    def request(direction, number, kind):
        value = (direction << 30) | (ctypes.sizeof(kind) << 16) | (ord("V") << 8) | number
        return value - 0x100000000 if value >= 0x80000000 else value

    return {
        "capability": Capability,
        "fmtdesc": Format,
        "frmsizeenum": SizeEnum,
        "frmivalenum": IntervalEnum,
        "requests": {
            "QUERYCAP": request(2, 0, Capability),
            "ENUM_FMT": request(3, 2, Format),
            "ENUM_FRAMESIZES": request(3, 74, SizeEnum),
            "ENUM_FRAMEINTERVALS": request(3, 75, IntervalEnum),
        },
    }


def _fourcc_to_str(value: int) -> str:
    return "".join(chr((value >> (8 * i)) & 0xFF) for i in range(4))


def _entries(fd, v4l2, kind, request_name, **fields):
    fcntl = import_module("fcntl")

    ioctl = cast(_V4l2Ioctl, fcntl).ioctl
    for index in range(MAX_MODES + 1):
        entry = v4l2[kind]()
        entry.index = index
        for name, value in fields.items():
            setattr(entry, name, value)
        try:
            ioctl(fd, v4l2["requests"][request_name], entry)
        except OSError as error:
            if error.errno == errno.EINVAL:
                return
            raise
        if index == MAX_MODES:
            raise RuntimeError("Camera capability enumeration exceeded its limit")
        yield entry


def _interval(value) -> Fraction:
    return Fraction(int(value.numerator), int(value.denominator))


def _probe_rates(fd, v4l2, pixel_format, width, height, fourcc, media, capabilities: Capabilities):
    for entry in _entries(
        fd, v4l2, "frmivalenum", "ENUM_FRAMEINTERVALS", pixel_format=pixel_format, width=width, height=height
    ):
        if entry.type == _DISCRETE:
            fps = 1 / _interval(entry.u.discrete)
            if 0 < fps <= 60:
                capabilities.add(Mode(width, height, fps.numerator, fps.denominator, fourcc, media, ""))
        elif entry.type in (_STEPWISE, _CONTINUOUS):
            native = entry.u.stepwise
            intervals = FrameIntervals(
                _interval(native.min),
                _interval(native.max),
                _interval(native.step) if entry.type == _STEPWISE else None,
            )
            capabilities.add_range(width, height, fourcc, media, "", intervals)
            return
        else:
            raise ValueError("Invalid V4L2 frame interval type")


type _Grid = tuple[range, range]


def _sizes(entry, requested: tuple[int, int] | None, grids: set[_Grid]):
    if entry.type == _DISCRETE:
        size = int(entry.u.discrete.width), int(entry.u.discrete.height)
        if requested is None or requested == size:
            yield size
        return
    if entry.type not in (_STEPWISE, _CONTINUOUS):
        raise ValueError("Invalid V4L2 frame size type")
    bounds = entry.u.stepwise
    low = (bounds.min_width, bounds.min_height)
    high = (bounds.max_width, bounds.max_height)
    step = (bounds.step_width, bounds.step_height) if entry.type == _STEPWISE else (1, 1)
    if min(*low, *step) < 1 or low[0] > high[0] or low[1] > high[1]:
        raise ValueError("Invalid V4L2 size grid")
    widths = range(low[0], high[0] + 1, step[0])
    heights = range(low[1], high[1] + 1, step[1])
    if requested is not None:
        if requested[0] in widths and requested[1] in heights:
            yield requested
        return
    grids.add((widths, heights))
    for width, height in dict.fromkeys((*_USUAL_SIZES, low, high)):
        if width in widths and height in heights:
            yield width, height


def _has_extra_size(grids: set[_Grid], samples: set[tuple[int, int]]) -> bool:
    # Check against every format. Stop at the first new size or the capture budget.
    for widths, heights in grids:
        for width in widths:
            if not valid_size(width, heights.start):
                break
            for height in heights:
                if not valid_size(width, height):
                    break
                if (width, height) not in samples:
                    return True
    return False


def _formats(fd, v4l2, requested: tuple[int, int] | None = None) -> Capabilities:
    capabilities = Capabilities()
    grids: set[_Grid] = set()
    probed = set()
    for desc in _entries(fd, v4l2, "fmtdesc", "ENUM_FMT", type=_V4L2_BUF_TYPE_VIDEO_CAPTURE):
        pixel = desc.pixelformat
        fourcc = _fourcc_to_str(pixel)
        if fourcc not in _SUPPORTED_FOURCC:
            continue
        media = {"MJPG": JPEG, "H264": H264}.get(fourcc, RAW)
        for entry in _entries(fd, v4l2, "frmsizeenum", "ENUM_FRAMESIZES", pixel_format=pixel):
            for width, height in _sizes(entry, requested, grids):
                if not valid_size(width, height) or (pixel, width, height) in probed:
                    continue
                probed.add((pixel, width, height))
                if len(probed) > MAX_MODES:
                    raise RuntimeError("Camera size limit exceeded")
                _probe_rates(fd, v4l2, pixel, width, height, fourcc, media, capabilities)
            if entry.type != _DISCRETE:
                break
    if grids:
        capabilities.custom_size = _has_extra_size(grids, {(w, h) for _, w, h in probed})
    return capabilities


def inventory(size: tuple[str, int, int] | None = None) -> list[dict]:
    """Retain discovered devices when only their capability query fails."""
    fcntl = import_module("fcntl")

    ioctl = cast(_V4l2Ioctl, fcntl).ioctl
    nonblocking = getattr(os, "O_NONBLOCK", None)
    if not isinstance(nonblocking, int):
        raise OSError("V4L2 discovery requires nonblocking POSIX device access")
    v4l2 = _build_v4l2()
    devices: list[dict] = []
    failures: list[OSError] = []
    requested = size[1:] if size else None
    for path in sorted(glob.glob("/dev/video*")):
        if not re.fullmatch(r"/dev/video[0-9]+", path) or (size is not None and path != size[0]):
            continue
        try:
            fd = os.open(path, os.O_RDONLY | nonblocking | getattr(os, "O_NOFOLLOW", 0))
        except OSError as error:
            failures.append(error)
            continue
        try:
            cap = v4l2["capability"]()
            ioctl(fd, v4l2["requests"]["QUERYCAP"], cap)
            caps = cap.device_caps if cap.capabilities & _V4L2_CAP_DEVICE_CAPS else cap.capabilities
            if not caps & _V4L2_CAP_VIDEO_CAPTURE:
                continue
            card = cap.card.decode("utf-8", "replace").strip() or path
            camera = device(path, card, partial(_formats, fd, v4l2, requested))
            if size is not None:
                return [camera] if camera["modes"] else []
            devices.append(camera)
            if len(devices) > MAX_DEVICES:
                raise RuntimeError("Camera inventory limit exceeded")
        except OSError as error:
            failures.append(error)
        finally:
            os.close(fd)
    if not devices and failures:
        raise OSError("Unable to enumerate V4L2 capture devices") from failures[0]
    return devices
