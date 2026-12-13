"""Cross-platform shared-memory BGRA frame channel.

Used both directions of the libobs sidecar boundary:

* **content ingress** — the app publishes timers, browser frames and stills
  as BGRA and the sidecar composites them (app = writer/creator).
* **preview egress** — the sidecar renders a scene composite back for the
  editor preview (sidecar = writer, app = reader/creator).

Either side may **create** the block; the other **attaches** to it by name.
The channel uses :class:`multiprocessing.shared_memory.SharedMemory`
(POSIX shm on Linux/macOS, a named file mapping on Windows).

One writer and one reader share a fixed-size block: a small header + a BGRA
payload. A seqlock (an even/odd sequence counter) lets the reader take a
tear-free snapshot without locking the writer:

    writer: seq→odd (writing) → write dims+payload → seq→even (done)
    reader: read seq → copy payload → read seq again; keep it only if both reads
            are equal and even (otherwise the writer was mid-frame; skip).

The reader also skips frames it has already delivered. Stills that exceed the
fixed pixel capacity use a named block for their pixels. A separate seqlock
in the header carries the latest still framing without republishing its pixels.
"""

from __future__ import annotations

import logging
import struct
import sys
from dataclasses import dataclass
from multiprocessing import shared_memory

from solin.core.projection.image_framing import ImageTransform

log = logging.getLogger(__name__)

_MAGIC = b"SFC3"
_HEADER_SIZE = 192
# Header layout (little-endian): magic@0 (4s), seq@8 (uint64), width@16 (uint32),
# height@20 (uint32), stride@24 (uint32), format@28 (uint32; 0 = BGRA),
# media_epoch@32 (uint64). Identity and pixels are published in one snapshot.
_SEQ_OFFSET = 8
_DIMS_OFFSET = 16
_FORMAT_OFFSET = 28
_FORMAT_BGRA = 0
_EPOCH_OFFSET = 32
_IMAGE_OFFSET = 40
_EXTERNAL_NAME_OFFSET = 48
_EXTERNAL_NAME = struct.Struct("<64s")
# Framing has its own sequence. Changing the target never rewrites frame pixels.
_FRAMING_SEQ_OFFSET = 112
_FRAMING_OFFSET = 120
_FRAMING = struct.Struct("<QIIddd??")
# Mask (relative to the slice) and start index are part of the frame seqlock.
_ATLAS_OFFSET = 168
_ATLAS = struct.Struct("<II")


@dataclass(frozen=True, slots=True)
class ContentImageFraming:
    media_epoch: int
    canvas_width: int
    canvas_height: int
    transform: ImageTransform | None
    animate: bool


@dataclass(frozen=True, slots=True)
class ContentFrame:
    """One BGRA snapshot read from the channel."""

    data: bytes
    width: int
    height: int
    stride: int
    media_epoch: int
    is_image: bool = False
    atlas_valid_cells: int = 0
    atlas_start_index: int = 0


def _payload_bytes(width: int, height: int) -> int:
    return width * height * 4


def _attach_shared_memory(name: str) -> shared_memory.SharedMemory:
    """Attach to an existing block WITHOUT tracking it for unlink.

    Only the process that *created* the block should ever ``shm_unlink`` it.
    But on POSIX, :class:`multiprocessing.shared_memory.SharedMemory` registers
    every opened name with this process's ``resource_tracker`` — including plain
    attaches — and ``close()`` never unregisters, so an attaching process (here
    the sidecar) would unlink the *creator's* still-live block when it exits or
    restarts, breaking the channel. Opening with ``track=False`` (Python 3.13+),
    or unregistering after the fact (earlier versions), keeps ownership with the
    creator.
    """
    if sys.version_info >= (3, 13):
        return shared_memory.SharedMemory(name=name, track=False)
    shm = shared_memory.SharedMemory(name=name)
    if not sys.platform.startswith("win"):
        try:
            from multiprocessing import resource_tracker

            resource_tracker.unregister(shm._name, "shared_memory")  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 - best-effort; a missing tracker is fine
            log.debug("resource_tracker unregister skipped", exc_info=True)
    return shm


def _init_header(buf: memoryview[int], width: int, height: int) -> None:
    buf[:_HEADER_SIZE] = bytes(_HEADER_SIZE)
    struct.pack_into("<4s", buf, 0, _MAGIC)
    struct.pack_into("<Q", buf, _SEQ_OFFSET, 0)
    struct.pack_into("<III", buf, _DIMS_OFFSET, width, height, width * 4)
    struct.pack_into("<I", buf, _FORMAT_OFFSET, _FORMAT_BGRA)
    struct.pack_into("<Q", buf, _EPOCH_OFFSET, 0)


