from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

import pytest

import solin.main_window as main_window
from solin.core.scenes.model import BusId
from solin.core.scenes.output_health import OutputHealth, OutputHealthStatus
from solin.core.scenes.recording import (
    ProgramRecordingState,
    ProgramRecordingStatus,
    SceneRecordingConfig,
)
from solin.main_window import (
    MainWindow,
    _native_scene_routing_supported,
    _use_native_media_presentation,
)


@pytest.mark.parametrize(
    ("platform", "supported"),
    [("windows", True), ("xcb", True), ("wayland", False), ("cocoa", True), ("offscreen", False)],
)
def test_scene_routing_accepts_direct_displays_and_cocoa_surface_delivery(monkeypatch, platform, supported):
    monkeypatch.setattr(
        "PySide6.QtGui.QGuiApplication.platformName", staticmethod(lambda: platform)
    )
    assert _native_scene_routing_supported() is supported


def test_every_media_surface_uses_native_presentation_for_visual_content() -> None:
    assert _use_native_media_presentation(
        native_window_routing_ready=True,
        raw_visual=True,
    )
    assert not _use_native_media_presentation(
        native_window_routing_ready=True,
        raw_visual=False,
    )
    assert not _use_native_media_presentation(
        native_window_routing_ready=False,
        raw_visual=True,
    )


class _ProjectionBar:
    def __init__(self, *, requested: bool) -> None:
        self.native_video_output_requested = requested
        self.native_video_output_surface = object()
        self.active_states: list[bool] = []

    def set_native_video_output_active(self, active: bool) -> None:
        self.active_states.append(active)


class _SceneRuntime:
    native_window_routing_ready = True

    def __init__(self) -> None:
        self.targets = ()

    def set_window_targets(self, targets) -> None:
        self.targets = targets


def _native_preview_host(*, requested: bool):
    projection_bar = _ProjectionBar(requested=requested)
    runtime = _SceneRuntime()
    host = SimpleNamespace(
        _native_window_output_suppressed=False,
        projection_session=SimpleNamespace(
            state={"type": "video", "is_audio": False},
            projection_windows=(),
            all_windows=lambda: (),
        ),
        proj_bar=projection_bar,
        scene_runtime=runtime,
        _native_window_target=(
            lambda surface, target_id, bus_id: (surface, target_id, bus_id)
        ),
        _projection_targets=SimpleNamespace(
            restore_state_to_window=lambda _window: None,
        ),
    )
    return host, projection_bar, runtime


@pytest.mark.parametrize("kind", ["video", "browser", "timer"])
def test_operator_preview_uses_the_media_windows_bus(monkeypatch, kind) -> None:
    monkeypatch.setattr(main_window, "_native_scene_routing_supported", lambda: True)
    host, projection_bar, runtime = _native_preview_host(requested=True)
    host.projection_session.state["type"] = kind

    MainWindow._reconcile_native_scene_surfaces(cast(MainWindow, host))

    assert projection_bar.active_states == [True]
    assert runtime.targets == (
        (
            projection_bar.native_video_output_surface,
            "media-control-video",
            BusId.MEDIA_WINDOWS,
        ),
    )


def test_operator_video_output_keeps_qt_fallback_without_native_routing(
    monkeypatch,
) -> None:
    monkeypatch.setattr(main_window, "_native_scene_routing_supported", lambda: False)
    host, projection_bar, runtime = _native_preview_host(requested=True)

    MainWindow._reconcile_native_scene_surfaces(cast(MainWindow, host))

    assert projection_bar.active_states == [False]
    assert runtime.targets == ()


