"""Inventory contracts without opening a physical camera."""

import errno
import json
import sys
from concurrent.futures import CancelledError
from dataclasses import asdict, replace
from fractions import Fraction
from functools import partial
from threading import Event
from types import SimpleNamespace

import pytest

from solin.core.cameras import avfoundation, directshow, discovery, modes, settings, v4l2
from solin.core.cameras.identity import device_key
from solin.core.cameras.modes import RAW, Capabilities, FrameIntervals, Mode, automatic


def test_disposable_helper_is_reaped_after_timeout_and_a_later_scan_can_succeed(monkeypatch):
    monkeypatch.setattr(
        discovery,
        "_command",
        lambda: [
            sys.executable,
            "-c",
            "import sys;sys.stdin.read();import threading;threading.Event().wait(30)",
        ],
    )
    monkeypatch.setattr(discovery, "_TIMEOUT", 0.1)
    with pytest.raises(TimeoutError):
        discovery.discover()
    monkeypatch.setattr(discovery, "_command", lambda: [sys.executable, "-c", "print('[]')"])
    monkeypatch.setattr(discovery, "_TIMEOUT", 5)
    assert discovery.discover() == []


@pytest.mark.parametrize("size", [None, ("/dev/video1", 1280, 720)])
def test_cancellation_after_launch_kills_and_reaps_child(monkeypatch, size):
    stop = Event()
    children = []
    launch = discovery.subprocess.Popen

    def spawn(*args, **kwargs):
        children.append(launch(*args, **kwargs))
        stop.set()
        return children[-1]

    monkeypatch.setattr(
        discovery, "_command", lambda: [sys.executable, "-c", "import threading;threading.Event().wait(30)"]
    )
    monkeypatch.setattr(discovery.subprocess, "Popen", spawn)
    for _ in range(2):
        with pytest.raises(CancelledError):
            discovery.discover(cancel=stop, size=size)
    assert len(children) == 1 and children[0].returncode is not None


@pytest.mark.parametrize(
    "invalid", [{}, [{"id": "a", "name": "Camera", "modes": [{}]}], [{"id": "", "name": "x", "modes": []}]]
)
def test_malformed_reply_is_not_an_empty_inventory(invalid):
    with pytest.raises((ValueError, TypeError)):
        discovery._decode(json.dumps(invalid).encode())


def test_directshow_snapshots_inventory_and_preserves_exact_combinations(monkeypatch):
    monkeypatch.setattr(directshow, "device_key", partial(device_key, platform="win32"))
    # Software cameras register without a device path.
    virtual = [("OBS Virtual Camera", "OBS Virtual Camera:"), ("Other", "Other:")]

    class Properties:
        def reset(self):
            self.selected = {}

        def set(self, key, value):
            self.selected[key] = value

        def choices(self, key):
            if key == "video_device_id":
                return [
                    ("A", "A:path"),
                    ("Alias", "B:PATH"),
                    ("Unavailable", "C:bad"),
                    ("Unbound", ""),
                    *virtual,
                ]
            if self.selected["video_device_id"] == "C:bad":
                raise OSError
            if key == "resolution":
                return [("", "640x480"), ("", "1920x1080")]
            if key == "frame_interval":
                return [("", -1), ("", 333666), ("", 2000000)]
            assert key == "video_format"
            hd = self.selected["resolution"] == "1920x1080"
            fast = self.selected["frame_interval"] == 333666
            return [("", 0), ("", 400 if hd and fast else 301)]

    devices = directshow._devices(Properties())  # pyright: ignore[reportArgumentType] - dynamic native properties
    first, second, *software = discovery._decode(json.dumps(devices).encode())
    assert [(item["name"], item["id"]) for item in software] == virtual
    assert all(item["modes"] for item in software)
    assert second["modes"] == []
    assert "rateRanges" not in first and "customSize" not in first
    assert modes.supports_mode(first, first["modes"][0])
    assert not modes.allows_custom_rate(first, first["modes"][0])
    assert not modes.supports_mode(first, first["modes"][0] | dict(fpsNumerator=23, fpsDenominator=1))
    assert len(first["modes"]) == 4
    hd = [m for m in first["modes"] if m["width"] == 1920 and m["fpsNumerator"] == 30000]
    assert [m["pixelFormat"] for m in hd] == ["400"]
    assert hd[0]["fpsDenominator"] == 1001


