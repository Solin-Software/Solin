"""HostedMeetingService relays the bridge's video slot events to the scene engine."""

from __future__ import annotations

import json
import secrets
from concurrent.futures import Future
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QCoreApplication

from solin.core.foundation.settings_store import SettingsStore
from solin.core.hosted_meeting.service import HostedMeetingService
from solin.core.hosted_meeting.settings import SERVER_OVERRIDE, HostedMeetingSettingsStore


class FakeEngine:
    def __init__(self) -> None:
        self.calls: list[tuple[int, bool]] = []

    def set_participant_video(self, slot, active, *, request_id, deadline_ms):
        self.calls.append((slot, active))
        future: Future = Future()
        future.set_result(SimpleNamespace(applied=True))
        return future

    def stop_meeting_output(self, *, request_id, deadline_ms):
        future: Future = Future()
        future.set_result(SimpleNamespace(applied=True))
        return future


@pytest.fixture
def service(tmp_path, monkeypatch):
    settings = SettingsStore.for_namespace("SolinTests", f"hosted-meeting-video-{secrets.token_hex(4)}")
    engine = FakeEngine()
    store = HostedMeetingSettingsStore(settings)
    monkeypatch.setenv(SERVER_OVERRIDE, "")
    service = HostedMeetingService(store, tmp_path,
                                   scene_runtime=SimpleNamespace(scene_engine=engine))
    service.engine = engine  # type: ignore[attr-defined]
    yield service
    for key in settings.all_keys():
        settings.set_value(key, None)


def line(**event) -> str:
    return json.dumps(event)


def test_video_events_reach_the_engine_and_the_console(service):
    engine = service.engine
    service._on_receiver_line("2026/10/24 stream abc from \"Ana\" started")  # a log line, ignored
    service._on_receiver_line(line(event="stream", id="a", user="Ana", state="started"))
    service._on_receiver_line(line(event="video", slot=1, id="a", user="Ana", state="started"))
    service._on_receiver_line(line(event="video", slot=2, id="b", user="Bruno", state="started"))
    QCoreApplication.processEvents()
    assert engine.calls == [(1, True), (2, True)]
    assert service.info["participantVideo"] == {"1": "Ana", "2": "Bruno"}

    service._on_receiver_line(line(event="video", slot=1, id="a", user="Ana", state="stopped"))
    QCoreApplication.processEvents()
    assert engine.calls[-1] == (1, False)
    assert service.info["participantVideo"] == {"2": "Bruno"}


@pytest.mark.parametrize("bad", [
    line(event="video", slot=3, id="x", user="X", state="started"),
    line(event="video", slot=True, id="x", user="X", state="started"),
    line(event="video", slot=1, id="x", user="X", state="paused"),
    "{not json",
])
def test_malformed_video_events_are_ignored(service, bad):
    service._on_receiver_line(bad)
    QCoreApplication.processEvents()
    assert service.engine.calls == []
    assert service.info["participantVideo"] == {}


def test_stopping_the_output_clears_every_held_slot(service):
    service._on_receiver_line(line(event="video", slot=2, id="b", user="Bruno", state="started"))
    QCoreApplication.processEvents()
    service._stop_output()
    assert service.engine.calls == [(2, True), (2, False)]
    assert service.info["participantVideo"] == {}


def test_scenes_on_air_put_part_holders_on_stage(tmp_path, monkeypatch):
    from PySide6.QtCore import QObject, Signal

    from solin.core.scenes.model import BusId

    class Scenes(QObject):
        applied_scenes_changed = Signal(object)
        document_changed = Signal(object)

    class Runtime:
        running = True

        def __init__(self) -> None:
            self.commands: list[tuple] = []

        def command(self, name, *args):
            self.commands.append((name, *args))
            future: Future = Future()
            future.set_result(None)
            return future

    settings = SettingsStore.for_namespace("SolinTests", f"hosted-meeting-stage-{secrets.token_hex(4)}")
    monkeypatch.setenv(SERVER_OVERRIDE, "")
    scenes = Scenes()
    scenes.document = object()  # type: ignore[attr-defined]
    scenes.applied_scenes = ((BusId.VIRTUAL_CAMERA, "part"),)  # type: ignore[attr-defined]
    monkeypatch.setattr("solin.core.hosted_meeting.service.slots_on_air",
                        lambda document, applied: frozenset({2}) if applied else frozenset())
    service = HostedMeetingService(HostedMeetingSettingsStore(settings), tmp_path, scene_runtime=scenes)
    try:
        runtime = Runtime()
        service._runtime = runtime  # type: ignore[assignment]
        scenes.applied_scenes_changed.emit(scenes.applied_scenes)
        assert runtime.commands == [("set_stage_slots", [2])]
        scenes.applied_scenes = ()  # type: ignore[attr-defined]
        scenes.applied_scenes_changed.emit(())
        assert runtime.commands[-1] == ("set_stage_slots", [])
    finally:
        service._runtime = None
        for key in settings.all_keys():
            settings.set_value(key, None)