@pytest.mark.parametrize("failed_host", ["physical", "auxiliary", "operator"])
def test_unavailable_native_presenter_isolated_to_its_host(monkeypatch, caplog, failed_host):
    monkeypatch.setattr(main_window, "_native_scene_routing_supported", lambda: True)
    host, projection_bar, runtime = _native_preview_host(requested=True)

    class Window:
        def __init__(self):
            self.native_output_active = False
            self.native_video_surface = object()

        def set_native_output_active(self, active):
            self.native_output_active = active

    physical, healthy, auxiliary = Window(), Window(), Window()
    windows = {"physical": physical, "auxiliary": auxiliary}
    failed_surface = (projection_bar.native_video_output_surface if failed_host == "operator"
                      else windows[failed_host].native_video_surface)
    restored = []
    host.notifications = Mock()
    host.tr = lambda value: value
    host.projection_session.projection_windows = (physical, healthy)
    host.projection_session.all_windows = lambda: (physical, healthy, auxiliary)
    host._projection_targets.restore_state_to_window = restored.append

    def target(surface, target_id, bus_id):
        if surface is failed_surface:
            raise RuntimeError("Cocoa graphics allocation failed")
        return surface, target_id, bus_id

    host._native_window_target = target

    MainWindow._reconcile_native_scene_surfaces(cast(MainWindow, host))

    assert len(runtime.targets) == 3
    assert all(target[0] is not failed_surface for target in runtime.targets)
    assert any(target[0] is healthy.native_video_surface for target in runtime.targets)
    if failed_host == "operator":
        assert projection_bar.active_states[-1] is False
        assert restored == []
    else:
        assert not windows[failed_host].native_output_active
        assert restored == [windows[failed_host]]
    host.notifications.error.assert_called_once()
    assert "Cocoa graphics allocation failed" in caplog.text

    # A later topology update can restore the host without suppressing native
    # routing for the rest of the session.
    failed_surface = None
    MainWindow._reconcile_native_scene_surfaces(cast(MainWindow, host))
    assert len(runtime.targets) == 4
    assert physical.native_output_active and auxiliary.native_output_active
    assert projection_bar.active_states[-1] is True
    host.notifications.error.assert_called_once()


def test_losing_native_routing_restores_the_existing_window_in_place(monkeypatch) -> None:
    monkeypatch.setattr(main_window, "_native_scene_routing_supported", lambda: True)
    host, _projection_bar, runtime = _native_preview_host(requested=False)
    runtime.native_window_routing_ready = False
    restored: list[object] = []

    class Window:
        native_output_active = True
        native_video_surface = object()

        def set_native_output_active(self, active: bool) -> None:
            self.native_output_active = active

    window = Window()
    host.projection_session = SimpleNamespace(
        state={"type": "image"},
        projection_windows=(window,),
        all_windows=lambda: (window,),
    )
    host._projection_targets = SimpleNamespace(
        restore_state_to_window=restored.append,
    )

    MainWindow._reconcile_native_scene_surfaces(cast(MainWindow, host))

    assert not window.native_output_active
    assert runtime.targets == ()
    assert restored == [window]


def test_audio_only_projection_keeps_the_native_idle_route_stable(monkeypatch) -> None:
    monkeypatch.setattr(main_window, "_native_scene_routing_supported", lambda: True)
    host, _projection_bar, runtime = _native_preview_host(requested=False)
    restored: list[object] = []

    class Window:
        native_output_active = True
        native_video_surface = object()

        def set_native_output_active(self, active: bool) -> None:
            self.native_output_active = active

    window = Window()
    host.projection_session = SimpleNamespace(
        state={"type": "video", "is_audio": True},
        projection_windows=(window,),
        all_windows=lambda: (window,),
    )
    host._projection_targets = SimpleNamespace(
        restore_state_to_window=restored.append,
    )

    MainWindow._reconcile_native_scene_surfaces(cast(MainWindow, host))

    assert window.native_output_active
    assert runtime.targets == (
        (window.native_video_surface, "media-window-0", BusId.MEDIA_WINDOWS),
    )
    assert restored == []


def test_audio_only_demand_does_not_republish_a_stale_video_frame() -> None:
    class Frame:
        def isValid(self) -> bool:
            return True

    enabled: list[bool] = []
    submitted: list[object] = []
    frame = Frame()
    host = SimpleNamespace(
        _content_frame_ingress=SimpleNamespace(set_enabled=enabled.append),
        _program_content=SimpleNamespace(
            refresh=lambda: None,
            submit_frame=submitted.append,
        ),
        projection_session=SimpleNamespace(
            state={"type": "video", "is_audio": True},
            state_type="video",
        ),
        media_ctrl=SimpleNamespace(
            video_sink=SimpleNamespace(videoFrame=lambda: frame),
        ),
    )

    MainWindow._on_content_ingress_demand_changed(cast(MainWindow, host), True)

    assert enabled == [True]
    assert submitted == []