def test_v4l2_retains_native_grid_and_exact_intervals():
    kernel = v4l2._build_v4l2()
    entry = kernel["frmsizeenum"]()
    entry.type = 3
    bounds = entry.u.stepwise
    bounds.min_width, bounds.max_width, bounds.step_width = 320, 1920, 320
    bounds.min_height, bounds.max_height, bounds.step_height = 240, 1080, 240
    grids = set()
    sizes = set(v4l2._sizes(entry, None, grids))
    assert v4l2._has_extra_size(grids, sizes)
    assert (1280, 720) in sizes and (1920, 1080) not in sizes
    choices = set(FrameIntervals(Fraction(1, 60), Fraction(1, 10), Fraction(1, 60)).samples())
    assert 30 in choices and 25 not in choices and 10 in choices


@pytest.fixture
def av_camera():
    core = SimpleNamespace(
        CMVideoFormatDescriptionGetDimensions=lambda _: SimpleNamespace(width=1280, height=720),
        CMFormatDescriptionGetMediaSubType=lambda _: int.from_bytes(b"420v", "big"),
        CMFormatDescriptionGetExtensions=lambda _: {"CVImageBufferYCbCrMatrix": "ITU_R_709_2"},
    )
    duration = SimpleNamespace(value=1001, timescale=30000, epoch=0, flags=1)
    bounds = SimpleNamespace(
        minFrameDuration=lambda: duration,
        maxFrameDuration=lambda: duration,
        minFrameRate=lambda: 29.97,
        maxFrameRate=lambda: 29.97,
    )
    native = SimpleNamespace(
        formatDescription=lambda: object(), videoSupportedFrameRateRanges=lambda: [bounds]
    )
    camera = SimpleNamespace(formats=lambda: [native])
    return camera, core, bounds


def test_avfoundation_metadata_round_trips_native_identity(av_camera):
    camera, core, _ = av_camera
    data = avfoundation._formats(camera, core).snapshot()
    (sample,) = data["modes"]
    assert not modes.allows_custom_rate(data, sample)
    mode = Mode(**sample)
    _, options = settings.local("camera", mode, platform="darwin")
    assert options["frame_rate"] == {"numerator": 30000, "denominator": 1001}
    assert options["supported_format"] and not options["use_preset"]
    with pytest.raises(ValueError):
        settings.local("camera", replace(mode, width=800), platform="darwin")


@pytest.mark.parametrize(
    "field,value",
    [("width", True), ("height", 4000), ("fpsNumerator", 61), ("fpsDenominator", 0), ("mediaType", "audio")],
)
def test_invalid_driver_modes_are_rejected(field, value):
    data = asdict(Mode(640, 480, 30, 1, "301", RAW, ""))
    with pytest.raises(ValueError):
        Mode(**(data | {field: value}))


def test_automatic_ranks_target_tier_then_area_then_aspect_with_native_ties():
    hd = asdict(Mode(1920, 1080, 30000, 1001, "301", RAW, ""))
    smaller = hd | dict(width=1280, height=720, fpsNumerator=30, fpsDenominator=1)
    slow = hd | dict(fpsNumerator=25, fpsDenominator=1)
    same_area = smaller | dict(width=1024, height=900)
    over = [hd | {"width": 1921}, hd | {"height": 1081}, hd | {"fpsNumerator": 31000}]
    assert automatic(over) == {}
    assert automatic([same_area, smaller, slow]) == smaller
    assert automatic([smaller, *over, hd, hd | {"pixelFormat": "400"}]) == hd
    quantized = hd | dict(fpsNumerator=10000000, fpsDenominator=333333)
    assert automatic([quantized]) == quantized


_FORMAT = dict(width=1280, height=720, pixelFormat="NV12", mediaType=RAW, nativeFormat="")
_MODE = _FORMAT | dict(fpsNumerator=30, fpsDenominator=1)
_RANGE = _FORMAT | dict(shortest=[1, 60], longest=[1, 10], step=[1, 60])
_DEVICE = dict(id="/dev/video1", name="USB", modes=[_MODE], rateRanges=[_RANGE])


