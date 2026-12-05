from __future__ import annotations

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Event, Thread

import pytest

from solin.core.scenes.engine import (
    EngineHealthEvent,
    ProgramRecordingEvent,
    SceneEngineSnapshot,
    SceneEngineStatus,
    SourceHealthEvent,
)
from solin.core.scenes.ipc_protocol import PROTOCOL_VERSION
from solin.core.scenes.idle import IdleScreenState
from solin.core.scenes.media_control import ContentSourceKind, MediaControlAction
from solin.core.scenes.model import (
    DELIVERY_BUSES,
    BusId,
    SceneDocument,
    TransitionKind,
    TransitionSpec,
)
from solin.core.scenes.presets import CAMERA_SCENE_ID, CONTENT_SCENE_ID, SceneSeedNames, create_default_scene_document
from solin.core.scenes.process_engine import (
    SceneEngineCommandRejectedError,
    SceneEngineProcessConfig,
    SceneEngineProcessError,
    SceneEngineProtocolError,
    SceneEngineRequestTimeoutError,
    SubprocessSceneEngine,
    _ack_from_envelope,
)
from solin.core.scenes.recording import (
    AudioDeviceSelection,
    AudioSelectionMode,
    ProgramRecordingRequest,
    ProgramRecordingStatus,
)


FAKE_ENGINE = Path(__file__).resolve().parents[1] / "fixtures" / "fake_scene_engine.py"


def _document():
    return create_default_scene_document(
        SceneSeedNames(
            content_source="Current content",
            default_camera_source="Default camera",
            no_signal_source="No signal background",
            content_scene="Content",
            camera_scene="Camera",
            content_camera_pip_scene="Content + camera",
            no_signal_scene="No signal",
            content_layer="Content",
            camera_layer="Camera",
            background_layer="Background",
        ),
        document_id="process-engine-document",
        created_at="2026-08-02T12:00:00+00:00",
    )


def _engine(mode: str = "normal", *arguments: str, stop_timeout_ms: int = 500) -> SubprocessSceneEngine:
    return SubprocessSceneEngine(
        SceneEngineProcessConfig(
            executable=Path(sys.executable),
            arguments=("-u", str(FAKE_ENGINE), mode, *arguments),
            hello_timeout_ms=1500,
            heartbeat_interval_ms=50,
            heartbeat_timeout_ms=500,
            stop_timeout_ms=stop_timeout_ms,
            maximum_restarts=2,
            restart_initial_delay_ms=20,
            restart_maximum_delay_ms=50,
            restart_jitter_ratio=0,
        )
    )


def _snapshot(
    sequence: int = 1,
    *,
    document: SceneDocument | None = None,
    enabled: bool = True,
) -> SceneEngineSnapshot:
    document = document or _document()
    active_scenes = ((BusId.MEDIA_WINDOWS, CONTENT_SCENE_ID), (BusId.VIRTUAL_CAMERA, CAMERA_SCENE_ID))
    return SceneEngineSnapshot(
        session_id="integration-session",
        sequence=sequence,
        document=document,
        active_scenes=active_scenes + ((BusId.EDITOR, active_scenes[0][1]),),
        render_enabled=tuple((bus_id, enabled) for bus_id in BusId),
        output_enabled=tuple((bus_id, enabled and bus_id in DELIVERY_BUSES) for bus_id in BusId),
    )


@pytest.mark.parametrize("epoch", [0, 2**64 - 1])
def test_empty_content_presentation_roundtrips_without_an_output_take(epoch):
    engine = _engine()
    try:
        engine.start(session_id="clear-content", deadline_ms=2000).result(3)
        response = engine.set_content_presentation(
            epoch, source_kind=ContentSourceKind.IDLE, request_id="clear-1", sequence=7, document_revision=11, deadline_ms=1000,
        ).result(2)
        assert response.applied
        assert (response.request_id, response.sequence, response.document_revision) == ("clear-1", 7, 11)
    finally:
        engine.stop()


@pytest.mark.parametrize("epoch", [None, True, -1, 2**64, "1"])
def test_empty_content_presentation_rejects_invalid_epoch_before_ipc(epoch):
    engine = _engine()
    with pytest.raises(ValueError, match="epoch"):
        engine.set_content_presentation(
            epoch, source_kind=ContentSourceKind.IDLE, request_id="clear-1", sequence=1, document_revision=0, deadline_ms=1000,
        ).result()


