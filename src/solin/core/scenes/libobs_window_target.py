"""Route and bind failure contract shared by libobs window transports."""

from __future__ import annotations

from enum import StrEnum

from solin.core.scenes.engine import WindowOutputBus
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


def window_target_id(target: dict) -> str | None:
    target_id = target.get("target_id")
    return target_id if isinstance(target_id, str) and target_id else None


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
