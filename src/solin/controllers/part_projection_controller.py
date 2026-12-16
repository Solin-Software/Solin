"""Projecting a Part item switches the outputs to the part's scene, and back afterwards.

A Part shows either a chosen scene, taken on the projection and the virtual camera, or the
Solin-hosted meeting's next participants (the meeting's Show part / End part, which pick
the scene with one or two participant boxes and drop the participants' tags at the end).
Projecting anything else, or stopping, ends the part.
"""

from __future__ import annotations

import logging
from typing import Any

from PySide6.QtCore import QObject

from solin.core.scenes.model import DELIVERY_BUSES, BusId, OutputMode

log = logging.getLogger(__name__)


class PartProjectionController(QObject):
    def __init__(self, session: Any, scene_runtime: Any, meeting: Any = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._session = session
        self._scenes = scene_runtime
        self._meeting = meeting
        self._active_session: int | None = None
        self._scene_id = ""  # the scene this part took ("" for the meeting's participants)
        self._before: dict[BusId, tuple[str, OutputMode]] = {}
        self._unsubscribe = session.subscribe(lambda *_: self._on_projection())

    def close(self) -> None:
        self._unsubscribe()

    def _on_projection(self) -> None:
        state = self._session.state or {}
        session_id = self._session.session_id
        if state.get("type") == "part":
            if session_id == self._active_session:
                return
            if self._active_session is not None:
                self._end()
            self._start(str(state.get("scene_id") or ""), session_id)
        elif self._active_session is not None:
            self._end()

    def _start(self, scene_id: str, session_id: int) -> None:
        self._active_session, self._scene_id = session_id, scene_id
        if not scene_id:
            if self._meeting is not None:
                self._meeting.show_part()
            return
        try:
            self._scenes.document.scene(scene_id)
        except StopIteration:
            log.warning("the part's scene no longer exists")
            return
        state = self._scenes.runtime.state
        self._before = {bus: (state.output(bus).base_scene_id, state.output(bus).mode) for bus in DELIVERY_BUSES}
        for bus in DELIVERY_BUSES:
            try:
                self._scenes.take_scene(bus, scene_id)
            except Exception:  # noqa: BLE001 - an output that cannot switch keeps its scene
                log.warning("could not take the part's scene on %s", bus.value, exc_info=True)

    def _end(self) -> None:
        scene_id, before = self._scene_id, self._before
        self._active_session, self._scene_id, self._before = None, "", {}
        if not scene_id:
            if self._meeting is not None:
                self._meeting.end_part()
            return
        state = self._scenes.runtime.state
        for bus, (previous, mode) in before.items():
            # Only outputs still on the part's scene: a scene the operator took meanwhile stays.
            if state.output(bus).base_scene_id != scene_id:
                continue
            try:
                self._scenes.document.scene(previous)
                if mode is OutputMode.AUTO:
                    self._scenes.select_scene(bus, previous)
                else:
                    self._scenes.take_scene(bus, previous)
            except Exception:  # noqa: BLE001 - the earlier scene was deleted meanwhile
                log.warning("could not put back the scene on %s", bus.value, exc_info=True)