def test_idle_state_roundtrip_and_profile_switch_keep_document_revision_independent(tmp_path):
    transcript = tmp_path / "idle-ipc.jsonl"
    engine = _engine("idle_contract", str(transcript))
    initial = IdleScreenState(41, "selected idle.mp4", "annual text.png", 11)
    updated = replace(initial, revision=42, yeartext_revision=12)
    removed = replace(updated, revision=43, media_path="")
    older = _document().with_revision(7)
    newer = replace(_document(), document_id="other-profile", revision=0)
    try:
        engine.start(session_id="integration-session", deadline_ms=2000).result(3)
        for sequence, (message, document, state) in enumerate((
            ("hydrate", older, initial),
            ("set_idle_screen", older, updated),
            ("hydrate", newer, updated),
            ("set_idle_screen", newer, removed),
        ), start=1):
            if message == "hydrate":
                response = engine.hydrate(
                    replace(_snapshot(sequence, document=document), idle_screen=state),
                    request_id=f"idle-hydrate-{sequence}", deadline_ms=1000,
                ).result(2)
            else:
                response = engine.set_idle_screen(
                    state, request_id=f"idle-update-{sequence}", sequence=sequence,
                    deadline_ms=1000,
                ).result(2)
            assert response.applied
            assert response.document_revision == document.revision
            assert response.sequence == sequence
        captured = [json.loads(line) for line in transcript.read_text(encoding="utf-8").splitlines()]
        assert [item["idle_screen"] for item in captured] == [
            state.to_record() for state in (initial, updated, updated, removed)
        ]
        assert [item["document_revision"] for item in captured] == [7, 7, 0, 0]
        assert engine.health.restart_count == engine.metrics.protocol_error_count == 0
    finally:
        engine.stop()


@pytest.mark.parametrize("invalid", [
    {}, {"idle_screen": None},
    {"idle_screen": IdleScreenState().to_record() | {"revision": True}},
    {"idle_screen": IdleScreenState().to_record() | {"yeartext_revision": -1}},
    {"idle_screen": IdleScreenState().to_record() | {"media_path": "https://invalid/video.mp4"}},
    {"idle_screen": IdleScreenState().to_record(), "extra": 1},
])
def test_fake_sidecar_rejects_malformed_idle_wire_payload_without_losing_revision(invalid):
    engine = _engine()
    try:
        engine.start(session_id="integration-session", deadline_ms=2000).result(3)
        snapshot = _snapshot(document=_document().with_revision(9))
        assert engine.hydrate(snapshot, request_id="initial", deadline_ms=1000).result(2).applied
        # Exercise malformed wire records beyond the public typed API's own validation.
        rejected = engine._request(
            message_type="set_idle_screen", expected_message_type="ack", request_id="invalid-idle",
            sequence=2, document_revision=9, deadline_ms=1000, payload=invalid,
            converter=_ack_from_envelope,
        ).result(2)
        assert not rejected.applied
        assert rejected.error_code == "invalid_idle_screen"
        accepted = engine.set_idle_screen(
            IdleScreenState(80, "idle.mp4", "annual.png", 7),
            request_id="valid-idle", sequence=3, deadline_ms=1000,
        ).result(2)
        assert accepted.applied and accepted.document_revision == 9
        assert engine.health.restart_count == engine.metrics.protocol_error_count == 0
    finally:
        engine.stop()


def test_subprocess_camera_discovery_preserves_high_precision_fps() -> None:
    engine = _engine("camera_exact_fps")
    try:
        engine.start(session_id="integration-session", deadline_ms=2000).result(3)
        discovery = engine.list_local_cameras(request_id="cameras", deadline_ms=1000).result(2)
        assert len(discovery.devices) == 2
        assert discovery.devices[0].formats[0].fps_numerator == 10_000_000
        assert discovery.devices[0].formats[0].fps_denominator == 333_333
        assert engine.metrics.protocol_error_count == 0
        assert engine.health.restart_count == 0
    finally:
        engine.stop()


def test_subprocess_camera_failure_reports_the_actual_validation_rule(caplog) -> None:
    engine = _engine("camera_invalid_fps")
    try:
        engine.start(session_id="integration-session", deadline_ms=2000).result(3)
        with pytest.raises(SceneEngineProtocolError) as failure:
            engine.list_local_cameras(request_id="cameras", deadline_ms=1000).result(2)
        assert failure.value.__cause__ is not None
        assert "FPS denominator" in caplog.text
        assert '"device_index":0' in caplog.text
        assert '"format_index":0' in caplog.text
        assert "camera://device-1" not in caplog.text
    finally:
        engine.stop()


