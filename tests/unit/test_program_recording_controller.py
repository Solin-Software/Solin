from __future__ import annotations

import json
from concurrent.futures import Future
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QCoreApplication, QObject, Signal

from solin.controllers.program_recording_controller import (
    ProgramRecordingController,
    ProgramRecordingError,
    next_program_recording_path,
    select_default_recording_directory,
)
from solin.core.foundation.runtime_paths import ProfilePaths
from solin.core.scenes import macos_recording_permissions
from solin.core.scenes.engine import (
    EngineHealthEvent,
    ProgramRecordingEvent,
    SceneEngineAck,
    SceneEngineCapabilities,
    SceneEngineHealth,
    SceneEngineMetrics,
    SceneEngineStatus,
)
from solin.core.scenes.ipc_protocol import PROTOCOL_VERSION
from solin.core.scenes.collections import SCENE_COLLECTION_CATALOG_SCHEMA_VERSION
from solin.core.scenes.model import BusId, SceneValidationError
from solin.core.scenes.presets import SceneSeedNames, create_default_scene_document
from solin.core.scenes.recording import (
    AudioDevice,
    AudioDeviceDirection,
    AudioDeviceDiscovery,
    AudioDeviceSelection,
    AudioSelectionMode,
    ProgramRecordingNativeState,
    ProgramRecordingRequest,
    ProgramRecordingStatus,
    SceneRecordingConfig,
)
from solin.core.scenes.repository import SceneCollectionCatalogRepository
from solin.core.scenes.workspace import SceneWorkspaceBusyError


def _names() -> SceneSeedNames:
    return SceneSeedNames(
        content_source="Current content",
        default_camera_source="Default camera",
        no_signal_source="No signal background",
        content_scene="Content",
        camera_scene="Camera",
        content_camera_pip_scene="Content and camera",
        no_signal_scene="No signal",
        content_layer="Content",
        camera_layer="Camera",
        background_layer="Background",
    )


def _paths(tmp_path: Path) -> ProfilePaths:
    paths = ProfilePaths.from_roots(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        profile_id="profile-a",
    )
    paths.ensure_dirs()
    return paths


class _Runtime(QObject):
    engine_capabilities_changed = Signal(object)
    runtime_changed = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.engine_ready = True
        self.native_window_routing_ready = True
        self.program_output_enabled = True
        self.document = create_default_scene_document(
            _names(),
            document_id="recording-document",
            created_at="2026-08-28T12:00:00+00:00",
        )
        self.demands: list[bool] = []

    def set_program_recording_required(self, required: bool) -> None:
        self.demands.append(required)


class _Engine:
    def __init__(self) -> None:
        self.listeners = []
        self.requests: list[tuple[str, object]] = []
        self.health = _health(SceneEngineStatus.READY)
        self.metrics = SceneEngineMetrics(0, 0, 0, 0, 0, 0, 0, 0, 0)

    def subscribe(self, listener):
        self.listeners.append(listener)
        return lambda: self.listeners.remove(listener)

    def emit(self, event) -> None:
        for listener in tuple(self.listeners):
            listener(event)

    def list_audio_devices(self, *, request_id: str, deadline_ms: int):
        del deadline_ms
        self.requests.append(("list_audio_devices", request_id))
        return _completed(
            AudioDeviceDiscovery(
                supported=True,
                ready=True,
                generation=1,
                devices=(
                    AudioDevice(
                        "microphone-1",
                        "Microphone",
                        AudioDeviceDirection.INPUT,
                        True,
                    ),
                ),
            )
        )

    def start_program_recording(
        self,
        recording: ProgramRecordingRequest,
        *,
        request_id: str,
        deadline_ms: int,
    ):
        del deadline_ms
        self.requests.append(("start", recording))
        return _completed(_ack(request_id))

    def set_program_recording_audio(
        self,
        microphone: AudioDeviceSelection,
        system_audio: AudioDeviceSelection,
        *,
        request_id: str,
        deadline_ms: int,
    ):
        del deadline_ms
        self.requests.append(("audio", (microphone, system_audio)))
        return _completed(_ack(request_id))

    def stop_program_recording(self, *, request_id: str, deadline_ms: int):
        del deadline_ms
        self.requests.append(("stop", request_id))
        return _completed(_ack(request_id))


def _health(status: SceneEngineStatus) -> SceneEngineHealth:
    return SceneEngineHealth(
        status=status,
        session_id="session",
        process_generation="generation",
        process_id=1,
        last_heartbeat_monotonic=1.0,
        restart_count=0,
    )


