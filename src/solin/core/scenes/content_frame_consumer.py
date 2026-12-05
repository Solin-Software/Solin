"""Sidecar-side content ingress: shared-memory frames → a libobs source.

Given a ``content_ingress`` :class:`FrameChannelDescriptor`, this opens the
shared-memory channel (:mod:`content_frame_channel`), creates a
``solin_frame_source`` in the libobs runtime, and pumps BGRA frames from the
channel into that source on a background thread so the app's rendered content
(timers, browser, still images) composites like any other source. The idle
screen has a separate session-owned native producer.

Each presentation epoch has its own frame source. New epochs cannot overwrite
pixels still used by an outgoing scene. The consumer owns the sources; the
control thread collects them after scene and native showing references retire.
"""

from __future__ import annotations

import logging
import threading
import time
from functools import partial
from typing import Any, Callable

from solin.core.scenes.content_frame_channel import ContentFrame, ContentImageFraming
from solin.core.scenes.libobs_image_framing import ImageTexture, LibobsImageFraming, image_texture_tiles

log = logging.getLogger(__name__)

# Only this transport is supported cross-platform (see content_frame_channel).
SHARED_MEMORY_BGRA = "shared_memory_bgra"
_POLL_SECONDS = 1.0 / 60.0

FrameSourceFactory = Callable[[Any, str], Any]


def _default_frame_source_factory(
    runtime: Any, name: str, *, cancelled: threading.Event,
) -> Any:
    from solin.core.media.obs_frame_source import create_frame_source

    return create_frame_source(runtime, name, cancelled=cancelled)