def test_active_program_recording_blocks_normal_window_close() -> None:
    warnings: list[tuple[str, str]] = []
    host = SimpleNamespace(
        _program_recording=SimpleNamespace(
            busy=True, state=SimpleNamespace(waiting_for_microphone_access=False),
        ),
        notifications=SimpleNamespace(
            warning=lambda message, *, dedupe_key: warnings.append(
                (message, dedupe_key)
            )
        ),
        tr=lambda text: text,
    )

    assert MainWindow.confirm_close(cast(MainWindow, host)) is False
    assert warnings == [
        (
            "Stop recording before closing Solin.",
            "program-recording-blocks-close",
        )
    ]


def test_idle_program_recording_does_not_block_normal_window_close() -> None:
    host = SimpleNamespace(
        _program_recording=SimpleNamespace(busy=False),
        talk_theme_widget=SimpleNamespace(confirm_close=lambda: True),
    )

    assert MainWindow.confirm_close(cast(MainWindow, host)) is True


@pytest.mark.parametrize("editor_result", ["approved", "vetoed", "recording_started"])
def test_window_close_cancels_only_an_approved_microphone_wait(editor_result) -> None:
    recording = SimpleNamespace(
        busy=True,
        state=ProgramRecordingState(
            status=ProgramRecordingStatus.STARTING,
            active_config=SceneRecordingConfig(),
            waiting_for_microphone_access=True,
        ),
        stop=Mock(),
    )

    def confirm_editor():
        if editor_result == "recording_started":
            recording.state = SimpleNamespace(waiting_for_microphone_access=False)
        return editor_result != "vetoed"

    host = SimpleNamespace(
        _program_recording=recording,
        talk_theme_widget=SimpleNamespace(confirm_close=confirm_editor),
        notifications=SimpleNamespace(warning=Mock()),
        tr=lambda text: text,
    )

    assert MainWindow.confirm_close(cast(MainWindow, host)) is (editor_result == "approved")
    assert recording.stop.call_count == (editor_result == "approved")
    assert host.notifications.warning.call_count == (editor_result == "recording_started")


def test_recording_failure_only_claims_a_partial_file_when_one_exists(
    tmp_path,
) -> None:
    errors: list[str] = []
    host = SimpleNamespace(
        _last_program_recording_status=ProgramRecordingStatus.IDLE,
        notifications=SimpleNamespace(
            error=lambda message, **_kwargs: errors.append(message)
        ),
        tr=lambda text: text,
    )
    output_path = tmp_path / "Solin recording.mp4"

    MainWindow._on_program_recording_state_changed(
        cast(MainWindow, host),
        ProgramRecordingState(
            status=ProgramRecordingStatus.FAILED,
            output_path=output_path,
            error_code="recording_failed",
        ),
    )
    output_path.with_suffix(".mp4.part").write_bytes(b"partial")
    host._last_program_recording_status = ProgramRecordingStatus.IDLE
    MainWindow._on_program_recording_state_changed(
        cast(MainWindow, host),
        ProgramRecordingState(
            status=ProgramRecordingStatus.FAILED,
            output_path=output_path,
            error_code="recording_failed",
        ),
    )

    assert errors == [
        "Recording failed.",
        (
            "Recording failed. The file was preserved at "
            f"{output_path.with_suffix('.mp4.part')}"
        ),
    ]



@pytest.mark.parametrize("error_code", ["idle_media_invalid", "idle_media_unavailable", "engine_not_ready"])
def test_idle_media_failure_notifies_without_loading_scenes(monkeypatch, error_code):
    summaries, notifications = [], []

    def translated_summary(code):
        summaries.append(code)
        return "Translated scene error"

    monkeypatch.setattr(main_window, "scene_engine_error_summary", translated_summary)
    host = SimpleNamespace(
        notifications=SimpleNamespace(
            error=lambda message, *, title, dedupe_key: notifications.append(
                (message, title, dedupe_key)
            ),
        ),
        tr=lambda source: "Translated Scenes" if source == "Scenes" else source,
    )

    MainWindow._on_idle_media_failed(cast(MainWindow, host), error_code)

    assert summaries == [error_code]
    assert notifications == [
        ("Translated scene error", "Translated Scenes", "idle-screen-media-failed")
    ]
    assert not hasattr(host, "scenes_widget")