def test_subprocess_engine_executes_the_scene_command_lifecycle() -> None:
    engine = _engine()
    recording_events: list[ProgramRecordingEvent] = []
    engine.subscribe(
        lambda event: (
            recording_events.append(event) if isinstance(event, ProgramRecordingEvent) else None
        )
    )
    capabilities = engine.start(session_id="integration-session", deadline_ms=2000).result(3)
    assert capabilities.protocol_version == PROTOCOL_VERSION
    assert not capabilities.hardware_compositing

    discovery = engine.list_local_cameras(
        request_id="list-cameras-1",
        deadline_ms=1000,
    ).result(2)
    assert discovery.supported
    assert discovery.ready
    assert discovery.devices[0].device_id == "camera://device-1"
    assert discovery.devices[0].formats[0].frames_per_second == pytest.approx(29.97, 0.01)
    assert discovery.devices[1].device_id == "camera://inventory-only"
    assert discovery.devices[1].probe.status.value == "unverified"
    assert discovery.devices[1].probe.error_code == "capture_provider_not_reported"
    assert discovery.devices[1].formats == ()

    audio_devices = engine.list_audio_devices(
        request_id="list-audio-1",
        deadline_ms=1000,
    ).result(2)
    assert audio_devices.ready
    assert {device.direction.value for device in audio_devices.devices} == {"input", "output"}

    snapshot = _snapshot()
    hydrated = engine.hydrate(snapshot, request_id="hydrate-1", deadline_ms=1000).result(2)
    assert hydrated.applied
    recording_path = Path.cwd() / "Program recording.mp4"
    recording = engine.start_program_recording(
        ProgramRecordingRequest(
            path=recording_path,
            width=snapshot.document.output(BusId.VIRTUAL_CAMERA).video_format.width,
            height=snapshot.document.output(BusId.VIRTUAL_CAMERA).video_format.height,
            fps_numerator=60,
            fps_denominator=1,
            microphone=AudioDeviceSelection(),
            system_audio=AudioDeviceSelection(AudioSelectionMode.NONE),
        ),
        request_id="recording-start-1",
        deadline_ms=1000,
    ).result(2)
    assert recording.applied
    assert recording_events[-1].state.status is ProgramRecordingStatus.RECORDING
    changed_audio = engine.set_program_recording_audio(
        AudioDeviceSelection(AudioSelectionMode.NONE),
        AudioDeviceSelection(),
        request_id="recording-audio-1",
        deadline_ms=1000,
    ).result(2)
    assert changed_audio.applied
    preparation = engine.prepare_scene(
        BusId.MEDIA_WINDOWS,
        snapshot.active_scenes[0][1],
        transition=TransitionSpec(TransitionKind.CUT, 0),
        document_revision=snapshot.document.revision,
        request_id="prepare-1",
        sequence=2,
        deadline_ms=1000,
    ).result(2)
    taken = engine.take_prepared(
        preparation,
        request_id="take-1",
        sequence=3,
        deadline_ms=1000,
    ).result(2)
    scene = snapshot.document.scene(snapshot.active_scenes[0][1])
    preview = engine.preview_layer_geometry(
        BusId.MEDIA_WINDOWS,
        scene.id,
        scene.layers[0],
        document_revision=snapshot.document.revision,
        request_id="preview-1",
        sequence=4,
        deadline_ms=1000,
    ).result(2)
    output = engine.set_output_enabled(
        BusId.VIRTUAL_CAMERA,
        True,
        request_id="output-1",
        sequence=5,
        deadline_ms=1000,
    ).result(2)
    window_targets = engine.set_window_targets(
        (),
        request_id="window-targets-1",
        sequence=6,
        deadline_ms=1000,
    ).result(2)

    assert taken.applied
    assert preview.applied
    assert output.document_revision == snapshot.document.revision
    assert window_targets.applied
    assert window_targets.document_revision == snapshot.document.revision
    stopped_recording = engine.stop_program_recording(
        request_id="recording-stop-1",
        deadline_ms=1000,
    ).result(2)
    assert stopped_recording.applied
    assert recording_events[-1].state.status is ProgramRecordingStatus.IDLE
    metrics = engine.metrics
    assert metrics.request_count >= 12
    assert metrics.latency_sample_count >= 12
    assert 0 <= metrics.latency_p50_ms <= metrics.latency_p95_ms <= metrics.latency_maximum_ms
    engine.stop()
    _wait_until(lambda: engine.health.status is SceneEngineStatus.STOPPED)


def test_subprocess_engine_does_not_kill_a_healthy_long_running_command() -> None:
    engine = _engine("slow_hydrate")
    engine.start(session_id="integration-session", deadline_ms=2000).result(3)

    hydrated = engine.hydrate(
        _snapshot(),
        request_id="slow-hydrate",
        deadline_ms=1500,
    ).result(2)

    assert hydrated.applied
    assert engine.health.status is SceneEngineStatus.READY
    assert engine.health.restart_count == 0
    engine.stop()


def test_subprocess_engine_restarts_after_a_child_crash(tmp_path: Path) -> None:
    marker = tmp_path / "first-generation-crashed"
    engine = _engine("crash_first", str(marker))
    ready_generations: list[str] = []

    def on_event(event: object) -> None:
        if isinstance(event, EngineHealthEvent) and event.health.status is SceneEngineStatus.READY:
            ready_generations.append(event.health.process_generation)

    engine.subscribe(on_event)
    engine.start(session_id="integration-session", deadline_ms=2000).result(3)
    _wait_until(lambda: len(set(ready_generations)) >= 2, timeout=4)

    snapshot = _snapshot()
    assert engine.hydrate(snapshot, request_id="hydrate-after-restart", deadline_ms=1000).result(2)
    assert engine.health.restart_count == 1
    engine.stop()