class SharedFrameChannelWriter:
    """Producer side: writes frames into the shared block.

    Creates the block by default (content ingress, app-side). Pass
    ``create=False`` to *attach* to a block another process created (preview
    egress, sidecar-side) — then the creator has already written the header.
    """

    def __init__(
        self,
        width: int,
        height: int,
        *,
        name: str | None = None,
        create: bool = True,
    ) -> None:
        if width <= 0 or height <= 0:
            raise ValueError("frame dimensions must be positive")
        self._width = width
        self._height = height
        self._payload = _payload_bytes(width, height)
        if create:
            self._shm = shared_memory.SharedMemory(
                create=True, size=_HEADER_SIZE + self._payload, name=name
            )
        else:
            if not name:
                raise ValueError("attaching a writer requires the block name")
            self._shm = _attach_shared_memory(name)  # creator owns the unlink
        buf = self._shm.buf
        if buf is None:
            raise ValueError("frame channel is closed")
        self._buf: memoryview[int] | None = buf
        self._version = 0
        self._framing_version = 0
        self._external_pixels: shared_memory.SharedMemory | None = None
        if create:
            _init_header(buf, width, height)

    @property
    def name(self) -> str:
        return self._shm.name

    def write(
        self,
        data: bytes | memoryview,
        *,
        stride: int | None = None,
        width: int | None = None,
        height: int | None = None,
        media_epoch: int = 0,
        is_image: bool = False,
        atlas_valid_cells: int | None = None,
        atlas_start_index: int = 0,
    ) -> None:
        """Publish one BGRA frame (tear-free via the seqlock).

        ``width``/``height`` describe *this frame*, which may be smaller than the
        channel — the content ingress publishes a picture at its own size and lets
        the scene item scale it up. Stamping the channel's dimensions instead told
        the reader that a small picture was a full-canvas frame, so it rendered at
        native size in the canvas corner with the rest left empty. Both default to
        the channel's dimensions, which is what the full-frame egress writers send.
        """
        buf = self._buf
        if buf is None:
            raise ValueError("frame channel is closed")
        if isinstance(media_epoch, bool) or not isinstance(media_epoch, int) or not 0 <= media_epoch < 2**64:
            raise ValueError("media epoch must be a non-negative 64-bit integer")
        if atlas_valid_cells is not None and (
            type(atlas_valid_cells) is not int or not 0 <= atlas_valid_cells < 2**32
        ):
            raise ValueError("atlas valid cells must be a 32-bit bitmask")
        if type(atlas_start_index) is not int or not 0 <= atlas_start_index < 2**32:
            raise ValueError("atlas start index must be an unsigned 32-bit integer")
        frame_width = self._width if width is None else int(width)
        frame_height = self._height if height is None else int(height)
        stride = frame_width * 4 if stride is None else int(stride)
        if frame_width <= 0 or frame_height <= 0 or stride <= 0:
            return
        external = None
        if is_image and frame_height * stride > self._payload:
            # Large stills keep the original pixels for zoom. Only the current
            # image gets a larger block, leaving live frames in the fixed block.
            size = frame_height * stride
            if len(data) < size:
                raise ValueError("Incomplete image pixels")
            external = shared_memory.SharedMemory(create=True, size=size)
            try:
                pixels = external.buf
                if pixels is None:
                    raise ValueError("Image pixel buffer is closed")
                # The mapping can be larger than the requested pixel payload.
                pixels[:size] = data[:size]
            except BaseException:  # noqa: BLE001 - release unpublished shared memory even on interruption
                external.close()
                external.unlink()
                raise
        else:
            # Keep live frames inside the fixed-size pixel buffer.
            frame_height = min(frame_height, self._payload // stride)
        if frame_height <= 0:
            return
        count = min(len(data), frame_height * stride)
        writing = self._version + 1  # odd → a write is in progress
        struct.pack_into("<Q", buf, _SEQ_OFFSET, writing)
        struct.pack_into(
            "<III", buf, _DIMS_OFFSET, frame_width, frame_height, stride
        )
        struct.pack_into("<Q", buf, _EPOCH_OFFSET, media_epoch)
        struct.pack_into("<?", buf, _IMAGE_OFFSET, is_image)
        _ATLAS.pack_into(buf, _ATLAS_OFFSET, atlas_valid_cells or 0, atlas_start_index)
        _EXTERNAL_NAME.pack_into(buf, _EXTERNAL_NAME_OFFSET, external.name.encode("ascii") if external else b"")
        if external is None:
            buf[_HEADER_SIZE:_HEADER_SIZE + count] = data[:count]
        done = writing + 1  # even → complete
        struct.pack_into("<Q", buf, _SEQ_OFFSET, done)
        self._version = done
        old, self._external_pixels = self._external_pixels, external
        if old is not None:
            old.close()
            old.unlink()

    def set_image_framing(self, framing: ContentImageFraming) -> None:
        buf = self._buf
        if buf is None:
            raise ValueError("frame channel is closed")
        writing = self._framing_version + 1
        struct.pack_into("<Q", buf, _FRAMING_SEQ_OFFSET, writing)
        transform = framing.transform
        _FRAMING.pack_into(
            buf, _FRAMING_OFFSET, framing.media_epoch, framing.canvas_width, framing.canvas_height,
            transform.zoom if transform is not None else 1.0,
            transform.norm_x if transform is not None else 0.0,
            transform.norm_y if transform is not None else 0.0,
            transform is not None, framing.animate,
        )
        self._framing_version = writing + 1
        struct.pack_into("<Q", buf, _FRAMING_SEQ_OFFSET, self._framing_version)

    def close(self) -> None:
        external, self._external_pixels = self._external_pixels, None
        if external is not None:
            external.close()
            external.unlink()
        buf, self._buf = self._buf, None
        if buf is not None:
            buf.release()
        self._shm.close()

    def unlink(self) -> None:
        self._shm.unlink()


class SharedFrameChannelReader:
    """Consumer side: reads frames from the shared block.

    Attaches to an existing block by default (content ingress, sidecar-side).
    Pass ``create=True`` (with ``name=None`` for an auto-generated name) to
    *create and own* the block instead — the egress case, where the app-side
    reader owns the channel and the sidecar attaches as a writer.
    """

    def __init__(
        self,
        name: str | None,
        width: int,
        height: int,
        *,
        create: bool = False,
    ) -> None:
        self._payload = _payload_bytes(width, height)
        if create:
            self._shm = shared_memory.SharedMemory(
                create=True, size=_HEADER_SIZE + self._payload, name=name
            )
        else:
            if not name:
                raise ValueError("attaching a reader requires the block name")
            self._shm = _attach_shared_memory(name)  # creator owns the unlink
        buf = self._shm.buf
        if buf is None:
            raise ValueError("frame channel is closed")
        self._buf: memoryview[int] | None = buf
        if create:
            _init_header(buf, width, height)
        self._width = width
        self._height = height
        self._last_seq = 0
        if bytes(buf[0:4]) != _MAGIC:
            self.close()
            raise ValueError("not a Solin content frame channel")

    @property
    def name(self) -> str:
        return self._shm.name

    def unlink(self) -> None:
        self._shm.unlink()

    def read_latest(self, *, atlas: bool = False) -> ContentFrame | None:
        """Return the newest complete frame, or None if none/torn/already read."""
        buf = self._buf
        if buf is None:
            raise ValueError("frame channel is closed")
        (seq_before,) = struct.unpack_from("<Q", buf, _SEQ_OFFSET)
        if seq_before == 0 or seq_before & 1 or seq_before == self._last_seq:
            return None
        width, height, stride = struct.unpack_from("<III", buf, _DIMS_OFFSET)
        (media_epoch,) = struct.unpack_from("<Q", buf, _EPOCH_OFFSET)
        (is_image,) = struct.unpack_from("<?", buf, _IMAGE_OFFSET)
        valid_cells, start_index = _ATLAS.unpack_from(buf, _ATLAS_OFFSET) if atlas else (0, 0)
        size = height * stride
        if not width or not height or stride < width * 4:
            return None
        if is_image and size > self._payload:
            (token,) = _EXTERNAL_NAME.unpack_from(buf, _EXTERNAL_NAME_OFFSET)
            token = token.rstrip(b"\0")
            if not token or struct.unpack_from("<Q", buf, _SEQ_OFFSET)[0] != seq_before:
                return None
            try:
                pixels = _attach_shared_memory(token.decode("ascii"))
            except (FileNotFoundError, UnicodeError):
                return None  # The writer has advanced to another presentation.
            try:
                payload = pixels.buf
                if payload is None or size > pixels.size:
                    return None
                data = bytes(payload[:size])
            finally:
                pixels.close()
        else:
            if size > self._payload:
                return None
            data = bytes(buf[_HEADER_SIZE:_HEADER_SIZE + size])
        (seq_after,) = struct.unpack_from("<Q", buf, _SEQ_OFFSET)
        if seq_before != seq_after:
            return None  # the writer updated mid-copy; skip this frame
        self._last_seq = seq_before
        return ContentFrame(
            data=data, width=int(width), height=int(height), stride=int(stride),
            media_epoch=media_epoch,
            is_image=is_image,
            atlas_valid_cells=valid_cells,
            atlas_start_index=start_index,
        )

    def read_image_framing(self) -> tuple[int, ContentImageFraming] | None:
        buf = self._buf
        if buf is None:
            raise ValueError("frame channel is closed")
        (sequence,) = struct.unpack_from("<Q", buf, _FRAMING_SEQ_OFFSET)
        if not sequence or sequence & 1:
            return None
        epoch, width, height, zoom, x, y, is_image, animate = _FRAMING.unpack_from(buf, _FRAMING_OFFSET)
        if struct.unpack_from("<Q", buf, _FRAMING_SEQ_OFFSET)[0] != sequence:
            return None
        transform = ImageTransform(zoom, x, y) if is_image else None
        return sequence, ContentImageFraming(epoch, width, height, transform, animate)

    def close(self) -> None:
        buf, self._buf = self._buf, None
        if buf is not None:
            buf.release()
        self._shm.close()
