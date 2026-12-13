from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
import logging
import threading

from PIL import Image
from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot

from solin.core.remote_control.media.scene_previews import (
    MAX_PREVIEW_JPEG_BYTES,
    RemoteScenePreviewHub,
    ScenePreviewDemand,
)
from solin.core.scenes.content_frame_channel import ContentFrame, SharedFrameChannelReader
from solin.core.scenes.engine import (
    MAX_REMOTE_SCENE_PREVIEW_BATCH_SIZE,
    MAX_REMOTE_SCENE_PREVIEW_HEIGHT,
    MAX_REMOTE_SCENE_PREVIEW_WIDTH,
    REMOTE_SCENE_PREVIEWS_CHANNEL,
    FrameChannelDescriptor,
    FrameChannelTransport,
    FrameEgressReadyEvent,
    FrameProducerKind,
    SceneEngineAck,
    remote_scene_preview_atlas_height,
)
from solin.core.scenes.model import VideoColorRange, VideoColorSpace, VideoPixelFormat

from .scene_runtime_controller import SceneRuntimeController


log = logging.getLogger(__name__)
_RETRY_DELAYS_MS = (100, 300)
_MAX_ATTEMPTS = len(_RETRY_DELAYS_MS) + 1


@dataclass(frozen=True, slots=True)
class _Feed:
    demand: ScenePreviewDemand
    reader: SharedFrameChannelReader
    descriptor: FrameChannelDescriptor

    def release(self) -> None:
        for release in (self.reader.unlink, self.reader.close):
            try:
                release()
            except OSError:
                log.debug("Could not release the remote preview atlas", exc_info=True)


class _PreviewWorker:
    """Read and encode at most one atlas at a time, coalescing newer edges."""

    def __init__(self, hub: RemoteScenePreviewHub) -> None:
        self._hub = hub
        self._condition = threading.Condition()
        self._feed: _Feed | None = None
        self._pending = False
        self._thread: threading.Thread | None = None

    def replace(self, feed: _Feed | None) -> None:
        with self._condition:
            previous, self._feed = self._feed, feed
            self._pending = feed is not None
            if feed is not None:
                # A render edge can precede the attach ACK on the pipe.
                self._wake_locked()
            else:
                self._condition.notify()
        if previous is not None:
            # The worker takes an owned copy while holding the condition.
            previous.release()

    def notify(self, event: FrameEgressReadyEvent) -> None:
        with self._condition:
            feed = self._feed
            if (
                feed is None
                or event.generation != feed.descriptor.generation
                or event.handle_token != feed.descriptor.handle_token
            ):
                return
            self._pending = True
            self._wake_locked()

    def _wake_locked(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(
                target=self._run,
                name="solin-remote-scene-jpeg",
                daemon=True,
            )
            self._thread.start()
        self._condition.notify()

    def _run(self) -> None:
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._pending or self._feed is None)
                feed = self._feed
                if feed is None:
                    self._thread = None
                    return
                self._pending = False
                try:
                    frame = feed.reader.read_latest(atlas=True)
                except (OSError, ValueError):
                    log.warning("Could not read the remote preview atlas", exc_info=True)
                    continue
            if frame is not None:
                frames = _encode_atlas(frame, feed.demand.scene_ids)
                self._hub.publish(feed.demand.generation, frames)


