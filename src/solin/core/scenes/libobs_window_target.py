"""Route and bind failure contract shared by libobs window transports."""

from __future__ import annotations

from enum import StrEnum
from typing import NamedTuple

from solin.core.scenes.engine import WindowOutputBus, require_window_target_id
from solin.core.scenes.model import BusId


class WindowTargetError(RuntimeError):
    """Report failed targets and identify those left without a live binding."""

    def __init__(
        self,
        target_ids: tuple[str | None, ...],
        *,
        unbound_target_ids: tuple[str | None, ...] = (),
    ) -> None:
        self.target_ids: tuple[str, ...] = tuple(dict.fromkeys(
            target_id for target_id in target_ids if target_id is not None
        ))
        self.unbound_target_ids: tuple[str, ...] = tuple(dict.fromkeys(
            target_id for target_id in unbound_target_ids if target_id is not None
        ))
        message = "Could not bind or resize window targets"
        if self.target_ids:
            message += ": " + ", ".join(self.target_ids)
        super().__init__(message)


class WindowRenderRoute(StrEnum):
    PROGRAM = "program"
    PROJECTION = "projection"
    SCENE = "scene"
    PREVIEW = WindowOutputBus.PREVIEW.value


WindowRenderSelection = tuple[WindowRenderRoute, str]


class PreviewWindowBinding(NamedTuple):
    """A live preview registration and its applied logical viewport."""

    binding_id: int
    width: int
    height: int
    device_pixel_ratio: float


class WindowViewport(NamedTuple):
    width: int
    height: int
    device_pixel_ratio: float

    @classmethod
    def from_target(cls, target: dict, default_size: tuple[int, int]) -> WindowViewport:
        return cls(
            max(1, int(target.get("width", default_size[0]))),
            max(1, int(target.get("height", default_size[1]))),
            float(target.get("device_pixel_ratio", 1.0) or 1.0),
        )

    @property
    def pixel_size(self) -> tuple[int, int]:
        return (
            max(1, round(self.width * self.device_pixel_ratio)),
            max(1, round(self.height * self.device_pixel_ratio)),
        )

    def preview_binding(self, binding_id: int) -> PreviewWindowBinding:
        return PreviewWindowBinding(binding_id, self.width, self.height, self.device_pixel_ratio)


def window_target_id(target: dict) -> str | None:
    try:
        return require_window_target_id(target.get("target_id"))
    except ValueError:
        return None


def window_render_route(target: dict) -> WindowRenderSelection:
    scene_id = str(target.get("scene_id") or "")
    bus_id = target.get("bus_id")
    if bus_id == WindowOutputBus.PREVIEW.value:
        if scene_id:
            raise ValueError("The player preview has a fixed source")
        return WindowRenderRoute.PREVIEW, ""
    if scene_id:
        return WindowRenderRoute.SCENE, scene_id
    if bus_id == BusId.MEDIA_WINDOWS.value:
        return WindowRenderRoute.PROJECTION, ""
    if bus_id == BusId.VIRTUAL_CAMERA.value:
        return WindowRenderRoute.PROGRAM, ""
    raise ValueError("Window target requires a render bus or scene")