class ContentFrameConsumer:
    """Pumps BGRA frames from a shared channel into a libobs frame source."""

    def __init__(
        self,
        runtime: Any,
        descriptor: dict,
        *,
        frame_source_factory: FrameSourceFactory | None = None,
    ) -> None:
        self._runtime = runtime
        self._descriptor = descriptor
        self._stop = threading.Event()
        self._frame_source_factory = frame_source_factory or partial(
            _default_frame_source_factory, cancelled=self._stop,
        )
        self._reader: Any | None = None
        self._frame_source: Any | None = None
        self._sources: list[Any] = []
        self._thread: threading.Thread | None = None
        # Native uploads can wait for the graphics context. Keep their resource
        # lifetime separate from the condition used for IPC deadlines.
        self._pump_lock = threading.Lock()
        self._condition = threading.Condition()
        self._media_epoch: int | None = None
        self._image_frame_waiting: ContentFrame | None = None
        self._image_upload_retry: ContentFrame | None = None
        self._framing: ContentImageFraming | None = None
        self._framing_sequence = 0

    @property
    def handle_token(self) -> str | None:
        token = self._descriptor.get("handle_token")
        return str(token) if token else None

    @property
    def source(self) -> Any | None:
        with self._condition:
            return self._frame_source.source if self._frame_source is not None else None

    def source_for_epoch(self, media_epoch: int) -> Any | None:
        """Borrow only an uploaded source matching the preparation's identity."""
        with self._condition:
            if self._stop.is_set() or self._media_epoch != media_epoch:
                return None
            return self._frame_source.source if self._frame_source is not None else None

    def collect_unused_sources(self, referenced_sources: tuple[Any, ...]) -> None:
        """Release old epochs on the control thread, after all renderers retire.

        Scene references also pin hidden sources: pylibobs release marks its
        source removed, so native reference counting alone cannot preserve them.
        Never release under the condition used for preparation deadlines.
        """
        with self._condition:
            retired = [
                wrapper for wrapper in self._sources
                if wrapper is not self._frame_source
                and not any(wrapper.source is source for source in referenced_sources)
                and not wrapper.source.showing
            ]
        for wrapper in retired:
            try:
                wrapper.release()
            except Exception:  # noqa: BLE001 - preserve owner for the next collection
                log.warning("Could not release a retired content source", exc_info=True)
            else:
                with self._condition:
                    self._sources.remove(wrapper)

    def _release_unpublished(self, wrapper: Any) -> None:
        try:
            wrapper.release()
        except Exception:  # noqa: BLE001 - failed native removal needs an owned retry
            with self._condition:
                self._sources.append(wrapper)
            log.warning("Could not release an unpublished content source", exc_info=True)

    def start(self) -> bool:
        """Open the channel and start pumping. False if unusable or stopped."""
        with self._pump_lock:
            if self._stop.is_set():
                return False
            if self._thread is not None:
                return True
            return self._start()

    def _start(self) -> bool:
        from solin.core.scenes.content_frame_channel import SharedFrameChannelReader

        token = self.handle_token
        width = int(self._descriptor.get("width") or 0)
        height = int(self._descriptor.get("height") or 0)
        if not token or width <= 0 or height <= 0:
            return False
        try:
            self._reader = SharedFrameChannelReader(token, width, height)
        except Exception:  # noqa: BLE001 - the app may not have created it yet
            log.warning("Could not open content frame channel %r", token, exc_info=True)
            return False
        self._frame_source = self._frame_source_factory(self._runtime, "solin-content")
        if self._frame_source is None:
            self._reader.close()
            self._reader = None
            return False
        self._sources.append(self._frame_source)
        self._thread = threading.Thread(
            target=self._run, name="solin-content-pump", daemon=True
        )
        self._thread.start()
        return True

    def pump_once(self) -> bool:
        """Deliver the newest frame to libobs. True if a frame was pushed."""
        with self._pump_lock:
            reader = self._reader
            frame_source = self._frame_source
            if self._stop.is_set() or reader is None or frame_source is None:
                return False
            self._accept_framing(reader, frame_source)
            frame = reader.read_latest()
            retry, self._image_upload_retry = self._image_upload_retry, None
            if frame is None:
                frame = self._image_frame_waiting or retry
            if frame is None:
                return False
            self._image_frame_waiting = None
            with self._condition:
                previous_epoch = self._media_epoch
            if previous_epoch is not None and frame.media_epoch < previous_epoch:
                return False
            if frame.media_epoch == previous_epoch and isinstance(frame_source, LibobsImageFraming):
                return False  # One still per epoch, even when a new consumer requests it.
            framing = self._framing if frame.is_image else None
            if frame.is_image and (
                framing is None or framing.media_epoch != frame.media_epoch or framing.transform is None
            ):
                if self._framing is None or self._framing.media_epoch <= frame.media_epoch:
                    self._image_frame_waiting = frame
                return False
            new_epoch = previous_epoch is not None and frame.media_epoch != previous_epoch
            previous_source = frame_source
            if new_epoch:
                frame_source = self._frame_source_factory(
                    self._runtime, f"solin-content-{frame.media_epoch}",
                )
                if frame_source is None:
                    self._retry_image_upload(frame, retry)
                    return False
            try:
                if framing is not None:
                    uploaded = self._upload_image(frame_source, frame, framing)
                else:
                    uploaded = frame_source if frame_source.push_bgra(
                        frame.data, frame.width, frame.height, frame.stride,
                        reset=frame.media_epoch != previous_epoch,
                    ) else None
                if uploaded is None:
                    if new_epoch:
                        self._release_unpublished(frame_source)
                    self._retry_image_upload(frame, retry)
                    return False
                frame_source = uploaded
            except Exception:  # noqa: BLE001 - release new epoch source before re-raising
                if new_epoch:
                    self._release_unpublished(frame_source)
                self._retry_image_upload(frame, retry)
                raise
            if new_epoch and isinstance(previous_source, LibobsImageFraming):
                previous_source.freeze()
            with self._condition:
                if new_epoch:
                    self._sources.append(frame_source)
                elif frame_source is not previous_source:
                    # The viewport now owns the original frame source.
                    self._sources[self._sources.index(previous_source)] = frame_source
                if self._stop.is_set():
                    return False
                self._frame_source = frame_source
                self._media_epoch = frame.media_epoch
                self._condition.notify_all()
                return True

    def _retry_image_upload(self, frame: ContentFrame, previous_retry: ContentFrame | None) -> None:
        # A still has no next frame to recover from a transient native failure.
        if frame.is_image and not self._stop.is_set():
            if frame is previous_retry:
                log.warning("Could not prepare the projected image for epoch %s", frame.media_epoch)
            else:
                self._image_upload_retry = frame

    def _upload_image(
        self, first_source: Any, frame: ContentFrame, framing: ContentImageFraming,
    ) -> LibobsImageFraming | None:
        textures: list[ImageTexture] = []
        name = f"solin-content-{frame.media_epoch}"
        viewport = None
        try:
            for x, y, tile in image_texture_tiles(frame):
                owner = first_source if not textures else self._frame_source_factory(
                    self._runtime, f"{name}-tile-{x}-{y}",
                )
                if owner is None:
                    return None
                textures.append(ImageTexture(x, y, owner))
                if not owner.push_bgra(tile.data, tile.width, tile.height, tile.stride, reset=True):
                    return None
            viewport = LibobsImageFraming(
                self._runtime.ob, tuple(textures), name, frame.width, frame.height, framing,
                cancelled=self._stop,
            )
            return viewport
        finally:
            if viewport is None:
                for texture in reversed(textures[1:]):
                    self._release_unpublished(texture.owner)

    def _accept_framing(self, reader: Any, source: Any) -> None:
        snapshot: tuple[int, ContentImageFraming] | None = reader.read_image_framing()
        if snapshot is None or snapshot[0] == self._framing_sequence:
            return
        sequence, framing = snapshot
        self._framing_sequence = sequence
        self._framing = framing
        if isinstance(source, LibobsImageFraming):
            if framing.media_epoch == self._media_epoch and framing.transform is not None:
                source.set_target(framing.transform, animate=framing.animate)
            elif self._media_epoch is not None and framing.media_epoch > self._media_epoch:
                source.freeze()

    def wait_for_epoch(self, media_epoch: int, *, deadline: float) -> bool:
        """Wait for the requested presentation's first GPU upload, within the IPC deadline."""
        with self._condition:
            while not self._stop.is_set():
                if self._media_epoch is not None and self._media_epoch >= media_epoch:
                    return self._media_epoch == media_epoch
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)
            return False

    def _run(self) -> None:
        while not self._stop.wait(_POLL_SECONDS):
            try:
                self.pump_once()
            except Exception:  # noqa: BLE001 - the pump must never die on one bad frame
                log.debug("content frame pump errored", exc_info=True)

    def stop(self) -> tuple[Any, ...]:
        """Stop ingress; return any native sources still needing release retries."""
        pending = []
        for frame_source in self.detach_sources():
            try:
                frame_source.release()
            except Exception:  # noqa: BLE001 - transfer callback ownership to the caller
                pending.append(frame_source)
                log.warning("content frame source release errored", exc_info=True)
        return tuple(pending)

    def detach_sources(self) -> tuple[Any, ...]:
        """Stop ingress and transfer its frozen native sources to the caller.

        Channel replacement must not release presentations still borrowed by
        scenes or outputs. The new owner retires them after those references end.
        """
        self._stop.set()
        with self._condition:
            self._condition.notify_all()
        thread = self._thread
        if thread is not None:
            thread.join()
        # Also drain explicit pump_once callers before freeing borrowed native
        # resources. A timeout cannot make an unfinished native upload safe.
        with self._pump_lock:
            self._thread = None
            with self._condition:
                sources, self._sources = self._sources, []
                self._frame_source = None
                self._image_frame_waiting = None
                self._image_upload_retry = None
            for source in sources:
                if isinstance(source, LibobsImageFraming):
                    source.freeze()
            reader, self._reader = self._reader, None
            if reader is not None:
                try:
                    reader.close()
                except Exception:  # noqa: BLE001 - shm boundary
                    log.debug("content frame channel close errored", exc_info=True)
            return tuple(sources)
