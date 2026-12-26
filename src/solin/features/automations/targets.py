"""Dispatch incoming controls to the active profile on its owning thread."""

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, cast

from PySide6.QtCore import QObject, Signal, Slot

from . import actions

if TYPE_CHECKING:
    from ..monitors.presenter import Monitors
    from ..scenes.presenter import Scenes
    from ..timer.service import Timers
    from .commands import MediaCommands

log = logging.getLogger(__name__)


class ControlTargets(QObject):
    changed = Signal()

    def __init__(
        self,
        parent: QObject,
        *,
        media: "MediaCommands",
        timer: "Timers",
        scenes: "Scenes",
        monitors: "Monitors",
        timer_start_allowed: Callable[[], bool] | None = None,
    ) -> None:
        super().__init__(parent)
        self._media = media
        self._timer = timer
        self._scenes = scenes
        self._monitors = monitors
        self._timer_start_allowed = timer_start_allowed
        self._frozen = False
        self._collection_id = ""
        self._scene_titles: tuple[tuple[str, str], ...] = ()
        scenes.documentChanged.connect(self._refresh_scenes)
        self._refresh_scenes()

    @Slot()
    def _refresh_scenes(self) -> None:
        document = cast(dict, self._scenes.document)
        collection_id = document.get("collectionId", "")
        titles = tuple((scene["id"], scene["name"]) for scene in document.get("scenes", ()))
        if (collection_id, titles) != (self._collection_id, self._scene_titles):
            self._collection_id, self._scene_titles = collection_id, titles
            self.changed.emit()

    @Slot(result=list)
    def scenes(self) -> list[dict[str, str]]:
        return [
            {
                "id": actions.scene_take_action(output, self._collection_id, key),
                "output": output,
                "title": title,
            }
            for output in actions.SCENE_OUTPUTS
            for key, title in self._scene_titles
        ]

    @Slot(str, result=bool)
    def available(self, action: str) -> bool:
        """Report binding availability independently of transient command admission."""
        ref = actions.parse_control_action(action)
        if ref is None:
            return False
        if ref.kind != actions.SCENE_TAKE:
            return True
        return (
            bool(ref.collection_id)
            and ref.collection_id == self._collection_id
            and any(ref.scene_id == key for key, _ in self._scene_titles)
        )

    def freeze(self, frozen: bool) -> None:
        self._frozen = frozen

    @Slot(str, result=bool)
    def execute(self, action: str) -> bool:
        if self._frozen or (ref := actions.parse_control_action(action)) is None:
            return False
        try:
            match ref.kind:
                case kind if kind.startswith("media."):
                    return self._media.execute(kind.removeprefix("media."))
                case actions.PROJECTION_SCREENS_TOGGLE:
                    return self._monitors.toggle_projection_screens()
                case actions.TIMER_START_NEXT:
                    allowed = self._timer_start_allowed
                    return (allowed is None or allowed()) and self._timer.start_next()
                case actions.TIMER_STOP:
                    return self._timer.stop_current()
                case actions.SCENE_TAKE | actions.SCENE_NEXT | actions.SCENE_PREVIOUS:
                    return self._take(ref)
            return False
        except Exception:  # noqa: BLE001 - keep dispatch failures at the input boundary
            log.exception("Control action failed: %s", action)
            return False

    def _take(self, ref: actions.ControlActionRef) -> bool:
        scenes = self._scenes
        if not scenes.accepts_commands:
            return False
        document = cast(dict, scenes.document)
        if ref.kind == actions.SCENE_TAKE:
            return (
                bool(ref.collection_id)
                and ref.collection_id == document.get("collectionId")
                and scenes.take(ref.output, ref.scene_id)
            )
        keys = [scene["id"] for scene in document["scenes"]]
        if not keys:
            return False
        current = scenes.desiredProgram if ref.output == "program" else scenes.desiredProjection
        step = 1 if ref.kind == actions.SCENE_NEXT else -1
        index = (keys.index(current) + step) % len(keys) if current in keys else (0 if step > 0 else -1)
        return scenes.take(ref.output, keys[index])