def _ack(request_id: str) -> SceneEngineAck:
    return SceneEngineAck(
        request_id=request_id,
        session_id="session",
        process_generation="generation",
        sequence=0,
        document_revision=0,
        applied=True,
    )


def _completed(value):
    future = Future()
    future.set_result(value)
    return future


@pytest.fixture
def recording_controller_factory(request, scene_workspace_factory, tmp_path):
    def create(*, minimum_free_bytes: int = 0, request_microphone_access=None):
        paths = _paths(tmp_path)
        workspace = scene_workspace_factory(paths, seed_names=_names())
        runtime = _Runtime()
        engine = _Engine()
        identities = (f"request-{index}" for index in range(100))
        recordings = tmp_path / "recordings"
        controller = ProgramRecordingController(
            workspace,
            runtime,  # type: ignore[arg-type]
            engine=engine,  # type: ignore[arg-type]
            profile_paths=paths,
            request_id_factory=lambda: next(identities),
            monotonic=lambda: 100.0,
            now=lambda: datetime(2026, 8, 28, 14, 30, 15),
            default_directory_resolver=lambda: recordings,
            minimum_free_bytes=minimum_free_bytes,
            request_microphone_access=request_microphone_access,
        )
        request.addfinalizer(lambda: None if controller._closed else controller.close())
        runtime.engine_capabilities_changed.emit(
            SceneEngineCapabilities(
                protocol_version=PROTOCOL_VERSION,
                process_generation="generation",
                local_cameras=True,
                rtsp_cameras=True,
                hardware_compositing=True,
                virtual_camera=True,
                program_recording=True,
                audio_input_capture=True,
                system_audio_capture=True,
            )
        )
        return controller, workspace, runtime, engine, paths

    return create


def test_microphone_permission_adapter_is_inert_without_avfoundation(monkeypatch):
    monkeypatch.setattr(macos_recording_permissions, "_avfoundation", lambda: None)

    assert not macos_recording_permissions.request_microphone_access(
        lambda: pytest.fail("An authorization request was submitted without AVFoundation"),
    )


@pytest.mark.parametrize("granted", [True, False])
def test_recording_waits_for_user_to_resolve_microphone_access(
    recording_controller_factory, monkeypatch, granted,
):
    callbacks = []
    avfoundation = SimpleNamespace(
        AVMediaTypeAudio="audio",
        AVCaptureDevice=SimpleNamespace(
            requestAccessForMediaType_completionHandler_=lambda _media, callback: callbacks.append(callback),
        ),
    )
    monkeypatch.setattr(macos_recording_permissions, "_avfoundation", lambda: avfoundation)
    monkeypatch.setattr(macos_recording_permissions, "microphone_access", lambda: "undetermined")

    controller, _workspace, _runtime, engine, paths = recording_controller_factory(
        request_microphone_access=macos_recording_permissions.request_microphone_access,
    )
    pending = controller.start()

    assert pending is not None and not pending.done()
    assert controller.state.status is ProgramRecordingStatus.STARTING
    assert controller.start() is None
    assert not paths.scene_recording_journal_file.exists()
    assert not any(operation == "start" for operation, _ in engine.requests)
    assert len(callbacks) == 1

    assert callbacks[0](granted) is None  # AVFoundation requires a void completion block.
    QCoreApplication.processEvents()

    assert pending.result().applied
    assert controller.state.status is ProgramRecordingStatus.RECORDING
    assert paths.scene_recording_journal_file.exists()


def test_disabling_output_cancels_a_start_waiting_for_microphone(recording_controller_factory):
    callbacks = []

    def request(completed):
        callbacks.append(completed)
        return True

    controller, _workspace, runtime, engine, _paths = recording_controller_factory(
        request_microphone_access=request,
    )
    pending = controller.start()
    runtime.program_output_enabled = False
    runtime.runtime_changed.emit(None)
    callbacks[0]()
    QCoreApplication.processEvents()

    assert pending is not None and pending.cancelled()
    assert controller.state.status is ProgramRecordingStatus.IDLE
    assert not any(operation == "start" for operation, _ in engine.requests)


@pytest.mark.parametrize("action", ["stop", "toggle", "close"])
def test_recording_controls_cancel_while_waiting_for_microphone(
    recording_controller_factory, action,
):
    callbacks = []

    def request(completed):
        callbacks.append(completed)
        return True

    controller, _workspace, runtime, engine, paths = recording_controller_factory(
        request_microphone_access=request,
    )
    busy_changes = []
    controller.busy_changed.connect(busy_changes.append)
    pending = controller.start()

    getattr(controller, action)()

    assert pending is not None and pending.cancelled()
    assert controller.state.status is ProgramRecordingStatus.IDLE
    assert busy_changes == [True, False]
    callbacks[0]()
    QCoreApplication.processEvents()
    assert [operation for operation, _ in engine.requests] == ["list_audio_devices"]
    assert True not in runtime.demands
    assert not paths.scene_recording_journal_file.exists()