def test_custom_rates_use_exact_intervals_and_the_entire_native_format():
    camera = discovery._decode(json.dumps([_DEVICE]).encode())[0]
    alternate = _MODE | {"fpsNumerator": 12}
    assert modes.allows_custom_rate(camera, alternate)
    assert modes.supports_mode(camera, alternate)
    for change in (
        dict(fpsNumerator=25),
        dict(fpsNumerator=5),
        dict(fpsNumerator=0),
        dict(fpsDenominator=True),
        dict(fpsNumerator=24, fpsDenominator=2),
        dict(width=640),
        dict(height=480),
        dict(mediaType="image/jpeg"),
        dict(nativeFormat="other"),
        dict(pixelFormat="YUYV"),
        dict(extra=True),
    ):
        assert not modes.supports_mode(camera, alternate | change)
    assert not modes.allows_custom_rate(camera, _MODE | {"nativeFormat": "other"})
    assert not modes.supports_mode(camera | {"modes": []}, alternate)


@pytest.mark.parametrize(
    "change",
    [
        {"customSize": 1},
        {"rateRanges": None},
        {"rateRanges": [_RANGE] * (modes.MAX_MODES + 1)},
        *(
            {"rateRanges": [_RANGE | invalid]}
            for invalid in (
                dict(shortest=[1, 0]),
                dict(step=[True, 60]),
                dict(step=[0, 1]),
                dict(step=None),
                dict(longest=[1, 120]),
                dict(step=[2, 120]),
                dict(shortest=[1, 2**64]),
                dict(width=640),
                dict(extra=True),
                dict(nativeFormat="other"),
            )
        ),
    ],
)
def test_invalid_capabilities_are_rejected(change):
    with pytest.raises(ValueError):
        discovery._decode(json.dumps([_DEVICE | change]).encode())


def test_avfoundation_keeps_exact_disjoint_durations_and_native_tokens(av_camera):
    camera, core, bounds = av_camera
    bounds.maxFrameDuration = lambda: SimpleNamespace(value=1, timescale=20, epoch=0, flags=1)
    bounds.minFrameRate = lambda: 20
    fast = SimpleNamespace(
        minFrameDuration=lambda: SimpleNamespace(value=1, timescale=120, epoch=0, flags=1),
        maxFrameDuration=lambda: SimpleNamespace(value=1, timescale=50, epoch=0, flags=1),
        minFrameRate=lambda: 50,
        maxFrameRate=lambda: 120,
    )
    camera.formats()[0].videoSupportedFrameRateRanges = lambda: [bounds, fast]
    data = modes.device("dev", "camera", lambda: avfoundation._formats(camera, core))
    (camera,) = discovery._decode(json.dumps([data]).encode())
    assert "customSize" not in camera
    sample = camera["modes"][0]
    assert modes.allows_custom_rate(camera, sample)
    for n, d in [(24001, 1001), (55, 1)]:
        selected = sample | dict(fpsNumerator=n, fpsDenominator=d)
        assert modes.supports_mode(camera, selected)
        _, options = settings.local("dev", Mode(**selected), platform="darwin")
        assert options["supported_format"] == sample["nativeFormat"]
    for fps in (19, 30, 45, 61):
        assert not modes.supports_mode(camera, sample | dict(fpsNumerator=fps, fpsDenominator=1))