def test_virtual_camera_notifies_only_once_per_terminal_failure() -> None:
    runtime = SimpleNamespace(
        program_output_enabled=True,
        output_health=lambda _bus: health,
    )
    notifications = Mock()
    host = SimpleNamespace(
        scene_runtime=runtime,
        notifications=notifications,
        _virtual_camera_failure_notified=False,
    )

    for status in OutputHealthStatus:
        health = OutputHealth(
            status, "virtual_camera_unavailable" if status in {
                OutputHealthStatus.RECOVERING, OutputHealthStatus.FAILED,
            } else "",
        )
        MainWindow._on_scene_output_health_changed(cast(MainWindow, host), BusId.VIRTUAL_CAMERA)
        MainWindow._on_scene_output_health_changed(cast(MainWindow, host), BusId.VIRTUAL_CAMERA)

    assert notifications.error.call_count == 1
    # Scene rehydration and intermediate retry states do not represent a new
    # incident while the output has neither recovered nor been stopped.
    for status in (
        OutputHealthStatus.STARTING, OutputHealthStatus.RECOVERING, OutputHealthStatus.FAILED,
    ):
        health = OutputHealth(
            status, "output_no_frames" if status in {
                OutputHealthStatus.RECOVERING, OutputHealthStatus.FAILED,
            } else "", generation=2,
        )
        MainWindow._on_scene_output_health_changed(cast(MainWindow, host), BusId.VIRTUAL_CAMERA)
    assert notifications.error.call_count == 1
    notifications.warning.assert_not_called()
    notifications.success.assert_not_called()
    notifications.information.assert_not_called()

    # A new generation in the same failure does not spam the user. A later
    # failure after recovery is a new incident and must be reported.
    health = OutputHealth(OutputHealthStatus.FAILED, "output_no_frames", generation=2)
    MainWindow._on_scene_output_health_changed(cast(MainWindow, host), BusId.VIRTUAL_CAMERA)
    assert notifications.error.call_count == 1
    health = OutputHealth(OutputHealthStatus.READY, generation=2)
    MainWindow._on_scene_output_health_changed(cast(MainWindow, host), BusId.VIRTUAL_CAMERA)
    health = OutputHealth(OutputHealthStatus.FAILED, "output_no_frames", generation=2)
    MainWindow._on_scene_output_health_changed(cast(MainWindow, host), BusId.VIRTUAL_CAMERA)
    assert notifications.error.call_count == 2
    runtime.program_output_enabled = False
    MainWindow._on_scene_output_health_changed(cast(MainWindow, host), BusId.VIRTUAL_CAMERA)
    assert notifications.error.call_count == 2
    runtime.program_output_enabled = True
    MainWindow._on_scene_output_health_changed(cast(MainWindow, host), BusId.VIRTUAL_CAMERA)
    assert notifications.error.call_count == 3
    assert not hasattr(host, "scenes_widget")


@pytest.mark.parametrize("bus_id", [BusId.MEDIA_WINDOWS, BusId.EDITOR, BusId.VIRTUAL_CAMERA])
@pytest.mark.parametrize("requested", [False, True])
def test_output_failure_notification_respects_output_and_activation(bus_id, requested) -> None:
    notifications = Mock()
    host = SimpleNamespace(
        scene_runtime=SimpleNamespace(
            program_output_enabled=requested,
            output_health=lambda _bus: OutputHealth(
                OutputHealthStatus.FAILED, "output_no_frames",
            ),
        ),
        notifications=notifications,
        _virtual_camera_failure_notified=False,
    )
    MainWindow._on_scene_output_health_changed(cast(MainWindow, host), bus_id)
    assert notifications.error.call_count == int(requested and bus_id is BusId.VIRTUAL_CAMERA)
