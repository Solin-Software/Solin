"""Compile visible document branches into private, independently placed OBS scenes."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack
from dataclasses import dataclass
from math import cos, radians, sin
from typing import TYPE_CHECKING, Any

from solin.core.cameras.identity import device_key
from solin.core.media.image_adjustments import normalize_image
from solin.core.media.protocol import FEED_PREFIX
from solin.core.scenes.framing import Crop, Frame, Size, fitted_frame, pixel_crop
from solin.core.scenes.room import ROOM_PREFIX, ROOM_SCENE_PREFIX, RoomLayout

from . import scene_previews
from .image_filters import ImageBranch
from .runtime import CANVAS, Runtime

if TYPE_CHECKING:
    from .room_grid import RoomGrid


type Sizes = dict[str, dict[str, int]]


@dataclass(frozen=True)
class Layout:
    id: str
    layers: tuple[dict, ...]
    children: dict[str, Layout]
    raw_camera: str = ""
    image_target: str = ""

    def walk(self) -> Iterator[dict]:
        seen = set()

        def visit(layout: Layout) -> Iterator[dict]:
            if layout.id not in seen:
                seen.add(layout.id)
                yield from layout.layers
                for child in layout.children.values():
                    yield from visit(child)

        yield from visit(self)


def _full_input(key: str, kind: str, source: str, *, image_target: str = "") -> Layout:
    """Bypass authored crops, transforms and overlays for a direct local feed."""
    layer = dict(
        id=key,
        kind=kind,
        sourceId=source,
        visible=True,
        x=0,
        y=0,
        width=1,
        height=1,
        rotation=0,
        mirror=False,
        fit="contain",
        crop={},
    )
    return Layout(key, (layer,), {}, raw_camera=source if kind == "camera" else "", image_target=image_target)


class Selection:
    """Resolve only reachable layers. Full-source framing belongs to the editor alone."""

    def __init__(self, message: dict):
        document = message["document"]
        room_id = message.get("roomId", "")
        self.room = RoomLayout(room_id, tuple(message["roomSlots"])) if room_id else None
        self.participants = self.room.cameras(message) if self.room else {}
        self.grid: RoomGrid | None = None
        scenes = {scene["id"]: scene for scene in document["scenes"]}
        if len(scenes) != len(document["scenes"]) or any(
            key.startswith(ROOM_PREFIX) or key == ROOM_SCENE_PREFIX for key in scenes
        ):
            raise ValueError("Invalid scene identity")
        cache: dict[str, Layout] = {}
        visiting = set()
        self.windows: dict[str, dict] = {}
        self.window_sources: dict[str, Any] = {}

        def resolve(key: str, full: str = "") -> Layout:
            if key in visiting or key not in scenes:
                raise ValueError("Invalid scene reference")
            if not full and key in cache:
                return cache[key]
            visiting.add(key)
            layers: list[dict] = scenes[key]["layers"]
            if full:
                layers = [
                    dict(layer, x=0, y=0, width=1, height=1, rotation=0, fit="contain", crop={}, visible=True)
                    for layer in layers
                    if layer["id"] == full
                ]
                if not layers:
                    raise ValueError("Invalid preview layer")
            room_scene = key.startswith(ROOM_SCENE_PREFIX)
            visible = []
            children = {}
            for layer in layers:
                if not layer["visible"]:
                    continue
                kind, source = layer["kind"], layer["sourceId"]
                if kind == "participants":
                    if not room_scene or source != "participants":
                        raise ValueError("Invalid participant source")
                    if room_id:
                        layer = dict(layer, sourceId=room_id)
                    else:
                        # Keep framing and draft geometry editable without a session.
                        children[ROOM_PREFIX] = Layout(ROOM_PREFIX, (), {})
                        layer = dict(layer, kind="scene", sourceId=ROOM_PREFIX)
                elif kind == "scene":
                    if source.startswith(ROOM_SCENE_PREFIX) != room_scene:
                        raise ValueError("Cross-collection scene reference")
                    children[source] = resolve(source)
                elif kind not in ("camera", "content", "window") or source.startswith(ROOM_PREFIX):
                    raise ValueError("Invalid scene source")
                elif kind == "window":
                    self.windows[layer["id"]] = layer["window"]
                visible.append(layer)
            visiting.remove(key)
            layout = Layout(key, tuple(visible), children)
            if not full:
                cache[key] = layout
            return layout

        editor, live = message["sceneId"], message["liveId"]
        self.editor = resolve(editor, message["layerId"]) if editor else None
        self.live = resolve(live) if live else None
        program, prepare = message.get("programId"), message.get("prepareId")
        self.room_take = any(key and key.startswith(ROOM_SCENE_PREFIX) for key in (live, program))
        if self.room_take and (not self.room or not program or live not in ("", program)):
            raise ValueError("Room take requires a session and matching active destinations")
        self.program = resolve(program) if program else None
        self.prepare = resolve(prepare) if prepare else None
        self.preparing_cameras: set[str] = set()
        self.preparing_windows: set[str] = set()
        if self.prepare:
            for layer in self.prepare.walk():
                if layer["kind"] == "camera":
                    self.preparing_cameras.add(layer["sourceId"])
                elif layer["kind"] == "window":
                    self.preparing_windows.add(layer["id"])
        self.feeds: dict[str, Layout] = {}
        for target, key in message.get("feeds", {}).items():
            if target.startswith(scene_previews.PREFIX):
                if message.get("previewToken") and key in scenes and scene_previews.public_scene(target, key):
                    self.feeds[target] = resolve(key)
            elif self.room and key == room_id and target.startswith(FEED_PREFIX):
                self.feeds[target] = _full_input(key, "participants", room_id)
            elif key.startswith("@camera:"):
                if key != "@camera:" and not key.removeprefix("@camera:").startswith(ROOM_PREFIX):
                    draft = target in message.get("imageDrafts", {}) and target.startswith(FEED_PREFIX)
                    self.feeds[target] = _full_input(
                        key, "camera", key.removeprefix("@camera:"), image_target=target if draft else ""
                    )
            elif key in scenes and (not key.startswith(ROOM_SCENE_PREFIX) or target.startswith(FEED_PREFIX)):
                self.feeds[target] = resolve(key)
        self.transitions = {
            key: scenes[key]["transition"] or document["transition"] for key in (live, program) if key
        }
        self.layers = {
            layer["id"]: layer
            for layout in (self.live, self.program, self.editor)
            if layout
            for layer in layout.walk()
        }
        needed = self.preparing_cameras | {
            layer["sourceId"] for layer in self.layers.values() if layer["kind"] == "camera"
        }
        self.feed_cameras = {
            layout.id: {layer["sourceId"] for layer in layout.walk() if layer["kind"] == "camera"}
            for layout in self.feeds.values()
        }
        for camera_ids in self.feed_cameras.values():
            needed.update(camera_ids)
        automatic_modes = message.get("automaticModes", {})
        self.cameras: list[dict] = []
        for camera in document["cameras"]:
            if camera["kind"] == "participant" or camera["id"].startswith(ROOM_PREFIX):
                raise ValueError("Private cameras cannot be authored")
            if camera["id"] not in needed:
                continue
            capture = dict(camera, profileId=message["profileId"])
            if camera["kind"] == "local" and not camera["mode"]:
                capture["automaticMode"] = automatic_modes.get(device_key(camera["deviceId"]), {})
            self.cameras.append(capture)
        self.image_drafts = {
            target: normalize_image(message["imageDrafts"][target])
            for target, layout in self.feeds.items()
            if layout.image_target
        }
        self.message: dict = message | {"imageDrafts": self.image_drafts}
        self.camera_sources: dict[str, Any] = {}
        self.adjusted: dict[str, Any] = {}
        self.failed: dict[str, str] = {}

    def restrict_video(self, message: dict) -> None:
        """A rejected scene edit may still withdraw a slot. Never replay it on reconciliation."""
        if not self.room or not self.grid:
            return
        # A rejected edit can still carry a permanent departure. Preserve the
        # surviving bindings even when validation failed before scene allocation.
        try:
            layout = RoomLayout(message["roomId"], tuple(message["roomSlots"]))
            if not layout.can_follow(self.room) or message["profileId"] != self.message["profileId"]:
                return
            self.room = layout
            requested = layout.cameras(message)
        except (KeyError, TypeError, ValueError):
            requested = {}
        self.participants = {
            key: camera for key, camera in self.participants.items() if requested.get(key) == camera
        }
        self.message = self.message | dict(
            roomSlots=self.room.slots,
            roomVideoSlots=tuple(c["slot"] for c in self.participants.values()),
            roomVideoGenerations={str(c["slot"]): c["generation"] for c in self.participants.values()},
        )
        self.grid.restrict(self.participants)

    def input(self, layer: dict, content: Any, *, original: bool = False) -> Any:
        if layer["kind"] == "participants":
            return self.grid.source if self.grid else None
        if layer["kind"] == "window":
            return self.window_sources.get(layer["id"])
        if layer["kind"] == "content":
            return content
        key = layer["sourceId"]
        if not original and key in self.adjusted:
            return self.adjusted[key]
        return self.camera_sources.get(key)

    def missing_windows(self) -> set[str]:
        missing = set()
        for key in self.windows:
            source = self.window_sources.get(key)
            if source is None or not source.width or not source.height:
                missing.add(key)
        return missing

    def sizes(self, content: Any) -> Sizes:
        sizes = {}
        for key, layer in self.layers.items():
            kind = layer["kind"]
            if kind in ("scene", "participants"):
                width, height = CANVAS
            else:
                source = self.input(layer, content)
                if source is None:
                    continue
                width, height = source.width, source.height
            if width and height:
                sizes[key] = dict(width=width, height=height)
        return sizes


class _Viewport:
    """Clip between source pixels using the output grid of a private OBS scene."""

    def __init__(self, runtime: Runtime, parent: Any, item: Any, size: Size):
        self.size = size
        self.ob = runtime.ob
        with ExitStack() as stack:
            scene = runtime.ob.Scene.create_private("solin-crop")
            stack.callback(scene.release)
            source = scene_source(runtime, scene, size)
            self.picture = scene.add(item.source)
            stack.callback(self.picture.release)
            self.item = parent.add(source)
            stack.callback(self.item.release)
            stack.callback(self.item.remove)
            self.item.visible = False
            self.item.order_position = item.order_position
            self.lifetime = stack.pop_all()

    def clip(self, frame: Frame, size: Size) -> tuple[Crop, Size]:
        # OBS allocates only the uncropped part of a nested scene. Bound the
        # intermediate texture to the output even when a layer is zoomed in.
        width, height = self.size
        cx = min(width, max(1, round(frame.width * height)))
        cy = min(height, max(1, round(frame.height * height)))
        left, top, right, bottom = frame.crop
        sx = cx / (size[0] - left - right)
        sy = cy / (size[1] - top - bottom)
        self.picture.set_transform(self.ob.TransformInfo(pos=(-left * sx, -top * sy), scale=(sx, sy)))
        return (0, 0, width - cx, height - cy), (cx, cy)


class Placement:
    """Place one input, retaining its stacking order across crops and asynchronous resizes."""

    def __init__(self, canvas: Canvas, item: Any, layer: dict, stack: ExitStack):
        self.runtime = canvas.runtime
        self._parent = canvas.scene
        self._direct = self.item = item
        self._viewport: _Viewport | None = None
        self._pinned = False
        self.source = item.source
        self.canvas = canvas.size
        self.layer = layer
        self.size = self.source.width, self.source.height
        self._visible = True
        self.clipped_out = False
        stack.callback(self._close)
        self.apply(layer)

    def _prepare_viewport(self) -> None:
        if not self._viewport:
            self._viewport = _Viewport(self.runtime, self._parent, self._direct, self.canvas)

    def prepare_merge(self, destination: dict | None) -> None:
        """Prepare fractional crops before interpolation starts on the render thread."""
        if destination is None:
            # A fade attaches to one native item even if a resize changes which
            # source pixels would otherwise need clipping.
            if not self._viewport:
                return
            self._pinned = True
            self.apply(self.layer)
        elif "beforeFit" in self.layer["crop"] or "beforeFit" in destination["crop"]:
            self._prepare_viewport()

    def _close(self) -> None:
        self._release_capture()
        if self._viewport:
            self._viewport.lifetime.close()

    def _release_capture(self) -> None:
        if self.clipped_out:
            self.runtime.lib.obs_source_dec_showing(self.source._ptr)
            self.clipped_out = False

    def set_visible(self, visible: bool) -> None:
        """Keep transition visibility independent of an empty crop during a resize."""
        self._visible = visible
        self.item.visible = visible and not self.clipped_out

    def _draw(self, item: Any, transform: Any, crop: Crop) -> None:
        item.defer_update_begin()
        try:
            item.set_transform(transform)
            item.crop = crop
            if self.item is not item or self.clipped_out:
                item.visible = self._visible
                if self.item is not item:
                    self.item.visible = False
                    self.item = item
                self._release_capture()
        finally:
            item.defer_update_end()

    def _draw_frame(self, layer: dict, frame: Frame) -> None:
        canvas_width, unit = self.canvas
        x = canvas_width * (layer["x"] + layer["width"] / 2)
        y = unit * (layer["y"] + layer["height"] / 2)
        width, height = frame.width * unit, frame.height * unit
        left, top, right, bottom = frame.crop
        if self._pinned or any(edge != int(edge) for edge in frame.crop):
            assert self._viewport
            item = self._viewport.item
            crop, (cx, cy) = self._viewport.clip(frame, self.size)
        else:
            item = self._direct
            crop = int(left), int(top), int(right), int(bottom)
            cx, cy = self.size[0] - crop[0] - crop[2], self.size[1] - crop[1] - crop[3]

        # An explicit top-left anchor avoids integer center alignment in OBS.
        sign = -1 if layer["mirror"] else 1
        dx = sign * (frame.dx * unit - width / 2)
        dy = frame.dy * unit - height / 2
        angle = radians(layer["rotation"])
        c, s = cos(angle), sin(angle)
        transform = self.runtime.ob.TransformInfo(
            pos=(x + c * dx - s * dy, y + s * dx + c * dy),
            scale=(sign * width / cx, height / cy),
            rotation=layer["rotation"],
        )
        self._draw(item, transform, crop)

    def apply(self, layer: dict) -> None:
        fit = layer["fit"]
        w, h = self.canvas
        visual = "beforeFit" in layer["crop"] and fit != "stretch"
        if visual:
            # Prepare even for integral edges. A live resize may make them fractional.
            self._prepare_viewport()
        self._active = layer
        if visual:
            frame = fitted_frame(layer, self.size, w / h) if all(self.size) else None
            if frame is None:
                if not self.clipped_out:
                    # Hidden OBS items stop driving their input. Keep receiving
                    # size changes so a window can return to the viewport.
                    self.runtime.lib.obs_source_inc_showing(self.source._ptr)
                    self.clipped_out = True
                    self.item.visible = False
                return
            self._draw_frame(layer, frame)
            return
        ob = self.runtime.ob
        bounds = {
            "contain": ob.BoundsType.SCALE_INNER,
            "cover": ob.BoundsType.SCALE_OUTER,
            "stretch": ob.BoundsType.STRETCH,
        }
        width, height = max(1, w * layer["width"]), max(1, h * layer["height"])
        transform = ob.TransformInfo(
            pos=(w * layer["x"] + width / 2, h * layer["y"] + height / 2),
            bounds=(width, height),
            bounds_type=int(bounds[fit]),
            alignment=int(ob.Alignment.CENTER),
            bounds_alignment=int(ob.Alignment.CENTER),
            scale=(-1 if layer["mirror"] else 1, 1),
            rotation=layer["rotation"],
            crop_to_bounds=fit == "cover",
        )
        self._draw(self._direct, transform, pixel_crop(layer["crop"], self.size))

    def refresh(self) -> bool:
        size = self.source.width, self.source.height
        if size == self.size:
            return False
        self.size = size
        self.apply(self._active)
        return True


def scene_source(runtime: Runtime, scene: Any, size: Size) -> Any:
    source = scene.as_source()
    if size != CANVAS:
        # OBS loads custom dimensions by replacing all children. Do this before adding any.
        source.update(dict(custom_size=True, cx=size[0], cy=size[1]))
        runtime.lib.obs_source_load(source._ptr)
    return source


class Canvas:
    def __init__(self, runtime: Runtime, size: Size, stack: ExitStack):
        self.runtime = runtime
        self.size = size
        self.stack = stack
        self.scene = runtime.ob.Scene.create_private("solin-scene")
        stack.callback(self.scene.release)
        self.source = scene_source(runtime, self.scene, size)
        self.items: list[Placement] = []

    def add(self, source: Any, layer: dict) -> Placement:
        item = self.scene.add(source)
        self.stack.callback(item.release)
        placed = Placement(self, item, layer, self.stack)
        self.items.append(placed)
        return placed

    def show(self) -> None:
        lib = self.runtime.lib
        lib.obs_source_inc_showing(self.source._ptr)
        self.stack.callback(lib.obs_source_dec_showing, self.source._ptr)


class Composition:
    """Each target has its own item transforms but borrows the same native inputs."""

    def __init__(
        self,
        runtime: Runtime,
        size: Size,
        layout: Layout,
        selection: Selection,
        content: Any,
        presentation: int,
    ):
        self.presentation = presentation
        self.camera_ids: set[str] = set()
        self.borrowed: set[int] = set()
        self.has_content = False
        self.has_grid = False
        self.has_window = False
        self.inputs: dict[str, Any] = {}
        for layer in layout.walk():
            kind = layer["kind"]
            if kind == "scene":
                continue
            source = self.inputs[layer["id"]] = selection.input(
                layer, content, original=bool(layout.image_target)
            )
            if kind in ("camera", "window") and source is not None:
                self.borrowed.add(id(source))
            if kind == "camera":
                self.camera_ids.add(layer["sourceId"])
                if source is not None:
                    self.borrowed.add(id(selection.camera_sources[layer["sourceId"]]))
            elif kind == "window":
                self.has_window = True
            elif kind == "participants" and selection.grid:
                self.has_grid = True
            elif kind == "content":
                self.has_content = True
        self.has_camera = self.has_grid or bool(self.camera_ids)
        self.has_capture = self.has_camera or bool(self.borrowed)
        self.content = content if self.has_content else None
        self.static_frame = object()
        self.layout = layout
        self.dynamic: list[Placement] = []
        self.nested: dict[str, Canvas] = {}
        self.image_preview: ImageBranch | None = None
        with ExitStack() as stack:

            def build(plan: Layout, extent: Size) -> Canvas:
                canvas = Canvas(runtime, extent, stack)
                for layer in plan.layers:
                    if layer["kind"] == "scene":
                        key = layer["sourceId"]
                        if key not in self.nested:
                            self.nested[key] = build(plan.children[key], CANVAS)
                        canvas.add(self.nested[key].source, layer)
                    elif (source := self.inputs[layer["id"]]) is not None:
                        if plan.image_target:
                            settings = selection.image_drafts[plan.image_target]
                            self.image_preview = ImageBranch.create(runtime, source, settings, draft=True)
                            if self.image_preview:
                                stack.callback(self.image_preview.close)
                                source = self.image_preview.source
                        self.dynamic.append(canvas.add(source, layer))
                return canvas

            self.root = build(layout, size)
            self.root.show()
            self.lifetime = stack.pop_all()

        self.draft_id = ""

    @property
    def ready(self) -> bool:
        if not self.dynamic:
            return not (self.layout.raw_camera or self.has_window)
        return any(all(item.size) for item in self.dynamic)

    def matches(self, layout: Layout, selection: Selection, content: Any) -> bool:
        if self.layout.image_target != layout.image_target:
            return False
        if self.layout.id != layout.id or tuple(self.layout.walk()) != tuple(layout.walk()):
            return False
        for layer in layout.walk():
            if layer["kind"] == "scene":
                continue
            if self.inputs[layer["id"]] is not selection.input(
                layer, content, original=bool(layout.image_target)
            ):
                return False
        return True

    def draft(self, layer: dict) -> None:
        key = layer.get("id", "")
        for placed in self.root.items:
            if placed.layer["id"] == key:
                placed.apply(layer)
            elif placed.layer["id"] == self.draft_id:
                placed.apply(placed.layer)
        if key or self.draft_id:
            self.static_frame = object()
        self.draft_id = key

    def refresh(self) -> bool:
        changed = False
        for placed in self.dynamic:
            changed |= placed.refresh()
        return changed

    def close(self) -> None:
        self.lifetime.close()