def test_subprocess_engine_stops_automatic_crash_loop_at_restart_limit() -> None:
    engine = _engine("crash_after_hello")
    ready_generations: list[str] = []

    def on_event(event: object) -> None:
        if isinstance(event, EngineHealthEvent) and event.health.status is SceneEngineStatus.READY:
            ready_generations.append(event.health.process_generation)

    engine.subscribe(on_event)
    engine.start(session_id="integration-session", deadline_ms=2000).result(3)
    _wait_until(
        lambda: (
            engine.health.status is SceneEngineStatus.FAILED and engine.health.restart_count == 2
        ),
        timeout=4,
    )

    assert len(set(ready_generations)) == 3


def test_subprocess_engine_counts_malformed_unsolicited_events() -> None:
    engine = _engine("malformed_event")

    engine.start(session_id="integration-session", deadline_ms=2000).result(3)
    _wait_until(lambda: engine.health.status is SceneEngineStatus.FAILED, timeout=4)

    assert engine.metrics.protocol_error_count >= 1
    engine.stop()


def test_subprocess_engine_expires_unanswered_requests() -> None:
    engine = _engine("ignore_prepare")
    engine.start(session_id="integration-session", deadline_ms=2000).result(3)
    snapshot = _snapshot()
    engine.hydrate(snapshot, request_id="hydrate-1", deadline_ms=1000).result(2)

    future = engine.prepare_scene(
        BusId.MEDIA_WINDOWS,
        snapshot.active_scenes[0][1],
        transition=TransitionSpec(TransitionKind.CUT, 0),
        document_revision=snapshot.document.revision,
        request_id="prepare-timeout",
        sequence=2,
        deadline_ms=100,
    )
    with pytest.raises(SceneEngineRequestTimeoutError):
        future.result(2)
    assert engine.health.status is SceneEngineStatus.READY
    assert engine.metrics.timeout_count == 1
    engine.stop()


def test_subprocess_engine_surfaces_command_rejection_without_restarting() -> None:
    engine = _engine("reject_prepare")
    engine.start(session_id="integration-session", deadline_ms=2000).result(3)
    snapshot = _snapshot()
    engine.hydrate(snapshot, request_id="hydrate-1", deadline_ms=1000).result(2)

    future = engine.prepare_scene(
        BusId.MEDIA_WINDOWS,
        snapshot.active_scenes[0][1],
        transition=TransitionSpec(TransitionKind.CUT, 0),
        document_revision=snapshot.document.revision,
        request_id="prepare-rejected",
        sequence=2,
        deadline_ms=1000,
    )
    with pytest.raises(SceneEngineCommandRejectedError) as error:
        future.result(2)
    assert error.value.error_code == "source_unavailable"
    assert engine.health.status is SceneEngineStatus.READY
    assert engine.health.restart_count == 0
    assert engine.metrics.rejected_count == 1
    engine.stop()


def test_rejected_hydration_does_not_advance_the_applied_document_revision() -> None:
    engine = _engine("reject_hydrate")
    engine.start(session_id="integration-session", deadline_ms=2000).result(3)
    document = _document().with_revision(7)
    snapshot = _snapshot(document=document, enabled=False)

    rejected = engine.hydrate(
        snapshot,
        request_id="hydrate-rejected",
        deadline_ms=1000,
    ).result(2)
    output = engine.set_output_enabled(
        BusId.VIRTUAL_CAMERA,
        True,
        request_id="output-after-rejection",
        sequence=2,
        deadline_ms=1000,
    ).result(2)

    assert not rejected.applied
    assert rejected.document_revision == 7
    assert output.document_revision == 0
    engine.stop()


def test_subprocess_engine_returns_a_typed_transition_fallback() -> None:
    engine = _engine("transition_fallback")
    engine.start(session_id="integration-session", deadline_ms=2000).result(3)
    snapshot = _snapshot()
    engine.hydrate(snapshot, request_id="hydrate-1", deadline_ms=1000).result(2)

    preparation = engine.prepare_scene(
        BusId.VIRTUAL_CAMERA,
        snapshot.active_scenes[1][1],
        transition=TransitionSpec(TransitionKind.DISSOLVE, 350),
        document_revision=snapshot.document.revision,
        request_id="prepare-1",
        sequence=2,
        deadline_ms=1000,
    ).result(2)

    assert preparation.transition == TransitionSpec(TransitionKind.CUT, 0)
    assert preparation.fallback_applied
    assert preparation.fallback_reason == "transition_pipeline_unavailable"
    assert (
        engine.take_prepared(
            preparation,
            request_id="take-1",
            sequence=3,
            deadline_ms=1000,
        )
        .result(2)
        .applied
    )
    engine.stop()


