"""Part items: media-list entries that switch the outputs to a part's scene."""

from __future__ import annotations

from types import SimpleNamespace

from solin.controllers.part_projection_controller import PartProjectionController
from solin.controllers.scene_runtime_controller import content_category_for_projection
from solin.core.media.presentation_probe import (
    MediaPresentationProbeRequest,
    ProbedMediaAvailability,
    probe_media_presentation,
)
from solin.core.playlists.part_items import create_part_item, is_part_item, part_scene_id, part_url
from solin.core.scenes.model import BusId, ContentCategory, OutputMode
from solin.core.scenes.runtime import OutputRuntimeState


def test_part_items_keep_their_target_in_the_url(tmp_path):
    scene = create_part_item("Bible reading", "scene-1")
    meeting = create_part_item("Comments")
    assert (scene["type"], scene["url"], part_scene_id(scene["url"])) == ("part", part_url("scene-1"), "scene-1")
    assert (meeting["url"], part_scene_id(meeting["url"])) == ("solin-part:participants", "")
    assert is_part_item(scene) and not is_part_item({"type": "video", "url": "/a.mp4"})
    # Not a file: available, never "missing".
    result = probe_media_presentation(MediaPresentationProbeRequest(
        source=scene["url"], media_cache_dir=tmp_path, thumbnail_path=None))
    assert result.availability is ProbedMediaAvailability.AVAILABLE
    # Projecting it takes no media scene.
    assert content_category_for_projection({"type": "part"}) is ContentCategory.IDLE


class Session:
    def __init__(self) -> None:
        self.state: dict = {"type": "idle"}
        self.session_id = 0
        self._listeners: list = []

    def subscribe(self, listener):
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    def set(self, state: dict) -> None:
        self.state, self.session_id = state, self.session_id + 1
        for listener in list(self._listeners):
            listener(state)


class Scenes:
    def __init__(self) -> None:
        self.outputs = {BusId.MEDIA_WINDOWS: OutputRuntimeState(BusId.MEDIA_WINDOWS, "lyrics", OutputMode.AUTO),
                        BusId.VIRTUAL_CAMERA: OutputRuntimeState(BusId.VIRTUAL_CAMERA, "camera", OutputMode.MANUAL)}
        self.runtime = SimpleNamespace(state=SimpleNamespace(output=lambda bus: self.outputs[bus]))
        self.document = SimpleNamespace(scene=lambda scene_id: scene_id)
        self.calls: list[tuple] = []

    def _set(self, bus, scene_id, mode):
        self.outputs[bus] = OutputRuntimeState(bus, scene_id, mode)

    def take_scene(self, bus, scene_id):
        self.calls.append(("take", bus, scene_id))
        self._set(bus, scene_id, OutputMode.MANUAL)

    def select_scene(self, bus, scene_id):
        self.calls.append(("select", bus, scene_id))
        self._set(bus, scene_id, OutputMode.AUTO)


def test_a_scene_part_takes_both_outputs_and_puts_them_back():
    session, scenes = Session(), Scenes()
    controller = PartProjectionController(session, scenes)
    session.set({"type": "part", "scene_id": "speaker"})
    assert scenes.calls == [("take", BusId.MEDIA_WINDOWS, "speaker"), ("take", BusId.VIRTUAL_CAMERA, "speaker")]
    scenes.calls.clear()
    session.set({"type": "video"})  # the next item: each output back as it was
    assert scenes.calls == [("select", BusId.MEDIA_WINDOWS, "lyrics"), ("take", BusId.VIRTUAL_CAMERA, "camera")]
    controller.close()


def test_an_output_the_operator_switched_during_the_part_stays():
    session, scenes = Session(), Scenes()
    PartProjectionController(session, scenes)
    session.set({"type": "part", "scene_id": "speaker"})
    scenes.take_scene(BusId.VIRTUAL_CAMERA, "wide")
    scenes.calls.clear()
    session.set({"type": "idle"})
    assert scenes.calls == [("select", BusId.MEDIA_WINDOWS, "lyrics")]


def test_a_participants_part_runs_the_meetings_show_and_end_part():
    session, scenes = Session(), Scenes()
    meeting = SimpleNamespace(calls=[])
    meeting.show_part = lambda: meeting.calls.append("show")
    meeting.end_part = lambda: meeting.calls.append("end")
    PartProjectionController(session, scenes, meeting)
    session.set({"type": "part", "scene_id": ""})
    session.set({"type": "part", "scene_id": ""})  # the next Part: this one ends first
    session.set({"type": "idle"})
    assert meeting.calls == ["show", "end", "show", "end"]
    assert scenes.calls == []