def test_end_part_puts_back_what_each_output_showed(tmp_path, monkeypatch):
    from PySide6.QtCore import QObject, Signal

    from solin.core.scenes.model import BusId, OutputMode
    from solin.core.scenes.runtime import OutputRuntimeState

    def state(projection: tuple[str, OutputMode], program: tuple[str, OutputMode]):
        outputs = {BusId.MEDIA_WINDOWS: OutputRuntimeState(BusId.MEDIA_WINDOWS, *projection),
                   BusId.VIRTUAL_CAMERA: OutputRuntimeState(BusId.VIRTUAL_CAMERA, *program)}
        return SimpleNamespace(output=outputs.__getitem__)

    class Scenes(QObject):
        applied_scenes_changed = Signal(object)
        document_changed = Signal(object)
        runtime_changed = Signal(object)

        def __init__(self) -> None:
            super().__init__()
            self.document = object()
            self.applied_scenes = ()
            self.runtime = SimpleNamespace(state=None)
            self.calls: list[tuple] = []

        def select_scene(self, bus, scene_id):
            self.calls.append(("select", bus, scene_id))

        def take_scene(self, bus, scene_id):
            self.calls.append(("take", bus, scene_id))

    monkeypatch.setattr("solin.core.hosted_meeting.service.slots_on_air",
                        lambda document, applied: frozenset({1}) if any(s == "part" for _, s in applied) else frozenset())
    settings = SettingsStore.for_namespace("SolinTests", f"hosted-meeting-endpart-{secrets.token_hex(4)}")
    monkeypatch.setenv(SERVER_OVERRIDE, "")
    scenes = Scenes()
    service = HostedMeetingService(HostedMeetingSettingsStore(settings), tmp_path, scene_runtime=scenes)
    try:
        # The projection followed media automatically and the program was on a camera; then
        # both were switched to the participants' scene.
        scenes.runtime_changed.emit(state(("lyrics", OutputMode.AUTO), ("camera", OutputMode.MANUAL)))
        scenes.runtime.state = state(("part", OutputMode.MANUAL), ("part", OutputMode.MANUAL))
        scenes.runtime_changed.emit(scenes.runtime.state)
        service._on_snapshot({"partsEnded": 0})
        service._on_snapshot({"partsEnded": 1})
        QCoreApplication.processEvents()
        assert scenes.calls == [("select", BusId.MEDIA_WINDOWS, "lyrics"), ("take", BusId.VIRTUAL_CAMERA, "camera")]

        # Solin just started on a camera scene, and the first switch is to the participants.
        scenes.calls.clear()
        scenes.runtime.state = state(("camera", OutputMode.MANUAL), ("camera", OutputMode.MANUAL))
        fresh = HostedMeetingService(HostedMeetingSettingsStore(settings), tmp_path, scene_runtime=scenes)
        scenes.runtime.state = state(("camera", OutputMode.MANUAL), ("part", OutputMode.MANUAL))
        fresh._on_snapshot({"partsEnded": 1})
        QCoreApplication.processEvents()
        assert ("take", BusId.VIRTUAL_CAMERA, "camera") in scenes.calls
    finally:
        for key in settings.all_keys():
            settings.set_value(key, None)


def test_show_part_takes_the_matching_scene_on_both_outputs(tmp_path, monkeypatch):
    from PySide6.QtCore import QObject, Signal

    from solin.core.scenes.model import BusId

    class Scenes(QObject):
        applied_scenes_changed = Signal(object)
        document_changed = Signal(object)

        def __init__(self) -> None:
            super().__init__()
            self.document = object()
            self.applied_scenes = ()
            self.calls: list[tuple] = []

        def take_scene(self, bus, scene_id):
            self.calls.append((bus, scene_id))

    class Runtime:
        running = True

        def __init__(self) -> None:
            self.commands: list[tuple] = []

        def command(self, name, *args):
            self.commands.append((name, *args))
            future: Future = Future()
            future.set_result(None)
            return future

    monkeypatch.setattr("solin.core.hosted_meeting.service.part_scene",
                        lambda document, slots: ("solo", frozenset({1})) if len(slots) == 1 else None)
    settings = SettingsStore.for_namespace("SolinTests", f"hosted-meeting-showpart-{secrets.token_hex(4)}")
    monkeypatch.setenv(SERVER_OVERRIDE, "")
    scenes = Scenes()
    service = HostedMeetingService(HostedMeetingSettingsStore(settings), tmp_path, scene_runtime=scenes)
    runtime = Runtime()
    service._runtime = runtime  # type: ignore[assignment]
    try:
        # Bia alone, in slot 2; the one-person scene shows slot 1: she moves, the scene goes up.
        service._on_snapshot({"partsShown": 1, "next": [{"device": "d2", "nextSlot": 2}]})
        QCoreApplication.processEvents()
        assert ("move_next", "d2", 1) in runtime.commands
        assert scenes.calls == [(BusId.MEDIA_WINDOWS, "solo"), (BusId.VIRTUAL_CAMERA, "solo")]
        # Two next and no two-person scene: a warning, and nothing taken.
        service._on_snapshot({"partsShown": 2, "next": [{"device": "d1", "nextSlot": 1},
                                                        {"device": "d2", "nextSlot": 2}]})
        QCoreApplication.processEvents()
        assert len(scenes.calls) == 2
        assert any("participants' boxes" in w for w in service.info["warnings"])
    finally:
        service._runtime = None
        for key in settings.all_keys():
            settings.set_value(key, None)