def test_hydrating_another_document_replaces_the_command_revision() -> None:
    engine = _engine()
    engine.start(session_id="integration-session", deadline_ms=2000).result(3)
    older_profile = replace(_document(), document_id="older-profile", revision=7)
    newer_profile = replace(_document(), document_id="newer-profile", revision=0)

    for sequence, document in enumerate((older_profile, newer_profile), start=1):
        snapshot = _snapshot(sequence, document=document)
        assert (
            engine.hydrate(
                snapshot,
                request_id=f"hydrate-profile-{sequence}",
                deadline_ms=1000,
            )
            .result(2)
            .applied
        )

    output = engine.set_output_enabled(
        BusId.VIRTUAL_CAMERA,
        True,
        request_id="output-after-profile-switch",
        sequence=3,
        deadline_ms=1000,
    ).result(2)

    assert output.document_revision == newer_profile.revision
    engine.stop()


def test_subprocess_engine_force_terminates_a_sidecar_that_hangs_on_stop() -> None:
    engine = _engine("ignore_stop")
    engine.start(session_id="integration-session", deadline_ms=2000).result(3)

    engine.stop()

    assert engine.health.status is SceneEngineStatus.STOPPED
    assert engine._supervisor is None


def test_subprocess_engine_stop_does_not_signal_a_child_already_shutting_down(monkeypatch):
    engine = _engine("ignore_stop", stop_timeout_ms=100)
    terminate_entered = Event()
    finish_terminate = Event()
    terminate_calls: list[None] = []
    engine.start(session_id="single-shutdown-owner", deadline_ms=2000).result(3)
    process = engine._current_process()
    assert process is not None
    terminate = process.terminate

    def delayed_terminate():
        terminate_calls.append(None)
        if len(terminate_calls) == 1:
            terminate_entered.set()
            finish_terminate.wait(3)
        terminate()

    monkeypatch.setattr(process, "terminate", delayed_terminate)
    try:
        stopper = Thread(target=engine.stop, daemon=True)
        stopper.start()
        assert terminate_entered.wait(2)
        engine.stop()
        stopper.join(timeout=2)
        assert not stopper.is_alive()
        assert len(terminate_calls) == 1
    finally:
        finish_terminate.set()
        process.wait(timeout=3)
        engine.stop()
    assert len(terminate_calls) == 1


def test_subprocess_engine_allows_bounded_clean_sidecar_shutdown(tmp_path: Path) -> None:
    marker = tmp_path / "clean-stop.marker"
    engine = _engine("slow_clean_stop", str(marker))
    engine.start(session_id="integration-session", deadline_ms=2000).result(3)

    engine.stop()

    assert engine.health.status is SceneEngineStatus.STOPPED
    assert engine._supervisor is None
    assert marker.read_text(encoding="utf-8") == "clean"


def test_subprocess_engine_drains_stdout_without_dispatching_shutdown_events() -> None:
    engine = _engine("write_on_stop")
    events = []
    engine.subscribe(events.append)
    try:
        engine.start(session_id="shutdown-drain", deadline_ms=2000).result(3)
        process = engine._current_process()
        assert process is not None
    finally:
        engine.stop()
    assert process.returncode == 0
    assert not any(isinstance(event, SourceHealthEvent) for event in events)


def test_subprocess_engine_listener_can_stop_and_leave_stdout_available_for_drain() -> None:
    engine = _engine("write_on_listener_stop")
    listener_returned = Event()
    source_ids: list[str] = []

    def stop_from_reader(event):
        if isinstance(event, SourceHealthEvent):
            source_ids.append(event.source_id)
            if event.source_id == "trigger-stop":
                engine.stop()
                listener_returned.set()

    engine.subscribe(stop_from_reader)
    try:
        engine.start(session_id="listener-stop", deadline_ms=2000).result(3)
        process = engine._current_process()
        assert process is not None
        assert engine.set_content_presentation(
            0, source_kind=ContentSourceKind.IDLE, request_id="trigger-stop", sequence=1, document_revision=0, deadline_ms=1000,
        ).result(2).applied
        assert listener_returned.wait(3)
        assert process.wait(timeout=3) == 0
        _wait_until(lambda: engine.health.status is SceneEngineStatus.STOPPED)
        assert source_ids == ["trigger-stop"]
    finally:
        engine.stop()