def test_native_start_cannot_be_cancelled_by_recording_controls(
    recording_controller_factory, monkeypatch,
):
    controller, _workspace, _runtime, engine, _paths = recording_controller_factory()
    native_start = Future()
    monkeypatch.setattr(engine, "start_program_recording", lambda *_args, **_kwargs: native_start)

    assert controller.start() is native_start
    assert controller.state.status is ProgramRecordingStatus.STARTING
    assert controller.stop() is None
    assert controller.toggle() is None
    assert not native_start.done()
    assert not any(operation == "stop" for operation, _ in engine.requests)


def test_recording_reselects_filename_after_microphone_authorization(recording_controller_factory):
    callbacks = []

    def request(completed):
        callbacks.append(completed)
        return True

    controller, _workspace, _runtime, engine, _paths = recording_controller_factory(
        request_microphone_access=request,
    )
    pending = controller.start()
    destination = controller.effective_output_directory() / "Solin 2026-08-28 14-30-15.mp4"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(b"existing recording")
    callbacks[0]()
    QCoreApplication.processEvents()

    assert pending is not None and pending.result().applied
    [recording] = [value for operation, value in engine.requests if operation == "start"]
    assert recording.path == destination.with_name(f"{destination.stem} (2).mp4")
    assert destination.read_bytes() == b"existing recording"


def test_disabling_microphone_resumes_the_same_start_without_authorization(
    recording_controller_factory,
):
    callbacks = []

    def request(completed):
        callbacks.append(completed)
        return True

    controller, _workspace, runtime, engine, paths = recording_controller_factory(
        request_microphone_access=request,
    )
    pending = controller.start()
    assert controller.state.output_path is None
    audio_disabled = AudioDeviceSelection(AudioSelectionMode.NONE)
    controller.set_system_audio_selection(audio_disabled)
    controller.set_microphone_selection(audio_disabled)

    assert pending is not None and pending.done() and pending.result().applied
    assert controller.state.status is ProgramRecordingStatus.RECORDING
    output_path = controller.state.output_path
    assert output_path is not None
    assert runtime.demands == [True]
    assert paths.scene_recording_journal_file.exists()
    [recording] = [value for operation, value in engine.requests if operation == "start"]
    assert recording.path == output_path
    assert recording.microphone == recording.system_audio == audio_disabled

    controller.stop()
    later = controller.start()
    assert later is not None and later.done() and later.result().applied
    requests = list(engine.requests)
    callbacks[0]()
    QCoreApplication.processEvents()

    assert engine.requests == requests
    assert controller.state.status is ProgramRecordingStatus.RECORDING


def test_cancelled_authorization_cannot_resume_a_later_recording(recording_controller_factory):
    callbacks = []

    def request(completed):
        callbacks.append(completed)
        return True

    controller, _workspace, runtime, engine, _paths = recording_controller_factory(
        request_microphone_access=request,
    )
    first = controller.start()
    runtime.program_output_enabled = False
    runtime.runtime_changed.emit(None)
    assert first is not None and first.cancelled()

    runtime.program_output_enabled = True
    later = controller.start()
    callbacks[0]()
    QCoreApplication.processEvents()

    assert later is not None and not later.done()
    assert controller.state.status is ProgramRecordingStatus.STARTING
    assert not any(operation == "start" for operation, _ in engine.requests)

    callbacks[1]()
    QCoreApplication.processEvents()

    assert later.done() and later.result().applied
    assert controller.state.status is ProgramRecordingStatus.RECORDING


def test_controller_starts_and_stops_once_with_one_render_demand(
    recording_controller_factory,
) -> None:
    controller, _workspace, runtime, engine, paths = recording_controller_factory()
    observed = []
    controller.state_changed.connect(observed.append)

    controller.start()

    assert controller.state.status is ProgramRecordingStatus.RECORDING
    assert controller.state.started_at_monotonic == 100.0
    assert runtime.demands == [True]
    request = next(value for operation, value in engine.requests if operation == "start")
    assert isinstance(request, ProgramRecordingRequest)
    assert request.path.name == "Solin 2026-08-28 14-30-15.mp4"
    assert paths.scene_recording_journal_file.exists()

    controller.stop()

    assert controller.state.status is ProgramRecordingStatus.IDLE
    assert runtime.demands == [True, False]
    assert not paths.scene_recording_journal_file.exists()
    assert [state.status for state in observed] == [
        ProgramRecordingStatus.STARTING,
        ProgramRecordingStatus.RECORDING,
        ProgramRecordingStatus.STOPPING,
        ProgramRecordingStatus.IDLE,
    ]