@pytest.fixture
def video_nodes(monkeypatch):
    opened, closed, probes = [], [], []
    kernel = v4l2._build_v4l2()
    requests = kernel["requests"]

    def ioctl(fd, request, arg):
        if request == requests["QUERYCAP"]:
            arg.capabilities = 1
            arg.card = b"Test"
        elif request == requests["ENUM_FMT"] and arg.index < 2:
            arg.pixelformat = int.from_bytes((b"NV12", b"MJPG")[arg.index], "little")
        elif arg.index:
            raise OSError(errno.EINVAL, "end")
        elif request == requests["ENUM_FRAMESIZES"]:
            if arg.pixel_format == int.from_bytes(b"MJPG", "little"):
                arg.type = 1
                arg.u.discrete.width, arg.u.discrete.height = 640, 480
            else:
                arg.type = 3
                grid = arg.u.stepwise
                grid.min_width, grid.max_width, grid.step_width = 320, 1920, 16
                grid.min_height, grid.max_height, grid.step_height = 240, 1080, 8
        else:
            probes.append((arg.pixel_format, arg.width, arg.height))
            if arg.pixel_format == int.from_bytes(b"MJPG", "little"):
                arg.type = 1
                arg.u.discrete.numerator, arg.u.discrete.denominator = 1, 30
            else:
                arg.type = 3 if arg.width == 1296 else 2
                bounds = arg.u.stepwise
                bounds.min.numerator, bounds.min.denominator = 1, 60
                bounds.max.numerator, bounds.max.denominator = 1, 10
                if arg.type == 3:
                    bounds.step.numerator, bounds.step.denominator = 1, 60

    monkeypatch.setattr(v4l2, "import_module", lambda _: SimpleNamespace(ioctl=ioctl))
    monkeypatch.setattr(
        v4l2, "glob", SimpleNamespace(glob=lambda _: ["/dev/video0", "/dev/video1", "/dev/video-link"])
    )
    monkeypatch.setattr(
        v4l2,
        "os",
        SimpleNamespace(
            O_RDONLY=0,
            O_NONBLOCK=1,
            open=lambda path, flags: opened.append(path) or 42,
            close=closed.append,
        ),
    )
    return opened, closed, probes


def test_v4l2_custom_size_probes_only_the_requested_node_and_matching_formats(video_nodes):
    opened, closed, probes = video_nodes
    (camera,) = v4l2.inventory(("/dev/video1", 1296, 728))
    assert opened == ["/dev/video1"] and closed == [42]
    assert probes == [(int.from_bytes(b"NV12", "little"), 1296, 728)]
    assert {(m["width"], m["height"]) for m in camera["modes"]} == {(1296, 728)}
    assert camera["rateRanges"] == [_RANGE | dict(width=1296, height=728)]
    sample = camera["modes"][0]
    assert modes.supports_mode(camera, sample | {"fpsNumerator": 12})
    assert not modes.supports_mode(camera, sample | {"fpsNumerator": 25})
    assert v4l2.inventory(("/dev/video1", 1297, 728)) == []
    assert v4l2.inventory(("/dev/video1", 1296, 729)) == []
    assert v4l2.inventory(("/dev/video1", 1920, 1088)) == []
    assert len(probes) == 1
    assert len(opened) == len(closed)


def test_v4l2_rejects_unknown_paths_before_open(video_nodes):
    opened, _, _ = video_nodes
    for path in ("/dev/video2", "/dev/video1/../video1", "/dev/video-link", "/etc/passwd"):
        assert v4l2.inventory((path, 1280, 720)) == []
    assert not opened


def test_v4l2_regular_inventory_keeps_discrete_choices_separate(video_nodes):
    camera, other = discovery._decode(json.dumps(v4l2.inventory()).encode())
    assert other["customSize"] and camera["customSize"]
    assert all(mode["width"] != 1296 for mode in camera["modes"])
    for mode in camera["modes"]:
        continuous = mode["pixelFormat"] == "NV12"
        assert modes.allows_custom_rate(camera, mode) == continuous
        assert modes.supports_mode(camera, mode | dict(fpsNumerator=23, fpsDenominator=1)) == continuous


def test_size_request_crosses_the_disposable_worker_and_checks_its_reply(monkeypatch):
    # Run the real protocol and lifecycle with only the OS adapter substituted.
    script = f"""
from types import SimpleNamespace
from solin.core.cameras import discovery, v4l2
discovery.sys = SimpleNamespace(platform='linux')
v4l2.inventory = lambda size: [{_DEVICE!r}] if size == ('/dev/video1',1280,720) else []
raise SystemExit(discovery.main())
"""
    monkeypatch.setattr(discovery, "_command", lambda: [sys.executable, "-c", script])
    assert discovery.discover(size=("/dev/video1", 1280, 720)) == [_DEVICE]
    assert discovery.discover(size=("/dev/video1", 640, 480)) == []
    for request in (("/dev/video2", 1280, 720), ("/dev/video1", 640, 480)):
        with pytest.raises(ValueError):
            discovery._decode(json.dumps([_DEVICE]).encode(), request)