def test_subprocess_engine_can_stop_cleanly_during_handshake(tmp_path: Path) -> None:
    marker = tmp_path / "hello-received"
    engine = _engine("wait_for_eof_before_hello_ack", str(marker))
    startup = engine.start(session_id="stop-during-handshake", deadline_ms=2000)
    try:
        _wait_until(marker.exists)
        process = engine._current_process()
        assert process is not None
        engine.stop()
        assert process.returncode == 0
        assert engine.health.status is SceneEngineStatus.STOPPED
        with pytest.raises(SceneEngineProcessError, match="stopped"):
            startup.result(timeout=2)
    finally:
        engine.stop()


def _wait_until(predicate, *, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition was not reached before timeout")


@pytest.mark.parametrize("kind", list(ContentSourceKind))
def test_content_source_kinds_roundtrip_through_prepare_and_take(kind):
    engine = _engine()
    try:
        engine.start(session_id="integration-session", deadline_ms=2000).result(3)
        snapshot = _snapshot()
        engine.hydrate(snapshot, request_id="hydrate-content-kind", deadline_ms=1000).result(2)
        prepared = engine.prepare_scene(
            BusId.MEDIA_WINDOWS, CONTENT_SCENE_ID,
            transition=TransitionSpec(TransitionKind.DISSOLVE, 350),
            document_revision=snapshot.document.revision,
            request_id="prepare-content-kind", sequence=2, deadline_ms=1000,
            content_media_epoch=41, content_source_kind=kind,
        ).result(2)
        assert prepared.bus_id is BusId.MEDIA_WINDOWS
        assert prepared.scene_id == CONTENT_SCENE_ID
        taken = engine.take_prepared(
            prepared, request_id="take-content-kind", sequence=3, deadline_ms=1000,
        ).result(2)
        assert taken.applied
    finally:
        engine.stop()


@pytest.mark.parametrize("slot", [0, 2])
def test_media_source_lease_ends_when_the_source_retires_or_its_process_exits(slot):
    engine = _engine("media_lifetime")
    retired = Event()
    second_released = Event()
    try:
        engine.start(session_id="media-lifetime", deadline_ms=2000).result(3)
        assert engine.open_media(
            "first.mp4", is_local_file=True, request_id="open-1", deadline_ms=1000,
            slot=slot, source_released=retired.set,
        )[1].result(2).applied

        assert engine.control_media(
            MediaControlAction.STOP, request_id="stop-1", deadline_ms=1000, slot=slot,
        ).result(2).applied
        assert not retired.is_set()  # transport can still replay this source

        assert engine.control_media(
            MediaControlAction.CLOSE, request_id="close-1", deadline_ms=1000, slot=slot,
        ).result(2).applied
        assert retired.wait(2)

        assert engine.open_media(
            "second.mp4", is_local_file=True, request_id="open-2", deadline_ms=1000,
            source_released=second_released.set,
        )[1].result(2).applied
        assert not second_released.is_set()
    finally:
        engine.stop()
    assert second_released.is_set()


def test_late_media_retirement_does_not_release_an_open_that_reuses_the_request_id():
    engine = _engine("late_media_retirement")
    first_released = Event()
    replacement_released = Event()
    try:
        engine.start(session_id="late-media-retirement", deadline_ms=2000).result(3)
        assert engine.open_media(
            "first.mp4", is_local_file=True, request_id="reused-open", deadline_ms=1000,
            source_released=first_released.set,
        )[1].result(2).applied
        assert engine.control_media(
            MediaControlAction.CLOSE, request_id="close-first", deadline_ms=1000,
        ).result(2).applied
        assert first_released.is_set()

        assert engine.open_media(
            "replacement.mp4", is_local_file=True, request_id="reused-open", deadline_ms=1000,
            source_released=replacement_released.set,
        )[1].result(2).applied
        assert not replacement_released.is_set()

        assert engine.control_media(
            MediaControlAction.CLOSE, request_id="close-replacement", deadline_ms=1000,
        ).result(2).applied
        assert replacement_released.is_set()
    finally:
        engine.stop()


@pytest.mark.parametrize("reply_order", ["before", "after"])
def test_expired_camera_reply_does_not_retire_a_media_open_that_reuses_its_id(reply_order):
    engine = _engine(f"late_camera_{reply_order}_open_ack")
    released = Event()
    try:
        initial = engine.start(session_id="late-camera-reply", deadline_ms=2000).result(3)
        process = engine._current_process()
        assert process is not None
        with pytest.raises(SceneEngineRequestTimeoutError):
            engine.list_local_cameras(request_id="reused", deadline_ms=100).result(2)
        assert engine.open_media(
            "working.mp4", is_local_file=True, request_id="reused", deadline_ms=1000,
            source_released=released.set,
        )[1].result(2).applied

        # A reply to this command follows both replies on the same pipe.
        assert engine.control_media(
            MediaControlAction.STOP, request_id="stop", deadline_ms=1000,
        ).result(2).applied
        assert not released.is_set()
        assert engine.control_media(
            MediaControlAction.CLOSE, request_id="close", deadline_ms=1000,
        ).result(2).applied
        assert released.wait(2)
        assert process.poll() is None
        assert engine.health.process_generation == initial.process_generation
        assert engine.health.restart_count == engine.metrics.protocol_error_count == 0
    finally:
        engine.stop()


def test_media_open_stays_bound_to_its_process_during_restart(monkeypatch):
    engine = _engine("media_lifetime")
    old_send_waiting, resume_old_send = Event(), Event()
    new_send_waiting, resume_new_send = Event(), Event()
    old_lease_released, new_lease_released = Event(), Event()
    write = engine._write

    def delay_open(envelope, *args):
        if envelope.payload.get("path") == "old.mp4":
            old_send_waiting.set()
            assert resume_old_send.wait(8)
        elif envelope.payload.get("path") == "new.mp4":
            new_send_waiting.set()
            assert resume_new_send.wait(8)
        write(envelope, *args)

    monkeypatch.setattr(engine, "_write", delay_open)
    with ThreadPoolExecutor(max_workers=2) as callers:
        try:
            initial = engine.start(session_id="media-rollover", deadline_ms=2000).result(3)
            old_open = callers.submit(
                engine.open_media, "old.mp4", is_local_file=True, request_id="open",
                deadline_ms=10_000, source_released=old_lease_released.set,
            )
            assert old_send_waiting.wait(3)

            with pytest.raises(SceneEngineProcessError):
                engine.open_media(
                    "crash.mp4", is_local_file=True, request_id="crash", deadline_ms=3000,
                )[1].result(4)
            assert old_lease_released.wait(3)
            _wait_until(
                lambda: engine.health.status is SceneEngineStatus.READY
                and engine.health.process_generation != initial.process_generation,
                timeout=4,
            )
            replacement_generation = engine.health.process_generation

            # The replacement may reuse the ID after the original process exits.
            new_open = callers.submit(
                engine.open_media, "new.mp4", is_local_file=True, request_id="open",
                deadline_ms=10_000, source_released=new_lease_released.set,
            )
            assert new_send_waiting.wait(3)
            resume_old_send.set()
            with pytest.raises(SceneEngineProcessError):
                old_open.result(3)[1].result(3)
            resume_new_send.set()

            assert new_open.result(3)[1].result(3).applied
            assert not new_lease_released.is_set()
            assert engine.control_media(
                MediaControlAction.CLOSE, request_id="close", deadline_ms=1000,
            ).result(2).applied
            assert new_lease_released.wait(2)
            assert engine.health.process_generation == replacement_generation
        finally:
            resume_old_send.set()
            resume_new_send.set()
            engine.stop()


@pytest.mark.parametrize("shutdown", ["stop", "restart"])
def test_media_source_lease_is_retired_after_a_late_process_exit(monkeypatch, shutdown):
    mode = "media_lifetime_ignore_stop" if shutdown == "stop" else "media_lifetime"
    engine = _engine(mode)
    released, kill_requested = Event(), Event()
    release_exit_codes: list[int | None] = []
    replacement_released = Event()
    initial = engine.start(session_id="late-exit", deadline_ms=2000).result(3)
    process = engine._current_process()
    assert process is not None
    kill = process.kill

    def record_release():
        release_exit_codes.append(process.poll())
        released.set()

    # Keep only the original child alive through both escalation waits.
    monkeypatch.setattr(process, "terminate", lambda: None)
    monkeypatch.setattr(process, "kill", kill_requested.set)
    try:
        assert engine.open_media(
            "old.mp4", is_local_file=True, request_id="old-open", deadline_ms=1000,
            source_released=record_release,
        )[1].result(2).applied

        if shutdown == "stop":
            stopper = Thread(target=engine.stop, daemon=True)
            stopper.start()
            stopper.join(timeout=4)
            assert not stopper.is_alive()
            assert engine.health.status is SceneEngineStatus.STOPPED
        else:
            engine._mark_generation_failed(initial.process_generation)
            _wait_until(
                lambda: engine.health.status is SceneEngineStatus.READY
                and engine.health.process_generation != initial.process_generation,
                timeout=4,
            )
            replacement_generation = engine.health.process_generation
            assert engine.open_media(
                "replacement.mp4", is_local_file=True, request_id="replacement-open",
                deadline_ms=1000, source_released=replacement_released.set,
            )[1].result(2).applied

        assert kill_requested.is_set()
        assert process.poll() is None
        assert not released.is_set()
        kill()
        assert released.wait(3)
        assert process.returncode is not None
        assert release_exit_codes == [process.returncode]
        _wait_until(
            lambda: all(
                stream is not None and stream.closed
                for stream in (process.stdin, process.stdout, process.stderr)
            )
        )
        if shutdown == "restart":
            assert not replacement_released.is_set()
            assert engine.control_media(
                MediaControlAction.CLOSE, request_id="replacement-close", deadline_ms=1000,
            ).result(2).applied
            assert replacement_released.wait(2)
            assert engine.health.process_generation == replacement_generation
    finally:
        if process.poll() is None:
            kill()
        process.wait(timeout=3)
        engine.stop()


def test_rejected_media_open_retires_the_source_in_the_same_process():
    engine = _engine("media_lifetime")
    released = Event()
    try:
        initial = engine.start(session_id="media-rejection", deadline_ms=2000).result(3)
        process = engine._current_process()
        assert process is not None
        result = engine.open_media(
            "reject.mp4", is_local_file=True, request_id="rejected-open", deadline_ms=1000,
            source_released=released.set,
        )[1].result(2)
        assert not result.applied
        assert result.error_code == "media_open_failed"
        assert released.wait(2)
        assert process.poll() is None
        assert engine.open_media(
            "working.mp4", is_local_file=True, request_id="rejected-open", deadline_ms=1000,
        )[1].result(2).applied
        assert engine.health.status is SceneEngineStatus.READY
        assert engine.health.process_generation == initial.process_generation
        assert engine.health.restart_count == 0
        assert engine.metrics.protocol_error_count == 0
    finally:
        engine.stop()


@pytest.mark.parametrize("path", ["unavailable.mp4", "expired.mp4"])
def test_late_open_rejection_without_a_decoder_retires_its_own_lease(path):
    engine = _engine("media_lifetime")
    released = Event()
    try:
        initial = engine.start(session_id="late-open-rejection", deadline_ms=2000).result(3)
        _, opening = engine.open_media(
            path, is_local_file=True, request_id="open", deadline_ms=100,
            source_released=released.set,
        )
        with pytest.raises(SceneEngineRequestTimeoutError):
            opening.result(2)
        assert not released.is_set()
        assert engine.control_media(
            MediaControlAction.STOP, request_id="stop", deadline_ms=1000,
        ).result(2).applied
        assert released.is_set()
        assert engine.health.process_generation == initial.process_generation
        assert engine.health.restart_count == engine.metrics.protocol_error_count == 0
    finally:
        engine.stop()


@pytest.mark.parametrize("path", ["unavailable.mp4", "expired.mp4"])
def test_cancelling_open_during_rejection_leaves_the_same_process_ready(path):
    engine = _engine("media_lifetime")
    cancellations = []

    def release():
        cancellations.append(opening.cancel())

    try:
        initial = engine.start(session_id="cancel-media-open", deadline_ms=2000).result(3)
        process = engine._current_process()
        assert process is not None
        _, opening = engine.open_media(
            path, is_local_file=True, request_id="open", deadline_ms=4000,
            source_released=release,
        )
        # The fixture sends the OPEN rejection before this command's ACK.
        assert engine.control_media(
            MediaControlAction.STOP, request_id="stop", deadline_ms=2000,
        ).result(3).applied
        assert opening.cancelled()
        assert cancellations == [True]
        # A rejected OPEN can be reused without restarting the sidecar.
        assert engine.open_media(
            "working.mp4", is_local_file=True, request_id="open", deadline_ms=1000,
        )[1].result(2).applied
        assert process.poll() is None
        assert engine.health.process_generation == initial.process_generation
        assert engine.health.restart_count == engine.metrics.protocol_error_count == 0
    finally:
        engine.stop()


@pytest.mark.parametrize(("request_id", "deadline_ms"), [
    ("", 1000), ("bad id", 1000), ("a" * 257, 1000), ("valid", 2**63),
])
def test_invalid_media_open_envelope_releases_without_sending_a_command(
    request_id, deadline_ms, monkeypatch,
):
    engine = _engine("media_lifetime")
    released = []
    try:
        engine.start(session_id="invalid-open", deadline_ms=2000).result(3)
        sent = []
        write = engine._write

        def record_write(envelope, process):
            if envelope.message_type == "open_media":
                sent.append(envelope)
            return write(envelope, process)

        monkeypatch.setattr(engine, "_write", record_write)
        _, opening = engine.open_media(
            "clip.mp4", is_local_file=True, request_id=request_id, deadline_ms=deadline_ms,
            source_released=lambda: released.append(True),
        )
        with pytest.raises(ValueError, match="request id|deadline"):
            opening.result(2)
        assert released == [True]
        assert sent == []
    finally:
        engine.stop()


def test_media_open_releases_the_source_if_the_process_crashes():
    engine = _engine("media_lifetime")
    released = Event()
    try:
        engine.start(session_id="media-failure", deadline_ms=2000).result(3)
        _, result = engine.open_media(
            "crash.mp4", is_local_file=True, request_id="open-1", deadline_ms=1000,
            source_released=released.set,
        )
        with pytest.raises(SceneEngineProcessError):
            result.result(3)
        assert released.wait(2)
    finally:
        engine.stop()
