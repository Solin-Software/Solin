"""Byte contracts shared with the DirectShow reader, independent of Windows."""

from hashlib import sha256
from struct import pack, unpack_from
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from solin.core.media.sidecar.virtual_camera import health, windows
from solin.core.media.sidecar.virtual_camera.windows.transport import Endpoint, Layout, Ring, pipe_name

_NONCE = bytes(range(16))
_REQUEST = pack("<8sHHI16s", b"SLNBRK03", 3, 32, 0, _NONCE)


def test_pipe_is_scoped_to_the_user_and_terminal_session():
    sid = "S-1-5-21-123"
    digest = sha256(b"S\x00-\x001\x00-\x005\x00-\x002\x001\x00-\x001\x002\x003\x00:\x007\x00").hexdigest()
    assert pipe_name(sid, 7) == rf"\\.\pipe\Solin.VirtualCamera.FrameBroker.v3.{digest}"


def test_endpoint_matches_native_v3_offsets_and_padding():
    name = "C:/Temp/á.frames"
    endpoint = Endpoint(name, Layout(1920, 1080), 77, 30)
    data, ok = endpoint.reply(_REQUEST, True)
    assert ok and len(data) == 640
    assert unpack_from("<8sHHI16s", data) == (b"SLNBRP03", 3, 640, 0, _NONCE)
    assert unpack_from("<3Q", data, 32) == (9331520, 77, 3110400)
    assert unpack_from("<6IQ", data, 56) == (1920, 1080, 2, 2, 1920, 1920, 2073600)
    path = name.encode()
    assert unpack_from("<IIH", data, 88) == (30, 1, len(path))
    assert data[98:128] == bytes(30)
    assert data[128:] == path.ljust(512, b"\0")


@pytest.mark.parametrize(
    "request_data, authorized, status",
    [(_REQUEST, False, 3), (_REQUEST[:-1], True, 1), (_REQUEST[:12] + b"\x01" + _REQUEST[13:], True, 1)],
)
def test_denied_or_malformed_request_cannot_disclose_ring(request_data, authorized, status):
    data, ok = Endpoint("test.frames", Layout(4, 2), 1, 30).reply(request_data, authorized)
    assert not ok
    assert unpack_from("<I", data, 12) == (status,)
    assert data[16:32] == (_NONCE if status == 3 else bytes(16))
    assert data[32:] == bytes(608)


def test_ring_publishes_padded_static_frames_and_reuses_slots():
    layout = Layout(4, 2)
    buf = bytearray(layout.size)
    ring = Ring(buf, layout, 77)
    assert unpack_from("<8sHHI", buf) == (b"SLNVDO01", 2, 128, 3)
    assert unpack_from("<6IQ", buf, 16) == (4, 2, 2, 2, 4, 4, 8)
    assert unpack_from("<6Q", buf, 48) == (77, 12, 128, 512, 0, 1)
    for seq in range(1, 5):
        ring.write(memoryview(b"1234__5678"), 6, memoryview(b"abcd"), 4, seq * 100)
        offset = 128 + (seq - 1) % 3 * 128
        assert unpack_from("<2Q", buf, 80) == (seq, seq + 1)
        assert unpack_from("<4Q", buf, offset) == (2 * seq, seq, seq * 100, 0)
        assert unpack_from("<QI", buf, offset + 40) == (12, 0)
        assert buf[offset + 64 : offset + 76] == b"12345678abcd"


@pytest.mark.parametrize("stride, length, timestamp", [(3, 8, 1), (4, 7, 1), (4, 8, -1)])
def test_malformed_frame_does_not_advertise_progress(stride, length, timestamp):
    layout = Layout(4, 2)
    buf = bytearray(layout.size)
    ring = Ring(buf, layout, 1)
    with pytest.raises(ValueError):
        ring.write(memoryview(bytes(length)), stride, memoryview(bytes(4)), 4, timestamp)
    assert unpack_from("<2Q", buf, 80) == (0, 1)


def test_publisher_recovers_after_rejection_and_ignores_callbacks_after_retirement(monkeypatch):
    monkeypatch.setattr(windows, "CANVAS", (4, 2))
    monkeypatch.setattr(health, "monotonic", lambda: 0.0)
    monkeypatch.setattr(windows, "monotonic", lambda: 3.0)
    runtime = Mock()
    runtime.ffi.buffer.side_effect = lambda data, size: data[:size]
    buf = bytearray(512)
    publisher = windows.Publisher(runtime, Ring(buf, Layout(4, 2), 1))
    assert not publisher.ready(1)
    frame = SimpleNamespace(data=[bytes(7), bytes(4)], linesize=[4, 4], timestamp=4)
    publisher.publish(None, frame)
    with pytest.raises(health.OutputFailure, match="output_frame_write_failed"):
        publisher.ready(2)
    frame.data[0] = bytes(8)
    publisher.publish(None, frame)
    assert publisher.ready(3)
    publisher.retire()
    publisher.publish(None, frame)
    assert unpack_from("<2Q", buf, 80) == (1, 2)