def test_invalid_size_or_expired_deadline_never_launches(monkeypatch):
    monkeypatch.setattr(discovery, "_command", lambda: pytest.fail("Unexpected launch"))
    for size in (("", 640, 480), ("a", 0, 480), ("a", True, 480), ("a", 3840, 2161)):
        assert discovery.discover(size=size) == []
    with pytest.raises(TimeoutError):
        discovery.discover(size=("id", 640, 480), deadline=0)


def test_no_custom_size_when_grid_is_covered_or_outside_capture_budget():
    size = v4l2._build_v4l2()["frmsizeenum"]()
    size.type = 2
    grid = size.u.stepwise
    grid.min_width, grid.max_width = 3839, 3840
    grid.min_height, grid.max_height = 2160, 0xFFFFFFFF
    grids = set()
    samples = set(v4l2._sizes(size, None, grids))
    assert not v4l2._has_extra_size(grids, samples)
    grid.min_width = 3838
    samples = set(v4l2._sizes(size, None, grids))
    assert v4l2._has_extra_size(grids, samples)
    size.type = 3
    with pytest.raises(ValueError):
        list(v4l2._sizes(size, (3839, 2160), grids))


def test_no_extra_rates_when_all_usable_grid_points_are_sampled():
    caps = Capabilities()
    caps.add_range(
        1280, 720, "NV12", RAW, "", FrameIntervals(Fraction(1, 120), Fraction(1, 30), Fraction(1, 120))
    )
    data = caps.snapshot()
    assert modes.allows_custom_rate(data, _MODE)
    caps = Capabilities()
    caps.add_range(
        1280, 720, "NV12", RAW, "", FrameIntervals(Fraction(1, 60), Fraction(1, 30), Fraction(1, 60))
    )
    data = caps.snapshot()
    assert "rateRanges" not in data
    redundant = _RANGE | dict(longest=[1, 30])
    with pytest.raises(ValueError):
        discovery._decode(json.dumps([_DEVICE | data | dict(rateRanges=[redundant])]).encode())


def test_stepwise_grid_with_no_standard_rate_still_has_a_selectable_mode():
    caps = Capabilities()
    intervals = FrameIntervals(Fraction(1, 120), Fraction(1, 14), Fraction(1, 64))
    caps.add_range(1280, 720, "NV12", RAW, "", intervals)
    data = caps.snapshot()
    assert data["modes"] and modes.allows_custom_rate(data, data["modes"][0])
    for mode in data["modes"]:
        assert intervals.contains(Mode(**mode).interval)
    assert modes.supports_mode(data, _MODE | dict(fpsNumerator=480, fpsDenominator=19))
    assert not modes.supports_mode(data, _MODE | dict(fpsNumerator=14))


def test_response_byte_limit_includes_capability_data(monkeypatch):
    monkeypatch.setattr(discovery, "_MAX_RESPONSE", len(json.dumps([_MODE])))
    with pytest.raises(ValueError):
        discovery._decode(json.dumps([_DEVICE]).encode())


def test_custom_size_requires_a_resolution_missing_across_all_formats(monkeypatch):
    grid = SimpleNamespace(min_width=959, max_width=961, min_height=640, max_height=640)

    def entries(fd, kernel, kind, request, **fields):
        if kind == "fmtdesc":
            for pixel in (b"NV12", b"MJPG"):
                yield SimpleNamespace(pixelformat=int.from_bytes(pixel, "little"))
        elif kind == "frmsizeenum":
            if fields["pixel_format"] == int.from_bytes(b"NV12", "little"):
                yield SimpleNamespace(type=2, u=SimpleNamespace(stepwise=grid))
            else:
                size = SimpleNamespace(width=960, height=640)
                yield SimpleNamespace(type=1, u=SimpleNamespace(discrete=size))
        else:
            rate = SimpleNamespace(numerator=1, denominator=30)
            yield SimpleNamespace(type=1, u=SimpleNamespace(discrete=rate))

    monkeypatch.setattr(v4l2, "_entries", entries)
    camera = v4l2._formats(0, {}).snapshot()
    assert {m["width"] for m in camera["modes"]} == {959, 960, 961}
    assert "customSize" not in camera
