"""Per-output native transitions and render-clock animation of shared scene items."""

from __future__ import annotations

import logging
from collections import defaultdict, deque
from collections.abc import Iterator
from contextlib import ExitStack
from time import monotonic
from typing import Any

from .composition import Canvas, Composition, Placement
from .runtime import Runtime


def interpolate(start: dict, end: dict, t: float) -> dict:
    def mix(a: float, b: float) -> float:
        return a + (b - a) * t

    def edges(a: dict, b: dict) -> dict:
        return {key: mix(a.get(key, 0), b.get(key, 0)) for key in ("left", "top", "right", "bottom")}

    a, b = start["crop"], end["crop"]
    crop = edges(a, b)
    if "beforeFit" in a or "beforeFit" in b:
        crop["beforeFit"] = edges(a.get("beforeFit", a), b.get("beforeFit", b))
    delta = (end["rotation"] - start["rotation"] + 180) % 360 - 180
    return (start if t < 0.5 else end) | {
        **{key: mix(start[key], end[key]) for key in ("x", "y", "width", "height")},
        "rotation": start["rotation"] + delta * t,
        "crop": crop,
    }


def _pairs(origin: Composition, destination: Composition) -> list[tuple[Placement | None, Placement | None]]:
    """Pair repeated inputs in order. Keep outgoing overlays above their original anchor."""
    available: dict[tuple, deque[Placement]] = defaultdict(deque)

    def key(placed: Placement) -> tuple:
        layer = placed.layer
        kind, source = layer["kind"], layer["sourceId"]
        if kind == "window":
            # Duplicates have independent layer IDs but can use the same active capture.
            return kind, placed.source._ptr
        if kind == "scene":
            # A rebuilt child is continuous only if its geometry and input generations match.
            before = origin.layout.children.get(source)
            after = destination.layout.children.get(source)
            if (
                before
                and after
                and tuple(before.walk()) == tuple(after.walk())
                and all(
                    origin.inputs.get(item["id"]) is destination.inputs.get(item["id"])
                    for item in before.walk()
                )
            ):
                return kind, source
        return kind, source, placed.source._ptr

    for item in origin.root.items:
        available[key(item)].append(item)
    pairs: list[tuple[Placement | None, Placement | None]] = []
    for item in destination.root.items:
        matches = available[key(item)]
        pairs.append((matches.popleft() if matches else None, item))
    anchors = {a: b for a, b in pairs if a is not None}
    index = 0
    for item in origin.root.items:
        if item in anchors:
            index = pairs.index((item, anchors[item])) + 1
        else:
            pairs.insert(index, (item, None))
            index += 1
    return pairs


class Transition:
    """Prepared off the render thread. Never chain an interrupted transition into the next one."""

    def __init__(self, runtime: Runtime, origin: Composition, destination: Composition, spec: dict):
        self.runtime = runtime
        self.origin = origin
        self.destination = destination
        self.duration = spec["duration"]
        self.started = 0.0
        self.source: Any = None
        self.moves: list[tuple[Placement, dict]] = []
        self.fades: list[tuple[Placement, Any, bool]] = []
        self.native: Any = None
        if spec["kind"] == "merge":
            try:
                with ExitStack() as stack:
                    if self._merge(stack):
                        self.lifetime = stack.pop_all()
                        return
            except Exception:  # noqa: BLE001 - a failed item effect can still dissolve
                logging.exception("Cannot prepare scene merge")
        with ExitStack() as stack:
            black = spec["kind"] == "fade_to_black"
            native = runtime.ob.Transition.create(
                "fade_to_color_transition" if black else "fade_transition",
                "solin-transition",
                {"color": 0xFF000000} if black else {},
            )
            stack.callback(native.release)
            native.set_size(*destination.root.size)
            native.set_source(origin.root.source)
            stack.callback(native.clear)
            runtime.lib.obs_source_inc_showing(native._ptr)
            stack.callback(runtime.lib.obs_source_dec_showing, native._ptr)
            self.native = self.source = native
            self.lifetime = stack.pop_all()

    def _merge(self, stack: ExitStack) -> bool:
        pairs = _pairs(self.origin, self.destination)
        if not any(a and b for a, b in pairs):
            return False
        canvas = Canvas(self.runtime, self.destination.root.size, stack)
        for a, b in pairs:
            record = a or b
            assert record
            placed = canvas.add(record.source, record.layer)
            placed.prepare_merge(b.layer if a and b else None)
            if a and b:
                self.moves.append((placed, b.layer))
            else:
                show = b is not None
                placed.set_visible(not show)
                fade = self.runtime.ob.Transition.create("fade_transition", "solin-item", {})
                stack.callback(fade.release)
                self.fades.append((placed, fade, show))
        canvas.show()
        self.source = canvas.source
        return True

    def start(self, now: float) -> None:
        self.started = now
        if self.native is not None:
            if not self.native.start(self.destination.root.source, self.duration):
                raise RuntimeError("Transition rejected")
            return
        lib = self.runtime.lib
        for placed, fade, show in self.fades:
            if not placed.clipped_out:
                item = placed.item
                lib.obs_sceneitem_set_transition(item._ptr, show, fade._ptr)
                lib.obs_sceneitem_set_transition_duration(item._ptr, show, self.duration)
                lib.obs_sceneitem_do_transition(item._ptr, show)
            placed.set_visible(show)

    def active(self) -> bool:
        progress = (monotonic() - self.started) * 1000 / self.duration
        if progress >= 1:
            return False
        # Outgoing and merge canvases have independent fractional crops during a resize.
        self.origin.refresh()
        if self.native is None:
            amount = progress * progress * (3 - 2 * progress)
            for placed, _, _ in self.fades:
                placed.refresh()
            for placed, end in self.moves:
                placed.refresh()
                placed.apply(interpolate(placed.layer, end, amount))
        return True


class Output:
    def __init__(self, scene: Composition, effect: Transition | None = None):
        self.scene = scene
        self.effect = effect

    @classmethod
    def prepare(
        cls,
        runtime: Runtime,
        previous: Output | None,
        scene: Composition,
        spec: dict | None,
        rollback: ExitStack,
    ) -> Output:
        """A scene change or a new presentation takes the destination's transition."""
        rollback.callback(scene.close)
        if not previous or not spec or spec["kind"] == "cut" or spec["duration"] <= 0:
            return cls(scene)
        origin = previous.scene
        new_picture = origin.has_content and scene.has_content and origin.presentation != scene.presentation
        if origin.layout.id == scene.layout.id and not new_picture:
            return cls(scene)
        try:
            effect = Transition(runtime, origin, scene, spec)
        except Exception:  # noqa: BLE001 - a hard cut is still possible
            logging.exception("Cannot prepare transition")
            return cls(scene)
        rollback.callback(effect.lifetime.close)
        return cls(scene, effect)

    def start(self, now: float) -> None:
        if self.effect:
            try:
                self.effect.start(now)
            except Exception:  # noqa: BLE001 - publish the destination directly
                logging.exception("Cannot start transition")
                self.effect.lifetime.close()
                self.effect = None

    def scenes(self) -> Iterator[Composition]:
        yield self.scene
        if self.effect:
            yield self.effect.origin

    def finish(self) -> None:
        if self.effect:
            effect, self.effect = self.effect, None
            effect.lifetime.close()
            effect.origin.close()

    @property
    def source(self) -> Any:
        return self.effect.source if self.effect else self.scene.root.source

    def close(self) -> None:
        self.finish()
        self.scene.close()