class RemoteScenePreviewController(QObject):
    """Bridge Media preview demand to one independent native scene-render feed."""

    _demand_changed = Signal()

    def __init__(self, runtime: SceneRuntimeController, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._runtime = runtime
        self._hub = RemoteScenePreviewHub(self._demand_changed.emit)
        self._worker = _PreviewWorker(self._hub)
        self._context: tuple[str, tuple[str, ...], bool] | None = None
        self._demand = ScenePreviewDemand()
        self._active: ScenePreviewDemand | None = None
        self._candidate: _Feed | None = None
        self._retired: _Feed | None = None
        self._pending: object | None = None
        self._may_be_attached = False
        self._attach_attempts = 0
        self._detach_attempts = 0
        self._retry = QTimer(self)
        self._retry.setSingleShot(True)
        self._retry.timeout.connect(self._sync_feed)
        self._demand_changed.connect(self._sync_feed, Qt.ConnectionType.QueuedConnection)
        runtime.engine_ready_changed.connect(self._on_engine_ready)
        runtime.engine_event.connect(self._on_engine_event)

    @property
    def hub(self) -> RemoteScenePreviewHub:
        return self._hub

    def set_context(self, context_id: str, scene_ids: tuple[str, ...], ready: bool) -> None:
        context = (context_id, scene_ids, ready)
        if context == self._context:
            return
        self._context = context
        self._on_engine_ready(self._runtime.engine_ready)

    @Slot()
    def stop(self) -> None:
        self._context = None
        self._hub.stop()
        self._sync_feed()

    @Slot(bool)
    def _on_engine_ready(self, engine_ready: bool) -> None:
        if not engine_ready:
            self._reset_native_state()
        if self._context is not None:
            context_id, scene_ids, ready = self._context
            self._hub.set_context(context_id, scene_ids, ready and engine_ready)
            self._sync_feed()

    @Slot(object)
    def _on_engine_event(self, event: object) -> None:
        if (
            isinstance(event, FrameEgressReadyEvent)
            and event.channel_id == REMOTE_SCENE_PREVIEWS_CHANNEL
        ):
            self._worker.notify(event)

    @Slot()
    def _sync_feed(self) -> None:
        self._read_demand()
        self._reconcile()

    def _read_demand(self) -> bool:
        demand = self._hub.take_demand()
        if demand == self._demand:
            return False
        self._demand = demand
        self._attach_attempts = self._detach_attempts = 0
        self._retry.stop()
        self._active = None
        self._worker.replace(None)
        return True

    def _reconcile(self) -> None:
        if (
            not self._runtime.engine_ready
            or self._pending is not None
            or self._retry.isActive()
            or self._active == self._demand
        ):
            return
        if (
            self._demand.scene_ids
            and self._attach_attempts < _MAX_ATTEMPTS
            and (self._candidate is None or self._candidate.demand == self._demand)
        ):
            self._attach_attempts += 1
            if self._candidate is None:
                self._candidate = self._allocate(self._demand)
                if self._candidate is None:
                    self._retry_or_reconcile(self._attach_attempts)
                    return
            self._dispatch(self._candidate)
        elif self._may_be_attached and self._detach_attempts < _MAX_ATTEMPTS:
            self._detach_attempts += 1
            self._dispatch(None)

    def _dispatch(self, feed: _Feed | None) -> None:
        ticket = object()
        self._pending = ticket
        if self._runtime.set_thumbnail_egress(
            feed.descriptor if feed is not None else None,
            feed.demand.scene_ids if feed is not None else (),
            MAX_REMOTE_SCENE_PREVIEW_WIDTH if feed is not None else 0,
            MAX_REMOTE_SCENE_PREVIEW_HEIGHT if feed is not None else 0,
            channel_id=REMOTE_SCENE_PREVIEWS_CHANNEL,
            on_complete=lambda ack: self._complete(ticket, feed, ack),
        ):
            self._may_be_attached = True
        else:
            self._reset_native_state()

    def _complete(self, ticket: object, feed: _Feed | None, ack: SceneEngineAck | None) -> None:
        if self._pending is not ticket:
            return
        self._pending = None
        # Consume any demand changes queued behind this reply before choosing a
        # retry, or exposing the reader to the encoding worker.
        changed = self._read_demand()

        if ack is not None:
            # The control pipe is ordered. A reply also settles the use of any
            # older mapping whose detach reply was lost.
            self._replace_retired_feed(None)
            candidate, self._candidate = self._candidate, None
            if feed is not None and ack.applied and feed.demand == self._demand:
                self._active = self._demand
                self._worker.replace(feed)
                return
            if candidate is not None:
                candidate.release()
        elif feed is None and self._candidate is not None:
            # The detach is already ordered ahead of the next attach. Retain
            # the obsolete mapping without letting it occupy the attach slot.
            candidate, self._candidate = self._candidate, None
            self._replace_retired_feed(candidate)
        # A timeout does not cancel the native command. Keep its mapping for a
        # replay of the same attach, or until an ordered detach finishes.
        if feed is None:
            if ack is not None and ack.applied:
                self._may_be_attached = False
                self._detach_attempts = 0
            elif not changed and (
                not self._demand.scene_ids or self._attach_attempts >= _MAX_ATTEMPTS
            ):
                self._retry_or_reconcile(self._detach_attempts)
                return
        elif not changed and feed.demand == self._demand:
            self._retry_or_reconcile(self._attach_attempts)
            return
        self._reconcile()

    def _replace_retired_feed(self, feed: _Feed | None) -> None:
        previous, self._retired = self._retired, feed
        if previous is not None:
            # Bound retained mappings across repeated timeouts and viewport
            # changes. Native writers that already attached own their mapping.
            previous.release()

    def _retry_or_reconcile(self, attempts: int) -> None:
        if 0 < attempts < _MAX_ATTEMPTS:
            self._retry.start(_RETRY_DELAYS_MS[attempts - 1])
        else:
            self._reconcile()

    def _reset_native_state(self) -> None:
        self._retry.stop()
        self._pending = None
        candidate, self._candidate = self._candidate, None
        if candidate is not None:
            candidate.release()
        self._replace_retired_feed(None)
        self._may_be_attached = False
        self._attach_attempts = self._detach_attempts = 0
        self._active = None
        self._worker.replace(None)

    @staticmethod
    def _allocate(demand: ScenePreviewDemand) -> _Feed | None:
        width, height = MAX_REMOTE_SCENE_PREVIEW_WIDTH, MAX_REMOTE_SCENE_PREVIEW_HEIGHT
        atlas_height = remote_scene_preview_atlas_height(len(demand.scene_ids), height)
        try:
            reader = SharedFrameChannelReader(None, width, atlas_height, create=True)
        except (OSError, ValueError):
            log.warning("Could not allocate the remote preview atlas", exc_info=True)
            return None
        descriptor = FrameChannelDescriptor(
            channel_id=REMOTE_SCENE_PREVIEWS_CHANNEL,
            generation=demand.generation,
            producer_kind=FrameProducerKind.SOLIN_OFFSCREEN,
            transport=FrameChannelTransport.SHARED_MEMORY_BGRA,
            handle_token=reader.name,
            width=width,
            height=atlas_height,
            pixel_format=VideoPixelFormat.BGRA,
            color_space=VideoColorSpace.SRGB,
            color_range=VideoColorRange.FULL,
        )
        return _Feed(demand, reader, descriptor)


def _encode_atlas(frame: ContentFrame, scene_ids: tuple[str, ...]) -> dict[str, bytes]:
    start = frame.atlas_start_index
    if not 0 <= start < len(scene_ids):
        return {}
    sampled = scene_ids[start : start + MAX_REMOTE_SCENE_PREVIEW_BATCH_SIZE]
    height, remainder = divmod(frame.height, len(sampled))
    if (
        remainder
        or not 0 < height <= MAX_REMOTE_SCENE_PREVIEW_HEIGHT
        or not 0 < frame.width <= MAX_REMOTE_SCENE_PREVIEW_WIDTH
    ):
        return {}
    cell_bytes = frame.stride * height
    frames = dict.fromkeys(sampled, b"")
    for index, scene_id in enumerate(sampled):
        if not frame.atlas_valid_cells & (1 << index):
            continue
        try:
            with Image.frombytes(
                "RGB",
                (frame.width, height),
                frame.data[index * cell_bytes : (index + 1) * cell_bytes],
                "raw",
                "BGRX",
                frame.stride,
                1,
            ) as image:
                for quality in (75, 45, 15):
                    with BytesIO() as buffer:
                        image.save(buffer, format="JPEG", quality=quality, optimize=True)
                        if buffer.tell() <= MAX_PREVIEW_JPEG_BYTES:
                            frames[scene_id] = buffer.getvalue()
                            break
        except (OSError, ValueError):
            log.debug("Could not encode a remote scene preview", exc_info=True)
    return frames
