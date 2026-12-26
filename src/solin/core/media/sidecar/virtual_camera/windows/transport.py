"""DirectShow broker v3 and SLNVDO01 shared frame channel v2."""

import hashlib
import mmap
from ctypes import c_uint64
from dataclasses import dataclass
from struct import pack, pack_into
from time import monotonic_ns

REQUEST_SIZE = 32
RESPONSE_SIZE = 640
PRESENCE = b"\xa5"
_REQUEST_PREFIX = pack("<8sHHI", b"SLNBRK03", 3, REQUEST_SIZE, 0)
_HEADER = 128
_SLOT_HEADER = 64
_SLOTS = 3
_MAX_SEQUENCE = (1 << 62) - 1


def pipe_name(sid: str, session: int) -> str:
    digest = hashlib.sha256(f"{sid}:{session}".encode("utf-16-le")).hexdigest()
    return rf"\\.\pipe\Solin.VirtualCamera.FrameBroker.v3.{digest}"


@dataclass(frozen=True, slots=True)
class Layout:
    width: int
    height: int

    def __post_init__(self) -> None:
        if self.width <= 0 or self.height <= 0 or self.width % 2 or self.height % 2:
            raise ValueError("NV12 requires positive even dimensions")

    @property
    def payload(self) -> int:
        return self.width * self.height * 3 // 2

    @property
    def slot_size(self) -> int:
        return (_SLOT_HEADER + self.payload + 63) & ~63

    @property
    def size(self) -> int:
        return _HEADER + _SLOTS * self.slot_size

    def describe(self, target: bytearray | mmap.mmap, offset: int) -> None:
        # Width, height, NV12, two planes, Y/UV strides and UV offset.
        w, h = self.width, self.height
        pack_into("<6IQ", target, offset, w, h, 2, 2, w, w, w * h)


class Endpoint:
    """The pipe advertises one immutable mapping per producer lifetime."""

    def __init__(self, path: str, layout: Layout, generation: int, fps: int) -> None:
        name = path.encode("utf-8")
        if not 0 < len(name) <= 512 or b"\0" in name or generation <= 0 or not 0 < fps <= 240:
            raise ValueError("Invalid virtual camera endpoint")
        data = bytearray(RESPONSE_SIZE - 32)
        pack_into("<3Q", data, 0, layout.size, generation, layout.payload)
        layout.describe(data, 24)
        pack_into("<IIH", data, 56, fps, 1, len(name))
        data[96 : 96 + len(name)] = name
        self._data = bytes(data)

    def reply(self, request: bytes, authorized: bool) -> tuple[bytes, bool]:
        valid = len(request) == REQUEST_SIZE and request.startswith(_REQUEST_PREFIX)
        nonce = request[16:] if valid else bytes(16)
        status = 1 if not valid else 0 if authorized else 3
        header = pack("<8sHHI16s", b"SLNBRP03", 3, RESPONSE_SIZE, status, nonce)
        return header + (self._data if status == 0 else bytes(len(self._data))), status == 0


class Ring:
    """Single x64 writer. Publish each slot only after both borrowed planes have been copied."""

    def __init__(self, buffer: mmap.mmap | bytearray, layout: Layout, generation: int) -> None:
        if len(buffer) < layout.size or generation <= 0:
            raise ValueError("Invalid shared frame channel")
        self._buffer = buffer
        self._layout = layout
        self._sequence = 0
        self._heartbeat = 1
        buffer[:_HEADER] = bytes(_HEADER)
        pack_into("<8sHHI", buffer, 0, b"SLNVDO01", 2, _HEADER, _SLOTS)
        layout.describe(buffer, 16)
        pack_into("<6Q", buffer, 48, generation, layout.payload, layout.slot_size, layout.size, 0, 1)

    def write(self, y: memoryview, y_stride: int, uv: memoryview, uv_stride: int, timestamp: int) -> None:
        layout = self._layout
        w, h = layout.width, layout.height
        if (
            y_stride < w
            or uv_stride < w
            or len(y) < (h - 1) * y_stride + w
            or len(uv) < (h // 2 - 1) * uv_stride + w
            or not 0 <= timestamp < 1 << 64
        ):
            raise ValueError("Malformed NV12 frame")
        seq = self._sequence % _MAX_SEQUENCE + 1
        slot = _HEADER + (seq - 1) % _SLOTS * layout.slot_size
        buf = self._buffer
        # The native reader checks the aligned sequence before and after reading.
        # Odd means in flight. On x64 the stores are observed in program order.
        # Use native aligned uint64 stores. Struct packing can clear bytes
        # before assigning them, exposing transient counters to another process.
        stamp = c_uint64.from_buffer(buf, slot)
        stamp.value = seq * 2 - 1
        pack_into("<5QI", buf, slot + 8, seq, timestamp, 0, monotonic_ns(), layout.payload, 0)
        offset = slot + _SLOT_HEADER
        with memoryview(buf) as target:
            _copy(target, offset, y, y_stride, w, h)
            _copy(target, offset + w * h, uv, uv_stride, w, h // 2)
        stamp.value = seq * 2
        c_uint64.from_buffer(buf, 80).value = seq
        self._sequence = seq
        self._heartbeat = self._heartbeat % _MAX_SEQUENCE + 1
        c_uint64.from_buffer(buf, 88).value = self._heartbeat


def _copy(target: memoryview, offset: int, plane: memoryview, stride: int, width: int, rows: int) -> None:
    if stride == width:
        size = width * rows
        target[offset : offset + size] = plane[:size]
        return
    for start in range(0, stride * rows, stride):
        target[offset : offset + width] = plane[start : start + width]
        offset += width
