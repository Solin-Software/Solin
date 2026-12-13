"""Native viewport and animation for one projected still."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterator
from concurrent.futures import CancelledError
from dataclasses import replace
from typing import Any, NamedTuple, cast

from solin.core.projection.image_framing import ImageTransform, is_identity_image_transform
from solin.core.projection.transform_animation import ProjectionTransformAnimation
from solin.core.scenes.content_frame_channel import ContentFrame, ContentImageFraming

log = logging.getLogger(__name__)
_TEXTURE_TILE_SIZE = 4096
_FIRST_VIEWPORT_TIMEOUT_SECONDS = 2.0
# The crop filter samples linearly against a transparent texture border.
# Keep its entire sampling footprint inside the intermediate render target.
_CROP_FILTER_INSET = 1


class ImageTexture(NamedTuple):
    x: int
    y: int
    owner: Any


def image_texture_tiles(frame: ContentFrame) -> Iterator[tuple[int, int, ContentFrame]]:
    """Keep stills larger than a backend's texture limit at their original resolution."""
    if max(frame.width, frame.height) <= _TEXTURE_TILE_SIZE:
        yield 0, 0, frame
        return
    pixels = memoryview(frame.data)
    for y in range(0, frame.height, _TEXTURE_TILE_SIZE):
        height = min(_TEXTURE_TILE_SIZE, frame.height - y)
        for x in range(0, frame.width, _TEXTURE_TILE_SIZE):
            width = min(_TEXTURE_TILE_SIZE, frame.width - x)
            row_bytes = width * 4
            start = y * frame.stride + x * 4
            data = b"".join(
                pixels[offset:offset + row_bytes]
                for offset in range(start, start + height * frame.stride, frame.stride)
            )
            yield x, y, ContentFrame(data, width, height, row_bytes, frame.media_epoch, is_image=True)


class LibobsImageFraming:
    """Share a cropped GPU composition across every layer using this image."""

    def __init__(
        self, ob: Any, textures: tuple[ImageTexture, ...], name: str,
        width: int, height: int, framing: ContentImageFraming, *,
        cancelled: threading.Event | None = None,
    ) -> None:
        from pylibobs._ffi import get_lib

        initial = framing.transform
        if initial is None:
            raise ValueError("An image viewport requires an initial transform")
        self._ob = ob
        self._textures = list(textures)
        self._width, self._height = width, height
        canvas_width, canvas_height = self._canvas = (framing.canvas_width, framing.canvas_height)
        self._fit = min(canvas_width / width, canvas_height / height)
        self._identity_viewport = (
            min(width, canvas_width, max(1, width * canvas_height // height)),
            min(height, canvas_height, max(1, height * canvas_width // width)),
        )
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._animation = ProjectionTransformAnimation()
        self._pending: tuple[ImageTransform, bool] | None = None
        self._viewport = (0, 0)
        self._filter: Any = None
        self._items: list[tuple[int, int, Any]] = []
        self._tick: Any = None
        self._scene = ob.Scene.create_private(f"{name}-image")
        self.source = self._scene.as_source()
        try:
            # Scene settings support a custom canvas size independently of the
            # render format. Load them before adding the image item.
            self.source.update({
                "custom_size": True,
                "cx": canvas_width + 2 * _CROP_FILTER_INSET,
                "cy": canvas_height + 2 * _CROP_FILTER_INSET,
            })
            cast(Any, get_lib()).obs_source_load(self.source._ptr)
            for x, y, owner in textures:
                self._items.append((x, y, self._scene.add(owner.source)))
            self._filter = ob.Source.create_private("crop_filter", f"{name}-viewport", {
                "relative": False, "cx": canvas_width, "cy": canvas_height,
                "left": _CROP_FILTER_INSET, "top": _CROP_FILTER_INSET,
            })
            # The filter draws the private scene into a bounded texture. Without
            # it, a nested scene can draw past its nominal bounds into its parent.
            self.source.add_filter(self._filter)
            self._transform = ob.TransformInfo()
            # A new reader may attach after the operator already applied this
            # framing. Only changes to a live viewport start a transition.
            self._animation.set_target(initial, animate=False)
            self._update_item()
            self._tick = ob.add_tick_callback(self._on_tick)
            # OBS computes the crop dimensions in its source tick. Publish the
            # epoch only once scene items can see the actual viewport size.
            deadline = time.monotonic() + _FIRST_VIEWPORT_TIMEOUT_SECONDS
            while not self._ready.wait(min(1 / 60, max(0, deadline - time.monotonic()))):
                if cancelled is not None and cancelled.is_set():
                    raise CancelledError()
                if time.monotonic() >= deadline:
                    raise TimeoutError("Native image viewport did not become ready")
        except BaseException:  # noqa: BLE001 - release partially initialized OBS resources even on interruption
            self._release_viewport()
            raise

    def set_target(self, transform: ImageTransform, *, animate: bool) -> None:
        with self._lock:
            self._pending = transform, animate

    def freeze(self) -> None:
        with self._lock:
            self._pending = None
            self._animation.set_target(self._last_drawn, animate=False)

    def _on_tick(self, _seconds: float) -> None:
        # The producer may update the target concurrently; it never owns the
        # compositor's tick or waits for the next frame under this lock.
        with self._lock:
            if not self._ready.is_set() and (self.source.width, self.source.height) == self._viewport:
                self._ready.set()
            pending, self._pending = self._pending, None
            if pending is not None:
                transform, animate = pending
                self._animation.set_target(transform, animate=animate)
            elif not self._animation.is_active:
                return
            try:
                self._update_item()
            except Exception:  # noqa: BLE001 - native callback boundary
                self._animation.set_target(self._last_drawn, animate=False)
                log.exception("Could not apply the projected image transform")

    def _update_item(self) -> None:
        transform = self._animation.sample()
        canvas_width, canvas_height = self._canvas
        if is_identity_image_transform(transform):
            # Preserve the original source aspect and actual-size behaviour when
            # unframed. During zoom/pan the source is the full projection canvas.
            viewport = self._identity_viewport
            scale = (viewport[0] / self._width, viewport[1] / self._height)
            position = (0.0, 0.0)
        else:
            zoom = self._fit * transform.zoom
            scale = (zoom, zoom)
            viewport = self._canvas
            position = (
                (canvas_width - self._width * zoom) / 2 + transform.norm_x * canvas_width,
                (canvas_height - self._height * zoom) / 2 + transform.norm_y * canvas_height,
            )
        if viewport != self._viewport:
            self._filter.update({"cx": viewport[0], "cy": viewport[1]})
            self._viewport = viewport
        for x, y, item in self._items:
            pos = (
                position[0] + x * scale[0] + _CROP_FILTER_INSET,
                position[1] + y * scale[1] + _CROP_FILTER_INSET,
            )
            item.set_transform(replace(self._transform, pos=pos, scale=scale))
        self._last_drawn = transform

    def _release_viewport(self) -> None:
        if self._tick is not None:
            self._ob.remove_tick_callback(self._tick)
            self._tick = None
        while self._items:
            self._items[-1][2].release()
            self._items.pop()
        if self._filter is not None:
            self.source.remove_filter(self._filter)
            self._filter.release()
            self._filter = None
        self._scene.release()

    def release(self) -> None:
        self._release_viewport()
        while self._textures:
            self._textures[-1].owner.release()
            self._textures.pop()
