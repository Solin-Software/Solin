from __future__ import annotations

import asyncio
from concurrent.futures import Future
from dataclasses import replace
from pathlib import Path
import time
from uuid import uuid4

import pytest
from PySide6.QtCore import QObject, Signal

from solin.controllers.remote_scenes_adapter import RemoteScenesAdapter, RemoteScenesDependencies
from solin.controllers.scene_runtime_controller import SceneRuntimeController
from solin.core.foundation.runtime_paths import ProfilePaths
from solin.core.projection.application import ProjectionSession
from solin.core.remote_control.features import MediaRemoteFeatureFlags
from solin.core.remote_control.media.contracts import CommandErrorCode
from solin.core.remote_control.media.scenes import parse_scene_command
from solin.core.scenes.model import BusId
from solin.core.scenes.presets import SceneSeedNames
from solin.core.scenes.recording import (
    ProgramRecordingState,
    ProgramRecordingStatus,
    SceneRecordingConfig,
)
from tests._qt import wait_until


class _Recorder(QObject):
    state_changed = Signal(object)

    supported = True

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self.state = ProgramRecordingState()

    def transition(self, state: ProgramRecordingState) -> None:
        self.state = state
        self.state_changed.emit(state)

    def start(self) -> Future:
        self.transition(
            ProgramRecordingState(
                status=ProgramRecordingStatus.STARTING,
                output_path=Path("private") / "capture.mp4",
                active_config=SceneRecordingConfig(),
            )
        )
        return Future()

    def stop(self) -> Future:
        if self.state.waiting_for_microphone_access:
            self.transition(ProgramRecordingState())
            completed = Future()
            completed.set_result(None)
            return completed
        self.transition(replace(self.state, status=ProgramRecordingStatus.STOPPING))
        return Future()


@pytest.fixture
def scene_remote(qt_object_owner, scene_workspace_factory, tmp_path, monkeypatch, request):
    paths = ProfilePaths.from_roots(
        data_dir=tmp_path / "data", cache_dir=tmp_path / "cache", profile_id="scene-remote"
    )
    paths.ensure_dirs()
    workspace = scene_workspace_factory(
        paths,
        seed_names=SceneSeedNames(
            content_source="Content",
            default_camera_source="Camera",
            no_signal_source="Background",
            content_scene="Presentation",
            camera_scene="Camera",
            content_camera_pip_scene="Presentation and camera",
            no_signal_scene="Standby",
            content_layer="Content",
            camera_layer="Camera",
            background_layer="Background",
        ),
    )
    runtime = SceneRuntimeController(workspace, ProjectionSession(), parent=qt_object_owner)
    request.addfinalizer(runtime.close)
    monkeypatch.setattr(
        SceneRuntimeController, "native_window_routing_ready", property(lambda _: True)
    )
    recording = _Recorder(qt_object_owner)
    adapter = RemoteScenesAdapter(
        RemoteScenesDependencies(runtime, recording, MediaRemoteFeatureFlags(scene_previews=False)),
        qt_object_owner,
    )
    adapter.set_active(True)
    request.addfinalizer(lambda: adapter.set_active(False))
    return adapter.operations, runtime, recording


def _send(operations, action, *, snapshot=None, authorized=True, **fields):
    state = snapshot or operations.state.snapshot()
    command = parse_scene_command(
        {
            "commandId": str(uuid4()),
            "contextId": state.context_id,
            "revision": state.revision,
            "type": action,
            **fields,
        }
    )
    return asyncio.run(operations.execute(command, lambda: authorized))


def test_routes_are_independent_and_previous_profile_commands_are_stale(scene_remote):
    operations, runtime, _ = scene_remote
    initial = operations.state.snapshot()
    assert not initial.preview_enabled
    projection = runtime.desired_scene(BusId.MEDIA_WINDOWS)
    camera = runtime.desired_scene(BusId.VIRTUAL_CAMERA)
    next_scene = next(scene.id for scene in runtime.document.scenes if scene.id != projection)
    assert _send(operations, "select_scene", output="projection", sceneId=next_scene) is None
    assert runtime.desired_scene(BusId.MEDIA_WINDOWS) == next_scene
    assert runtime.desired_scene(BusId.VIRTUAL_CAMERA) == camera

    before_switch = operations.state.snapshot()
    other = runtime.workspace.create_collection("Second profile")
    runtime.workspace.activate_collection(other.id)
    error = _send(
        operations, "select_scene", snapshot=before_switch, output="projection", sceneId=next_scene
    )
    assert error.code is CommandErrorCode.SCENES_STALE
    assert operations.state.snapshot().context_id != before_switch.context_id


def test_recording_commands_and_camera_shutdown_respect_desktop_state(scene_remote):
    operations, runtime, recorder = scene_remote
    assert _send(operations, "start_recording").code is CommandErrorCode.BLOCKED
    assert _send(operations, "set_virtual_camera", enabled=True, authorized=False)
    assert not runtime.program_output_enabled
    assert _send(operations, "set_virtual_camera", enabled=True) is None
    assert runtime.program_output_enabled
    assert _send(operations, "start_recording") is None
    assert operations.state.snapshot().recording.status == "starting"
    assert _send(operations, "set_virtual_camera", enabled=False, confirmStop=True)

    recorder.transition(
        replace(
            recorder.state,
            status=ProgramRecordingStatus.RECORDING,
            started_at_monotonic=time.monotonic(),
        )
    )
    wait_until(lambda: operations.state.snapshot().recording.can_stop, description="recording")
    live = operations.state.snapshot()
    assert live.recording.started_at_epoch_ms is not None
    assert "capture.mp4" not in str(live.to_dict())
    error = _send(operations, "set_virtual_camera", enabled=False)
    assert error.code is CommandErrorCode.BLOCKED
    assert runtime.program_output_enabled
    assert _send(operations, "stop_recording") is None
    error = _send(operations, "set_virtual_camera", enabled=False, confirmStop=True, snapshot=live)
    assert error.code is CommandErrorCode.SCENES_STALE
    assert runtime.program_output_enabled

    recorder.transition(replace(recorder.state, status=ProgramRecordingStatus.RECORDING))
    wait_until(
        lambda: operations.state.snapshot().recording.can_stop, description="recording again"
    )
    assert _send(operations, "set_virtual_camera", enabled=False, confirmStop=True) is None
    assert not runtime.program_output_enabled


def test_remote_stop_cancels_only_the_current_microphone_wait(scene_remote):
    operations, _runtime, recorder = scene_remote
    waiting = ProgramRecordingState(
        status=ProgramRecordingStatus.STARTING,
        active_config=SceneRecordingConfig(),
        waiting_for_microphone_access=True,
    )
    recorder.transition(waiting)
    wait_until(
        lambda: operations.state.snapshot().recording.status == "starting",
        description="waiting for microphone access",
    )
    snapshot = operations.state.snapshot()
    assert snapshot.recording.can_stop
    assert not snapshot.recording.can_start

    recorder.transition(
        replace(waiting, waiting_for_microphone_access=False, output_path=Path("capture.mp4"))
    )
    error = _send(operations, "stop_recording", snapshot=snapshot)
    assert error.code is CommandErrorCode.SCENES_STALE
    assert _send(operations, "stop_recording").code is CommandErrorCode.BLOCKED

    recorder.transition(waiting)
    wait_until(
        lambda: operations.state.snapshot().recording.can_stop,
        description="stop is available during the microphone wait",
    )
    assert _send(operations, "stop_recording") is None
    assert operations.state.snapshot().recording.status == "idle"
