"""One private OBS grid shared by every local and audience composition."""

from contextlib import ExitStack
from dataclasses import dataclass
from math import sqrt
from typing import Any

from solin.core.scenes.room import RoomLayout

from .cameras import Captures
from .composition import Canvas, Placement
from .content import still_source
from .runtime import CANVAS, Runtime


def _silhouette(runtime: Runtime) -> Any:
    """Rasterize an opaque slate tile with a centered head and rounded shoulders once."""
    width, height = 960, 540
    slate = bytes((58, 45, 35, 255))
    neutral = bytes((236, 228, 219, 255))
    pixels = bytearray(slate) * (width * height)
    # Horizontal spans avoid any image toolkit or font dependency in the sidecar.
    scale = 6
    for row in range(48 * scale):
        y = (row + 0.5) / scale
        if 4 <= y < 24:
            radius = sqrt(100 - (y - 14) ** 2)
        elif 28 <= y < 34:
            radius = 10 + sqrt(36 - (y - 34) ** 2)
        elif 34 <= y < 44:
            radius = 16 * sqrt(1 - ((y - 34) / 10) ** 2)
        else:
            continue
        half = round(radius * scale)
        center = ((height // 2 - 24 * scale + row) * width + width // 2) * 4
        pixels[center - half * 4 : center + half * 4] = neutral * (2 * half)
    return still_source(runtime, "solin-participant", pixels, width * 4, width, height)


@dataclass(slots=True)
class _Video:
    camera: dict
    source: Any
    placement: Placement
    lifetime: ExitStack
    visible: bool = False


class RoomGrid:
    """Keep slot positions and the native grid stable until the session ends."""

    def __init__(self, runtime: Runtime, room: RoomLayout, captures: Captures):
        self._runtime = runtime
        self._captures = captures
        self._videos: dict[str, _Video] = {}
        self._changed = False
        with ExitStack() as stack:
            icon = _silhouette(runtime)
            stack.callback(icon.release)
            self._canvas = Canvas(runtime, CANVAS, stack)
            self.slots = {layer["sourceId"]: self._canvas.add(icon, layer) for layer in room.layers()}
            self.source = self._canvas.source
            self._lifetime = stack.pop_all()

    def borrowed(self) -> set[int]:
        return {id(video.source) for video in self._videos.values()}

    def _detach(self, keys: list[str]) -> None:
        if not keys:
            return
        retired = []
        with self._runtime.graphics():
            for key in keys:
                video = self._videos.pop(key)
                self._changed |= video.visible
                self.slots[key].item.visible = True
                video.lifetime.close()
                retired.append(video.camera)
        # Never join decoder threads while holding the graphics lock.
        self._captures.release_participants(retired)

    def restrict(self, cameras: dict[str, dict]) -> None:
        # A new generation can arrive without the intervening camera-off command.
        self._detach([key for key, video in self._videos.items() if cameras.get(key) != video.camera])

    def configure(self, cameras: dict[str, dict]) -> None:
        self.restrict(cameras)
        for key, camera in cameras.items():
            if key in self._videos:
                continue
            try:
                source = self._captures.get(camera)
            except RuntimeError:
                # Keep the icon. A later configuration or reconciliation retries this input.
                continue
            with self._runtime.graphics(), ExitStack() as stack:
                lib = self._runtime.lib
                lib.obs_source_inc_showing(source._ptr)
                stack.callback(lib.obs_source_dec_showing, source._ptr)
                item = self._canvas.scene.add(source)
                stack.callback(item.release)
                stack.callback(item.remove)
                item.visible = False
                placement = Placement(self._runtime, item, self.slots[key].layer, CANVAS, stack)
                self._videos[key] = _Video(camera, source, placement, stack.pop_all())

    def reflow(self, room: RoomLayout) -> None:
        """Reframe surviving inputs together at publish time under the graphics lock."""
        if len(room.slots) == len(self.slots):
            return
        layers = {layer["sourceId"]: layer for layer in room.layers()}
        for key in self.slots.keys() - layers.keys():
            self.slots.pop(key).item.visible = False
        for key, layer in layers.items():
            tile = self.slots[key]
            tile.layer = layer
            tile.apply(layer)
            if video := self._videos.get(key):
                video.placement.apply(layer)
        self._changed = True

    def refresh(self) -> bool:
        """Only toggle visibility on frame health edges, under OBS graphics."""
        changed, self._changed = self._changed, False
        for key, video in self._videos.items():
            video.placement.refresh()
            visible = (
                all(video.placement.size)
                and self._captures.decoded(video.camera)
                and not self._captures.issue(video.camera)
            )
            if visible != video.visible:
                video.placement.item.visible = visible
                self.slots[key].item.visible = not visible
                video.visible = visible
                changed = True
        return changed

    def close(self) -> None:
        self._detach(list(self._videos))
        self._lifetime.close()