def test_controller_rejects_start_when_native_recording_is_unsupported(
    recording_controller_factory,
) -> None:
    controller, _workspace, runtime, engine, paths = recording_controller_factory()
    runtime.engine_capabilities_changed.emit(
        SceneEngineCapabilities(
            protocol_version=PROTOCOL_VERSION,
            process_generation="generation",
            local_cameras=True,
            rtsp_cameras=True,
            hardware_compositing=True,
            virtual_camera=True,
            program_recording=False,
            audio_input_capture=True,
            system_audio_capture=True,
        )
    )

    assert controller.start() is None
    assert controller.state.status is ProgramRecordingStatus.FAILED
    assert controller.state.error_code == "program_recording_unsupported"
    assert runtime.demands == []
    assert not any(operation == "start" for operation, _value in engine.requests)
    assert not paths.scene_recording_journal_file.exists()


@pytest.mark.parametrize("resolution", [360, 540, 720, 1080])
def test_controller_records_selected_resolution_independently_of_virtual_camera(
    recording_controller_factory,
    resolution: int,
) -> None:
    controller, _workspace, runtime, engine, paths = recording_controller_factory()
    controller.set_resolution(resolution)
    document = runtime.document
    runtime.document = replace(
        document,
        outputs=tuple(
            replace(
                candidate,
                video_format=replace(
                    candidate.video_format, width=7680, height=4320,
                    fps_numerator=30000, fps_denominator=1001,
                ),
            )
            if candidate.bus_id is BusId.VIRTUAL_CAMERA
            else candidate
            for candidate in document.outputs
        ),
    )

    controller.start()

    assert controller.state.status is ProgramRecordingStatus.RECORDING
    recording = next(value for operation, value in engine.requests if operation == "start")
    assert (recording.width, recording.height) == (resolution * 16 // 9, resolution)
    assert (recording.fps_numerator, recording.fps_denominator) == (30000, 1001)
    assert runtime.document.output(BusId.VIRTUAL_CAMERA).video_format.width == 7680
    assert controller.state.active_config.resolution == resolution


def test_controller_still_rejects_virtual_camera_fps_beyond_recording_budget(
    recording_controller_factory,
) -> None:
    controller, _workspace, runtime, engine, paths = recording_controller_factory()
    runtime.document = replace(
        runtime.document,
        outputs=tuple(
            replace(
                output,
                video_format=replace(output.video_format, fps_numerator=120, fps_denominator=1),
            )
            if output.bus_id is BusId.VIRTUAL_CAMERA else output
            for output in runtime.document.outputs
        ),
    )

    assert controller.start() is None
    assert controller.state.error_code == "recording_video_format_unsupported"
    assert runtime.demands == []
    assert not any(operation == "start" for operation, _value in engine.requests)
    assert not paths.scene_recording_journal_file.exists()


def test_render_demand_is_rolled_back_when_enabling_program_raises(
    recording_controller_factory,
) -> None:
    controller, _workspace, runtime, engine, paths = recording_controller_factory()

    def set_required(required: bool) -> None:
        runtime.demands.append(required)
        if required:
            raise RuntimeError("simulated render reconciliation failure")

    runtime.set_program_recording_required = set_required  # type: ignore[method-assign]

    assert controller.start() is None
    assert controller.state.status is ProgramRecordingStatus.FAILED
    assert controller.state.error_code == "program_render_unavailable"
    assert runtime.demands == [True, False]
    assert not any(operation == "start" for operation, _value in engine.requests)
    assert not paths.scene_recording_journal_file.exists()


def test_audio_changes_persist_and_apply_atomically_while_recording(
    recording_controller_factory,
) -> None:
    controller, workspace, _runtime, engine, _paths = recording_controller_factory()
    controller.start()
    microphone = AudioDeviceSelection(
        AudioSelectionMode.DEVICE,
        device_id="microphone-1",
        display_name="Microphone",
    )

    controller.set_microphone_selection(microphone)

    assert workspace.active_collection.recording.microphone == microphone
    assert controller.state.active_config is not None
    assert controller.state.active_config.microphone == microphone
    operation, applied = engine.requests[-1]
    assert operation == "audio"
    assert applied == (microphone, AudioDeviceSelection())


def test_busy_controller_blocks_scene_profile_lifecycle(recording_controller_factory) -> None:
    controller, workspace, _runtime, _engine, _paths = recording_controller_factory()
    controller.start()

    with pytest.raises(SceneWorkspaceBusyError, match="Stop recording"):
        workspace.create_collection("Auditorium")


def test_native_audio_warning_does_not_interrupt_recording(recording_controller_factory) -> None:
    controller, _workspace, _runtime, engine, _paths = recording_controller_factory()
    controller.start()
    output_path = controller.state.output_path
    assert output_path is not None

    engine.emit(
        ProgramRecordingEvent(
            ProgramRecordingNativeState(
                status=ProgramRecordingStatus.RECORDING,
                path=str(output_path),
                error_code="",
                message="",
                microphone_warning="device_unavailable",
                system_audio_warning="",
                dropped_frames=0,
                duplicated_frames=2,
            )
        )
    )

    assert controller.state.status is ProgramRecordingStatus.RECORDING
    assert controller.state.microphone_warning == "device_unavailable"
    assert controller.state.duplicated_frames == 2


def test_late_recording_event_cannot_reopen_a_stop_in_progress(
    recording_controller_factory, monkeypatch, request,
) -> None:
    controller, _workspace, runtime, engine, paths = recording_controller_factory()
    original_stop = engine.stop_program_recording
    pending = Future()
    request.addfinalizer(pending.cancel)

    def stop(*, request_id, deadline_ms):
        original_stop(request_id=request_id, deadline_ms=deadline_ms)
        return pending

    monkeypatch.setattr(engine, "stop_program_recording", stop)
    controller.start()
    assert controller.stop() is pending

    engine.emit(ProgramRecordingEvent(ProgramRecordingNativeState(
        status=ProgramRecordingStatus.RECORDING,
        path=str(controller.state.output_path),
        error_code="",
        message="",
        microphone_warning="device_unavailable",
        system_audio_warning="",
        dropped_frames=0,
        duplicated_frames=2,
    )))
    status_after_event = controller.state.status
    second_stop = controller.toggle()
    pending.set_result(_ack(engine.requests[-1][1]))

    assert status_after_event is ProgramRecordingStatus.STOPPING
    assert second_stop is None
    assert [operation for operation, _ in engine.requests].count("stop") == 1
    assert controller.state.status is ProgramRecordingStatus.IDLE
    assert runtime.demands == [True, False]
    assert not paths.scene_recording_journal_file.exists()


@pytest.mark.parametrize("legacy", [False, True])
def test_engine_failure_preserves_partial_and_journal_for_next_startup(
    request,
    recording_controller_factory,
    tmp_path: Path,
    legacy: bool,
) -> None:
    controller, workspace, _runtime, engine, paths = recording_controller_factory()
    controller.start()
    final_path = controller.state.output_path
    assert final_path is not None
    journal = paths.scene_recording_journal_file
    data = json.loads(journal.read_text(encoding="utf-8"))
    staging_path = Path(data["recordings"][0]["staging_path"])
    staging_path.parent.mkdir()
    final_path.write_bytes(b"recording from another process")
    staging_path.write_bytes(b"fragmented mp4")

    engine.emit(EngineHealthEvent(_health(SceneEngineStatus.FAILED)))

    assert controller.state.status is ProgramRecordingStatus.FAILED
    assert controller.state.output_path == staging_path
    assert paths.scene_recording_journal_file.exists()
    controller.close()
    if legacy:
        temporary = staging_path.rename(tmp_path / "legacy.mp4")
        staging_path.parent.rmdir()
        staging_path = temporary.rename(Path(f"{final_path}.part"))
        data["recordings"][0]["staging_path"] = str(staging_path)
        journal.write_text(json.dumps(data), encoding="utf-8")
    replacement_runtime = _Runtime()
    replacement = ProgramRecordingController(
        workspace,
        replacement_runtime,  # type: ignore[arg-type]
        engine=None,
        profile_paths=paths,
        default_directory_resolver=lambda: tmp_path / "recordings",
    )
    request.addfinalizer(replacement.close)
    assert replacement.state.status is ProgramRecordingStatus.FAILED
    assert replacement.state.output_path == staging_path
    assert staging_path.exists()
    assert final_path.read_bytes() == b"recording from another process"


def test_default_directory_and_filename_collision_are_deterministic(tmp_path: Path) -> None:
    assert select_default_recording_directory(
        movies="relative/movies",
        documents=tmp_path / "Documents",
        home=tmp_path,
    ) == tmp_path / "Documents" / "Solin"
    directory = tmp_path.resolve()
    when = datetime(2026, 8, 28, 14, 30, 15)
    first = next_program_recording_path(directory, when)
    first.write_bytes(b"recording")

    second = next_program_recording_path(directory, when)

    assert second.name == "Solin 2026-08-28 14-30-15 (2).mp4"


def test_low_disk_preflight_fails_before_creating_a_journal(recording_controller_factory) -> None:
    controller, _workspace, runtime, engine, paths = recording_controller_factory(
        minimum_free_bytes=2**63,
    )

    assert controller.start() is None

    assert controller.state.status is ProgramRecordingStatus.FAILED
    assert controller.state.error_code == "recording_path_unavailable"
    assert runtime.demands == []
    assert not any(operation == "start" for operation, _value in engine.requests)
    assert not paths.scene_recording_journal_file.exists()


def test_unwritable_recording_directory_fails_before_native_start(
    recording_controller_factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def deny_write(*_args, **_kwargs):
        raise PermissionError("simulated read-only recording directory")

    monkeypatch.setattr(
        "solin.controllers.program_recording_controller.tempfile.NamedTemporaryFile",
        deny_write,
    )
    controller, _workspace, runtime, engine, paths = recording_controller_factory()

    assert controller.start() is None
    assert controller.state.status is ProgramRecordingStatus.FAILED
    assert controller.state.error_code == "recording_path_unavailable"
    assert runtime.demands == []
    assert not any(operation == "start" for operation, _value in engine.requests)
    assert not paths.scene_recording_journal_file.exists()


def test_forced_shutdown_finalizes_before_releasing_the_scene_runtime(
    recording_controller_factory,
) -> None:
    controller, _workspace, runtime, engine, paths = recording_controller_factory()
    controller.start()
    final_path = controller.state.output_path
    assert final_path is not None
    final_path.write_bytes(b"finalized mp4")

    controller.close()

    assert [operation for operation, _value in engine.requests].count("stop") == 1
    assert runtime.demands == [True, False]
    assert not paths.scene_recording_journal_file.exists()


def test_shutdown_reuses_stop_with_an_acknowledgement_queued_on_the_qt_thread(
    recording_controller_factory, monkeypatch, request,
) -> None:
    controller, _workspace, runtime, engine, paths = recording_controller_factory()
    original_stop = engine.stop_program_recording
    pending = Future()
    request.addfinalizer(pending.cancel)

    def stop(*, request_id, deadline_ms):
        original_stop(request_id=request_id, deadline_ms=deadline_ms)
        return pending

    monkeypatch.setattr(engine, "stop_program_recording", stop)
    controller.start()
    output_path = controller.state.output_path
    assert output_path is not None
    assert controller.stop() is pending

    output_path.write_bytes(b"finalized mp4")
    worker = Thread(target=pending.set_result, args=(_ack(engine.requests[-1][1]),))
    worker.start()
    worker.join()
    assert controller.state.status is ProgramRecordingStatus.STOPPING

    controller.close()
    QCoreApplication.processEvents()

    assert [operation for operation, _ in engine.requests].count("stop") == 1
    assert runtime.demands == [True, False]
    assert not paths.scene_recording_journal_file.exists()


def test_failed_recording_drops_recovery_journal_after_native_finalization(
    recording_controller_factory,
) -> None:
    controller, _workspace, _runtime, engine, paths = recording_controller_factory()
    controller.start()
    output_path = controller.state.output_path
    assert output_path is not None
    output_path.write_bytes(b"playable incomplete recording")

    engine.emit(
        ProgramRecordingEvent(
            ProgramRecordingNativeState(
                status=ProgramRecordingStatus.FAILED,
                path=str(output_path),
                error_code="recording_video_failed",
                message="Program video failed after MP4 finalization",
                microphone_warning="",
                system_audio_warning="",
                dropped_frames=1,
                duplicated_frames=0,
            )
        )
    )

    assert controller.state.status is ProgramRecordingStatus.FAILED
    assert output_path.exists()
    assert not paths.scene_recording_journal_file.exists()


def test_failed_start_does_not_claim_another_recording_workspace(recording_controller_factory):
    controller, _workspace, _runtime, engine, paths = recording_controller_factory()
    controller.start()
    destination = controller.state.output_path
    assert destination is not None
    journal = json.loads(paths.scene_recording_journal_file.read_text(encoding="utf-8"))
    staged = Path(journal["recordings"][0]["staging_path"])
    other = staged.with_name("another-recording.mp4")
    other.parent.mkdir()
    other.write_bytes(b"recording from a different session")

    engine.emit(ProgramRecordingEvent(ProgramRecordingNativeState(
        status=ProgramRecordingStatus.FAILED,
        path=str(destination),
        error_code="recording_start_failed",
        message="The destination is in use",
        microphone_warning="",
        system_audio_warning="",
        dropped_frames=0,
        duplicated_frames=0,
    )))

    assert controller.state.status is ProgramRecordingStatus.FAILED
    assert controller.state.output_path != other
    assert other.read_bytes() == b"recording from a different session"
    assert not paths.scene_recording_journal_file.exists()


def test_recording_configuration_is_independent_per_scene_profile(scene_workspace_factory, tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    workspace = scene_workspace_factory(paths, seed_names=_names())
    first_id = workspace.active_collection.id
    first_directory = str((tmp_path / "first-recordings").resolve())
    second_directory = str((tmp_path / "second-recordings").resolve())
    workspace.update_active_recording_config(
        replace(workspace.active_collection.recording, output_directory=first_directory, resolution=360)
    )
    second = workspace.create_collection("Auditorium")
    workspace.activate_collection(second.id)
    assert workspace.active_collection.recording.output_directory == ""
    assert workspace.active_collection.recording.resolution == 720
    workspace.update_active_recording_config(
        replace(workspace.active_collection.recording, output_directory=second_directory, resolution=1080)
    )

    workspace.activate_collection(first_id)

    assert workspace.active_collection.recording.output_directory == first_directory
    reloaded = scene_workspace_factory(paths, seed_names=_names())
    assert reloaded.catalog.collection(first_id).recording.output_directory == first_directory
    assert reloaded.catalog.collection(second.id).recording.output_directory == second_directory
    assert reloaded.catalog.collection(first_id).recording.resolution == 360
    assert reloaded.catalog.collection(second.id).recording.resolution == 1080


def test_scene_profile_catalog_v1_migrates_to_recording_defaults(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    paths.scene_profiles_catalog_file.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "revision": 7,
                "active_collection_id": "profile-1",
                "pending_collection_id": "",
                "collections": [{"id": "profile-1", "name": "Auditorium"}],
            }
        ),
        encoding="utf-8",
    )

    catalog = SceneCollectionCatalogRepository(paths.scene_profiles_catalog_file).load()

    assert catalog.active.recording.microphone == AudioDeviceSelection()
    assert catalog.active.recording.system_audio == AudioDeviceSelection()
    assert catalog.active.recording.output_directory == ""
    persisted = json.loads(paths.scene_profiles_catalog_file.read_text(encoding="utf-8"))
    assert persisted["schema_version"] == SCENE_COLLECTION_CATALOG_SCHEMA_VERSION
    assert persisted["revision"] == 7
    assert persisted["collections"][0]["recording"]["output_directory"] == ""
    assert catalog.active.recording.resolution == 720
    assert persisted["collections"][0]["recording"]["resolution"] == 720


@pytest.mark.parametrize("resolution", [360, 540, 720, 1080])
def test_recording_resolution_round_trips(resolution: int) -> None:
    configuration = SceneRecordingConfig(resolution=resolution)
    assert SceneRecordingConfig.from_record(configuration.to_record()) == configuration


@pytest.mark.parametrize("resolution", [True, False, 720.0, "720", None, 0, 480, 2160])
def test_recording_resolution_requires_a_supported_integer(resolution) -> None:
    with pytest.raises(SceneValidationError):
        SceneRecordingConfig(resolution=resolution)
    record = SceneRecordingConfig().to_record()
    record["resolution"] = resolution
    with pytest.raises(SceneValidationError):
        SceneRecordingConfig.from_record(record)


@pytest.mark.parametrize("resolution", [True, 720.0, "720", 480])
def test_invalid_resolution_does_not_change_persisted_configuration(
    recording_controller_factory, resolution,
) -> None:
    controller, _workspace, _runtime, engine, paths = recording_controller_factory()
    previous = paths.scene_profiles_catalog_file.read_bytes()
    requests = list(engine.requests)
    with pytest.raises(SceneValidationError):
        controller.set_resolution(resolution)
    assert controller.configuration.resolution == 720
    assert paths.scene_profiles_catalog_file.read_bytes() == previous
    assert engine.requests == requests


def test_current_recording_config_requires_resolution() -> None:
    record = SceneRecordingConfig().to_record()
    record.pop("resolution", None)
    with pytest.raises(SceneValidationError):
        SceneRecordingConfig.from_record(record)


def test_scene_profile_catalog_v2_migrates_resolution_without_losing_settings(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    configuration = SceneRecordingConfig(
        microphone=AudioDeviceSelection(AudioSelectionMode.NONE),
        output_directory=str(tmp_path / "custom"),
    )
    record = configuration.to_record()
    record.pop("resolution", None)
    paths.scene_profiles_catalog_file.write_text(json.dumps({
        "schema_version": 2, "revision": 9,
        "active_collection_id": "profile-1", "pending_collection_id": "",
        "collections": [{"id": "profile-1", "name": "Auditorium", "recording": record}],
    }), encoding="utf-8")

    repository = SceneCollectionCatalogRepository(paths.scene_profiles_catalog_file)
    catalog = repository.load()

    assert catalog.active.recording == configuration
    assert catalog.active.recording.resolution == 720
    persisted = json.loads(paths.scene_profiles_catalog_file.read_text(encoding="utf-8"))
    assert persisted == catalog.to_record()
    assert persisted["schema_version"] == SCENE_COLLECTION_CATALOG_SCHEMA_VERSION
    assert persisted["revision"] == 9
    assert repository.load() == catalog


@pytest.mark.parametrize("status", [
    ProgramRecordingStatus.STARTING,
    ProgramRecordingStatus.RECORDING,
    ProgramRecordingStatus.STOPPING,
])
def test_resolution_cannot_change_while_recording_is_busy(recording_controller_factory, status) -> None:
    controller, workspace, _runtime, engine, _paths = recording_controller_factory()
    controller.start()
    controller._set_state(replace(controller.state, status=status))
    requests = list(engine.requests)
    with pytest.raises(ProgramRecordingError) as error:
        controller.set_resolution(1080)
    assert error.value.error_code == "recording_busy"
    assert workspace.active_collection.recording.resolution == 720
    assert controller.state.active_config.resolution == 720
    assert engine.requests == requests


def test_resolution_changes_notify_and_persist_without_audio_requests(recording_controller_factory) -> None:
    controller, workspace, _runtime, engine, paths = recording_controller_factory()
    observed = []
    controller.configuration_changed.connect(observed.append)
    controller.set_resolution(540)
    controller.set_resolution(540)
    assert len(observed) == 1
    assert observed[0].resolution == 540
    assert workspace.active_collection.recording.resolution == 540
    assert SceneCollectionCatalogRepository(paths.scene_profiles_catalog_file).load().active.recording.resolution == 540
    assert not any(operation == "audio" for operation, _value in engine.requests)


def test_disabling_the_virtual_camera_stops_and_saves_the_recording(
    recording_controller_factory,
) -> None:
    """Recording captures Program; switching that output off has to finalise it."""
    controller, _workspace, runtime, _engine, paths = recording_controller_factory()
    controller.start()
    assert controller.state.status is ProgramRecordingStatus.RECORDING

    runtime.program_output_enabled = False
    runtime.runtime_changed.emit(None)

    assert controller.state.status is ProgramRecordingStatus.IDLE
    assert runtime.demands == [True, False]
    # A clean stop retires the recovery journal; a stalled one would leave it.
    assert not paths.scene_recording_journal_file.exists()


@pytest.mark.parametrize("start_confirmed_by_event", [False, True])
def test_output_disabled_during_native_start_finalizes_after_start_confirmation(
    recording_controller_factory, monkeypatch, start_confirmed_by_event,
) -> None:
    controller, _workspace, runtime, engine, paths = recording_controller_factory()
    original_start = engine.start_program_recording
    pending = Future()
    start_request_id = ""

    def start(recording, *, request_id, deadline_ms):
        nonlocal start_request_id
        start_request_id = request_id
        original_start(recording, request_id=request_id, deadline_ms=deadline_ms)
        return pending

    monkeypatch.setattr(engine, "start_program_recording", start)
    assert controller.start() is pending
    output_path = controller.state.output_path

    runtime.program_output_enabled = False
    runtime.runtime_changed.emit(None)
    assert not any(operation == "stop" for operation, _ in engine.requests)
    if start_confirmed_by_event:
        engine.emit(ProgramRecordingEvent(ProgramRecordingNativeState(
            status=ProgramRecordingStatus.RECORDING,
            path=str(output_path),
            error_code="",
            message="",
            microphone_warning="",
            system_audio_warning="",
            dropped_frames=0,
            duplicated_frames=0,
        )))
        assert controller.state.status is ProgramRecordingStatus.IDLE
    pending.set_result(_ack(start_request_id))

    assert controller.state.status is ProgramRecordingStatus.IDLE
    assert [operation for operation, _ in engine.requests].count("stop") == 1
    assert runtime.demands == [True, False]
    assert not paths.scene_recording_journal_file.exists()


def test_runtime_changes_leave_a_live_recording_alone_while_the_output_is_on(
    recording_controller_factory,
) -> None:
    controller, _workspace, runtime, _engine, _paths = recording_controller_factory()
    controller.start()

    runtime.runtime_changed.emit(None)

    assert controller.state.status is ProgramRecordingStatus.RECORDING
