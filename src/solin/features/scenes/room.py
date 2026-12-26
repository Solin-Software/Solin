"""One private preparation and its optional exclusive take."""

from dataclasses import dataclass, field
from typing import Literal

from solin.core.scenes.room import ROOM_SCENE_PREFIX, RoomLayout


@dataclass(slots=True)
class RoomPreview:
    layout: RoomLayout
    ready: bool = False
    video_generations: dict[int, int] = field(default_factory=dict)
    _generation: int = field(default=0, init=False)
    phase: Literal["preview", "taking", "live", "returning"] = "preview"

    @property
    def locked(self) -> bool:
        return self.phase != "preview"

    @property
    def live(self) -> bool:
        return self.phase in ("live", "returning")

    @property
    def controls_outputs(self) -> bool:
        return self.phase in ("taking", "live")

    def set_video(self, slot: int, receiving: bool) -> bool:
        """A rapid off/on must retire stale frames even if the channel coalesces both edits."""
        if slot not in self.layout.slots or receiving == (slot in self.video_generations):
            return False
        if receiving:
            self._generation += 1
            self.video_generations[slot] = self._generation
        else:
            del self.video_generations[slot]
        return True

    @property
    def video_slots(self) -> tuple[int, ...]:
        return tuple(slot for slot in self.layout.slots if slot in self.video_generations)


def room_layer(layer: dict) -> dict:
    """Namespace references only at the boundary to shared rendering and PTZ."""
    result = layer | {"id": ROOM_SCENE_PREFIX + layer["id"]}
    if layer.get("kind") == "scene":
        result["sourceId"] = ROOM_SCENE_PREFIX + layer["sourceId"]
    return result


def combined_document(app: dict, room: dict) -> dict:
    """Combine only committed scenes. Keep routing, collections and history private."""
    if not room:
        return app
    scenes = [
        scene
        | dict(
            id=ROOM_SCENE_PREFIX + scene["id"],
            layers=[room_layer(layer) for layer in scene["layers"]],
            transition=scene["transition"] or room["transition"],
        )
        for scene in room["scenes"]
    ]
    return app | {"scenes": [*app["scenes"], *scenes]}
