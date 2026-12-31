"""GPU image correction over borrowed video sources."""

import logging
from contextlib import ExitStack
from typing import TYPE_CHECKING, Any, Self

from ..image_adjustments import normalize_image

if TYPE_CHECKING:
    from .runtime import Runtime

COLOR = "color_filter_v2"
SHARPEN = "sharpness_filter_v2"
PASSTHROUGH = "cut_transition"


def _effects(image: dict) -> dict[str, dict]:
    if not image["enabled"]:
        return {}
    color = {key: image[key] / 100 for key in ("brightness", "contrast", "gamma", "saturation")}
    color["hue_shift"] = float(image["hue"])
    effects = {}
    if any(color.values()):
        effects[COLOR] = color
    if image["sharpness"]:
        effects[SHARPEN] = {"sharpness": image["sharpness"] / 100}
    return effects


class ImageBranch:
    """A single-input OBS cut follows native dimensions, even before the first frame.

    Its filters run before layer transforms and never modify the capture or
    its frame observer. A draft owns its own chain for its entire interaction.
    """

    def __init__(self, runtime: "Runtime", source: Any, effects: dict, *, draft: bool = False):
        self._filters: dict[str, Any] = {}
        with ExitStack() as stack:
            self.source = runtime.ob.Source.create_private(PASSTHROUGH, "solin-image", {})
            stack.callback(self.source.release)
            if runtime.lib.obs_obj_invalid(self.source._ptr):
                raise RuntimeError("Invalid image source")
            runtime.lib.obs_transition_set(self.source._ptr, source._ptr)
            for kind in (COLOR, SHARPEN):
                if not draft and kind not in effects:
                    continue
                effect = runtime.ob.Source.create_private(kind, kind, effects.get(kind, {}))
                stack.callback(effect.release)
                # libobs can return a live wrapper even when the shader failed to load.
                if runtime.lib.obs_obj_invalid(effect._ptr):
                    raise RuntimeError("Invalid image filter")
                effect.enabled = kind in effects
                self.source.add_filter(effect)
                stack.callback(self.source.remove_filter, effect)
                self._filters[kind] = effect
            self._effects = effects
            self._lifetime = stack.pop_all()

    @classmethod
    def create(cls, runtime: "Runtime", source: Any, image: dict, *, draft: bool) -> Self | None:
        effects = _effects(image)
        if not runtime.image_adjustments_available or (not draft and not effects):
            return None
        try:
            return cls(runtime, source, effects, draft=draft)
        except RuntimeError:
            # Optional modules must not prevent the camera from reaching an output.
            runtime.image_adjustments_available = False
            logging.warning("Image filters unavailable, using original camera video")
            return None

    def update(self, image: dict) -> None:
        effects = _effects(image)
        for kind, effect in self._filters.items():
            if effects.get(kind) == self._effects.get(kind):
                continue
            if kind in effects:
                effect.update(effects[kind])
            effect.enabled = kind in effects
        self._effects = effects

    def close(self) -> None:
        self._lifetime.close()


class ImageSources:
    """Share committed chains across outputs until the last transition retires."""

    def __init__(self, runtime: "Runtime"):
        self._runtime = runtime
        self._active: dict[tuple, ImageBranch] = {}

    def adjusted(self, source: Any, settings: dict) -> Any:
        image = normalize_image(settings)
        key = (id(source), *image.values())
        if key not in self._active:
            branch = ImageBranch.create(self._runtime, source, image, draft=False)
            if not branch:
                return source
            self._active[key] = branch
        return self._active[key].source

    def retain(self, borrowed: set[int]) -> None:
        for key, branch in list(self._active.items()):
            if id(branch.source) not in borrowed:
                del self._active[key]
                branch.close()
