from __future__ import annotations

from dataclasses import replace
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace
import time
from contextlib import ExitStack
from unittest.mock import Mock

import pytest

from PySide6.QtCore import Q_ARG, QCoreApplication, QEvent, QMetaObject, QObject, QPoint, QPointF, QSize, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QImage, QMouseEvent
from PySide6.QtQuick import QQuickItem
from PySide6.QtQuickWidgets import QQuickWidget
from PySide6.QtQml import QQmlComponent, QQmlEngine
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from solin.controllers.scene_runtime_controller import SceneRuntimeController
from solin.core.foundation.runtime_paths import ProfilePaths
from solin.core.scenes.engine import (
    EngineHealthEvent,
    LocalCameraDevice,
    LocalCameraDiscovery,
    LocalCameraProbe,
    LocalCameraProbeStatus,
    LocalVideoFormat,
    LocalVideoFrameInterval,
    LocalVideoFrameRateRange,
    LocalVideoResolutionRange,
    SceneEngine,
    SceneEngineAck,
    SceneEngineCapabilities,
    SceneEngineHealth,
    SceneEngineStatus,
    SceneSourcePreview,
    SourceHealthEvent,
    SourceHealthStatus,
)
from solin.core.scenes.ipc_protocol import PROTOCOL_VERSION
from solin.core.scenes.model import BusId, CameraMediaType, Crop, DEFAULT_CAMERA_SOURCE_ID, LocalCameraConfig, NormalizedRect, SceneLayer, SourceDefinition, SourceKind, TransitionKind
from solin.core.scenes.onvif_discovery import (
    OnvifDeviceDetails,
    OnvifDiscoveredCamera,
    OnvifDiscoveryError,
    OnvifMediaProfile,
)
from solin.core.scenes.output_health import OutputHealth, OutputHealthStatus
from solin.core.scenes.presets import CAMERA_SCENE_ID, CONTENT_SCENE_ID, SceneSeedNames
from solin.core.scenes.workspace import LocalCameraConflictError
from solin.core.scenes.recording import (
    AudioDevice,
    AudioDeviceDirection,
    AudioDeviceDiscovery,
    AudioDeviceSelection,
    ProgramRecordingState,
    ProgramRecordingStatus,
    SceneRecordingConfig,
)
from solin.ui.qml.scenes import ScenesEditorWidget
from solin.ui.qml.host import configure_qml_controls_style
from tests.fixtures.editor_source_preview import EditorSourcePreview
from tests._qt import mouse_move, mouse_press, mouse_release, show_and_activate, wait_until
from tests._paths import REPO_ROOT


class _Projection:
    state = {"type": "idle"}
    idle_media_path = ""

    def set_idle_media_path(self, path):
        self.idle_media_path = path

    def subscribe(self, _listener):
        return lambda: None


class _Recording(QObject):
    state_changed = Signal(object)
    audio_devices_changed = Signal(object)
    configuration_changed = Signal(object)
    busy_changed = Signal(bool)

    def __init__(self, directory: Path) -> None:
        super().__init__()
        self.supported = True
        self.state = ProgramRecordingState()
        self.configuration = SceneRecordingConfig()
        self.audio_devices = AudioDeviceDiscovery(
            supported=True,
            ready=True,
            generation=1,
            devices=(
                AudioDevice(
                    "mic",
                    "Room microphone",
                    AudioDeviceDirection.INPUT,
                    True,
                ),
                AudioDevice(
                    "speakers",
                    "Main speakers",
                    AudioDeviceDirection.OUTPUT,
                    True,
                ),
            ),
        )
        self.directory = directory
        self.refresh_count = 0

    @property
    def busy(self) -> bool:
        return self.state.busy

    def toggle(self) -> None:
        self.state = (
            ProgramRecordingState()
            if self.busy
            else ProgramRecordingState(
                status=ProgramRecordingStatus.RECORDING,
                started_at_monotonic=time.monotonic() - 12,
                output_path=self.directory / "recording.mp4",
                active_config=self.configuration,
            )
        )
        self.state_changed.emit(self.state)
        self.busy_changed.emit(self.busy)

    def refresh_audio_devices(self) -> None:
        self.refresh_count += 1

    def set_microphone_selection(self, selection: AudioDeviceSelection) -> None:
        self.configuration = replace(self.configuration, microphone=selection)
        self.configuration_changed.emit(self.configuration)

    def set_system_audio_selection(self, selection: AudioDeviceSelection) -> None:
        self.configuration = replace(self.configuration, system_audio=selection)
        self.configuration_changed.emit(self.configuration)

    def set_output_directory(self, path: Path | None) -> None:
        self.configuration = replace(
            self.configuration,
            output_directory="" if path is None else str(path),
        )
        self.configuration_changed.emit(self.configuration)

    def set_resolution(self, resolution: int) -> None:
        self.configuration = replace(self.configuration, resolution=resolution)
        self.configuration_changed.emit(self.configuration)

    def effective_output_directory(self) -> Path:
        return Path(self.configuration.output_directory) if self.configuration.output_directory else self.directory


def _profile_paths(tmp_path: Path) -> ProfilePaths:
    paths = ProfilePaths.from_roots(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        profile_id="qml-scenes-test",
    )
    paths.ensure_dirs()
    return paths


def _seed_names() -> SceneSeedNames:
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


@pytest.fixture
def scene_editor_factory(request, scene_workspace_factory, monkeypatch):
    # Synthetic camera workflows must never trigger OS permission dialogs.
    from solin.ui.qml.scenes_bridge import ScenesBridge
    monkeypatch.setattr(ScenesBridge, "requestLocalCameraAccess", lambda self: "granted")
    def create(paths: ProfilePaths, *, recording=None, engine_ready=False, source_preview=None,
               camera_device_notifications=None, engine=None):
        cleanup = ExitStack()
        request.addfinalizer(cleanup.close)
        workspace = scene_workspace_factory(paths, seed_names=_seed_names())
        if not workspace.configured_cameras:
            camera = SourceDefinition(
                id=DEFAULT_CAMERA_SOURCE_ID, kind=SourceKind.LOCAL_CAMERA,
                name="Default camera", configuration=LocalCameraConfig(),
            )
            workspace.upsert_camera(camera, add_to_active_document=True)
            workspace.documents.add_layer(CAMERA_SCENE_ID, SceneLayer(
                id="configured-camera-layer", source_id=camera.id, name="Camera",
            ))
        controller = SceneRuntimeController(
            workspace, _Projection(), engine=engine,
            camera_device_notifications=camera_device_notifications,
        )
        controller.set_editor_source_preview = source_preview or EditorSourcePreview()
        cleanup.callback(controller.close)
        if engine_ready:
            controller._set_engine_ready(True)
        widget = ScenesEditorWidget(controller, recording=recording)
        # The editor is a child viewport in production, without a native title
        # bar that Cocoa constrains to the available screen height.
        widget.setWindowFlag(Qt.WindowType.FramelessWindowHint)

        def close_widget() -> None:
            try:
                widget.cleanup()
            finally:
                widget.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                QCoreApplication.processEvents()

        cleanup.callback(close_widget)
        return workspace, controller, widget, cleanup.close

    return create


@pytest.fixture
def native_editor_factory(scene_editor_factory, monkeypatch):
    monkeypatch.setattr("solin.ui.qml.scenes.native_editor_preview_enabled", lambda: True)

    def create(paths, *, engine=None):
        workspace, controller, widget, cleanup = scene_editor_factory(paths, engine=engine)
        if engine is None:
            controller._set_applied_scenes(controller.desired_scenes)
            controller._set_engine_ready(True)
        return workspace, controller, widget, cleanup

    return create


def _find_quick_item(root: QQuickItem, object_name: str) -> QQuickItem | None:
    if root.objectName() == object_name:
        return root
    for child in root.childItems():
        match = _find_quick_item(child, object_name)
        if match is not None:
            return match
    return None


def _wait_until(predicate, timeout_ms: int = 1000) -> bool:
    elapsed = 0
    while elapsed < timeout_ms:
        QCoreApplication.processEvents()
        if predicate():
            return True
        QTest.qWait(10)
        elapsed += 10
    return bool(predicate())


def test_native_editor_preview_accepts_cocoa_when_enabled(monkeypatch):
    from solin.ui.qml.scenes import native_editor_preview_enabled

    monkeypatch.setenv("SOLIN_NATIVE_EDITOR_PREVIEW", "1")
    monkeypatch.setattr("PySide6.QtGui.QGuiApplication.platformName", lambda: "cocoa")
    assert native_editor_preview_enabled()


def test_native_editor_routes_endpoint_and_reconnects_after_presenter_replacement(
    native_editor_factory, tmp_path, monkeypatch,
):
    from solin.widgets.projection.native_surface import NativeVideoSurface

    endpoint = "org.pylibobs.surfaces.editor-first"
    recoveries = []

    def recover(_surface, lost_endpoint):
        nonlocal endpoint
        recoveries.append(lost_endpoint)
        endpoint = "org.pylibobs.surfaces.editor-replacement"
        return True

    monkeypatch.setattr(NativeVideoSurface, "surface_endpoint", property(lambda self: endpoint))
    monkeypatch.setattr(NativeVideoSurface, "recover_surface_connection", recover)
    _, controller, widget, _ = native_editor_factory(_profile_paths(tmp_path))
    widget.resize(1280, 760)
    widget.show()
    widget._on_preview_canvas_rect(30, 40, 640, 360)
    widget._on_preview_scene(CAMERA_SCENE_ID)
    surface = widget._preview_surface
    assert surface is not None
    target = controller._editor_preview_target
    assert target is not None and target.surface_endpoint == endpoint
    assert target.native_handle == 0
    assert target.scene_id == CAMERA_SCENE_ID

    controller.window_target_failed.emit(replace(target, target_id="media-window-0"))
    assert recoveries == []
    controller.window_target_failed.emit(target)
    assert recoveries == [target.surface_endpoint]
    surface.geometry_changed.emit()
    target = controller._editor_preview_target
    assert target is not None and target.surface_endpoint == endpoint
    widget.hide()
    assert controller._editor_preview_target is None


def test_native_editor_allocation_failure_keeps_image_preview_and_allows_recovery(
    native_editor_factory, tmp_path, monkeypatch,
):
    from solin.widgets.projection.native_surface import NativeVideoSurface

    unavailable = True

    def endpoint(_surface):
        if unavailable:
            raise RuntimeError("Cannot allocate native presenter")
        return "org.pylibobs.surfaces.editor-recovered"

    monkeypatch.setattr(NativeVideoSurface, "surface_endpoint", property(endpoint))
    _, controller, widget, _ = native_editor_factory(_profile_paths(tmp_path))
    widget.resize(1280, 760)
    widget.show()
    widget._on_preview_canvas_rect(30, 40, 640, 360)
    widget._on_preview_scene(CAMERA_SCENE_ID)
    assert controller._editor_preview_target is None
    assert not widget._preview_surface.isVisible()
    assert widget._qml.isVisible()

    unavailable = False
    widget._on_preview_canvas_rect(30, 40, 640, 360)
    target = controller._editor_preview_target
    assert target is not None and target.surface_endpoint.endswith("editor-recovered")


def test_native_editor_recovers_from_invalid_handle(native_editor_factory, tmp_path, monkeypatch):
    from solin.widgets.projection.native_surface import NativeVideoSurface

    handle = 0
    monkeypatch.setattr(NativeVideoSurface, "surface_endpoint", property(lambda _: ""))
    monkeypatch.setattr(NativeVideoSurface, "native_handle", property(lambda _: handle))
    _, controller, widget, _ = native_editor_factory(_profile_paths(tmp_path))
    widget.resize(1280, 760)
    widget.show()
    widget._on_preview_canvas_rect(30, 40, 640, 360)
    widget._on_preview_scene(CAMERA_SCENE_ID)
    QTest.qWait(180)
    surface = widget._preview_surface
    assert controller._editor_preview_target is None and surface.isHidden()

    handle = 42
    QApplication.sendEvent(surface, QEvent(QEvent.Type.WinIdChange))
    assert _wait_until(lambda: controller._editor_preview_target is not None)
    assert controller._editor_preview_target.native_handle == handle
    assert surface.isVisible()


def test_native_editor_recovers_when_reopened(native_editor_factory, tmp_path, monkeypatch):
    from solin.widgets.projection.native_surface import NativeVideoSurface

    monkeypatch.setattr(NativeVideoSurface, "surface_endpoint", property(lambda self: ""))
    _, controller, widget, _ = native_editor_factory(_profile_paths(tmp_path))
    widget.resize(1280, 760)
    widget.show()
    widget._on_preview_canvas_rect(30, 40, 640, 360)
    target = controller._editor_preview_target
    assert target is not None

    controller.window_target_failed.emit(target)
    widget._on_preview_canvas_rect(30, 40, 640.2, 360)
    assert controller._editor_preview_target is None
    assert not widget._preview_surface.isVisible() and widget._qml.isVisible()

    widget.hide()
    widget.show()
    assert controller._editor_preview_target is not None
    assert widget._preview_surface.isVisible()


@pytest.mark.parametrize("restart_host", ["visible", "hidden", "empty_canvas"])
def test_native_editor_recovers_after_rehydration(
    native_editor_factory, tmp_path, monkeypatch, restart_host,
):
    from solin.widgets.projection.native_surface import NativeVideoSurface

    engine = Mock(spec=SceneEngine)
    startup = Future()
    engine.start.return_value = startup
    generation = "original"
    revision = 0
    reject_bind = True

    def ack_window_targets(targets, *, request_id, sequence, deadline_ms):
        target_ids = tuple(target.target_id for target in targets) if reject_bind else ()
        future = Future()
        future.set_result(SceneEngineAck(
            request_id, session_id, generation, sequence, revision, not target_ids,
            error_code="window_targets_failed" if target_ids else "",
            failed_target_ids=target_ids, unbound_target_ids=target_ids,
        ))
        return future

    def engine_status(status):
        listener(EngineHealthEvent(SceneEngineHealth(
            status, session_id, generation, None, None, int(generation == "restarted"),
        )))

    def acknowledge_hydration():
        nonlocal revision
        # Hold the hydrate future so READY and a usable graph are separate steps.
        snapshot, = engine.hydrate.call_args.args
        revision = snapshot.document.revision
        hydration.set_result(SceneEngineAck(
            engine.hydrate.call_args.kwargs["request_id"], session_id,
            generation, snapshot.sequence, revision, True,
        ))

    engine.set_window_targets.side_effect = ack_window_targets
    monkeypatch.setattr(NativeVideoSurface, "surface_endpoint", property(lambda self: ""))
    _, controller, widget, _ = native_editor_factory(_profile_paths(tmp_path), engine=engine)
    listener, = engine.subscribe.call_args.args
    widget.resize(1280, 760)
    widget.show()
    assert _wait_until(lambda: widget._qml.rootObject() is not None)
    widget.bridge.reportCanvasRect(30, 40, 640, 360)
    controller.start_engine()
    session_id = engine.start.call_args.kwargs["session_id"]

    hydration = Future()
    engine.hydrate.return_value = hydration
    terminal_failure = Mock()
    controller.window_target_failed.connect(terminal_failure)
    startup.set_result(SceneEngineCapabilities(
        protocol_version=PROTOCOL_VERSION, process_generation=generation,
        local_cameras=False, rtsp_cameras=False, hardware_compositing=True,
        virtual_camera=False, program_recording=False, audio_input_capture=False,
        system_audio_capture=False,
    ))
    acknowledge_hydration()
    assert any(call.args[0] for call in engine.set_window_targets.call_args_list)
    terminal_failure.assert_called_once()
    assert controller._editor_preview_target is None
    assert not widget._preview_surface.isVisible()

    fallback = QImage(2, 2, QImage.Format.Format_RGB32)
    fallback.fill(QColor("red"))
    controller.preview_frame_changed.emit(controller.preview_scene_id, fallback)
    assert widget.bridge.previewAvailable and widget._qml.isVisible()

    engine.set_window_targets.reset_mock()
    controller.operational_state_changed.emit()
    widget._preview_surface.geometry_changed.emit()
    assert not engine.set_window_targets.called

    engine_status(SceneEngineStatus.DEGRADED)
    if restart_host == "hidden":
        widget.hide()
    elif restart_host == "empty_canvas":
        widget.bridge.reportCanvasRect(30, 40, 0, 0)
    generation = "restarted"
    reject_bind = False
    hydration = Future()
    engine.hydrate.return_value = hydration
    engine.set_window_targets.reset_mock()
    engine_status(SceneEngineStatus.READY)
    assert not engine.set_window_targets.called
    assert not widget._preview_surface.isVisible()

    acknowledge_hydration()
    if restart_host == "empty_canvas":
        assert controller._editor_preview_target is None
        widget.bridge.reportCanvasRect(30, 40, 640, 360)
    requested = restart_host != "hidden"
    assert (controller._editor_preview_target is not None) is requested
    assert widget._preview_surface.isVisible() is requested

    # Unrelated lifecycle and geometry notifications must leave the binding alone.
    engine_status(SceneEngineStatus.READY)
    widget._preview_surface.geometry_changed.emit()
    updates = [call.args[0] for call in engine.set_window_targets.call_args_list]
    assert sum(bool(targets) for targets in updates) == int(requested)
    assert not requested or updates[-1]


def test_output_button_tracks_delivery_health_while_toggle_remains_requested(
    scene_editor_factory, tmp_path: Path,
) -> None:
    _, controller, widget, _ = scene_editor_factory(_profile_paths(tmp_path))
    widget.resize(1280, 760)
    widget.show()
    assert widget._qml.status() is QQuickWidget.Status.Ready
    button = widget._qml.rootObject().findChild(QQuickItem, "scenesOutputButton")
    assert button is not None
    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, True)
    QCoreApplication.processEvents()
    assert widget.bridge.virtualCameraEnabled
    assert not button.property("active")

    for status in (OutputHealthStatus.READY, OutputHealthStatus.RECOVERING, OutputHealthStatus.FAILED):
        controller._set_output_health(BusId.VIRTUAL_CAMERA, OutputHealth(
            status, "virtual_camera_unavailable" if status is not OutputHealthStatus.READY else "", 1,
        ))
        QCoreApplication.processEvents()
        assert button.property("active") is (status is OutputHealthStatus.READY)
        assert button.property("stateLabel") == widget.bridge.outputStateLabel
        assert widget.bridge.virtualCameraEnabled
    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, False)
    QCoreApplication.processEvents()
    assert not widget.bridge.virtualCameraEnabled
    assert not button.property("active")
    assert button.property("stateLabel") == widget.bridge.tr("Off")


def test_macos_output_menu_names_the_existing_obs_camera(
    scene_editor_factory, tmp_path, monkeypatch,
):
    monkeypatch.setattr("solin.ui.qml.scenes_bridge.sys.platform", "darwin")
    _, _, widget, _ = scene_editor_factory(_profile_paths(tmp_path))
    menu = widget._qml.rootObject().findChild(QObject, "scenesVirtualCameraMenuItem")
    assert menu is not None
    assert menu.property("text") == "OBS Virtual Camera"


def test_scenes_qml_editor_loads_with_the_real_workspace(
    scene_editor_factory, tmp_path: Path
) -> None:
    workspace, controller, widget, _close_editor = scene_editor_factory(_profile_paths(tmp_path))
    widget.resize(1280, 760)
    widget.show()
    QCoreApplication.processEvents()

    assert widget._qml.status() is QQuickWidget.Status.Ready
    assert widget._qml.rootObject() is not None
    assert widget._qml.rootObject().objectName() == "scenesEditorView"
    assert widget._qml.rootObject().findChild(QQuickItem, "scenesPreviewImage") is not None
    # First-run ships Content + Camera.
    assert widget.bridge.scenesModel.rowCount() == 2
    assert widget.bridge.outputFormatLabel == "1920 × 1080"

    root = widget._qml.rootObject()
    profile_button = root.findChild(QQuickItem, "scenesHeaderProfileButton")
    profile_menu = root.findChild(QObject, "scenesProfileMenu")
    assert profile_button is not None
    assert profile_menu is not None
    profile_button.clicked.emit()
    QCoreApplication.processEvents()
    assert profile_menu.property("visible") is True
    assert profile_menu.property("parent") == profile_button
    assert abs(float(profile_menu.property("x"))) < 2
    assert float(profile_menu.property("y")) >= profile_button.height()
    profile_menu.close()

    transition_button = root.findChild(QQuickItem, "scenesProgramTransitionButton")
    transition_popover = root.findChild(QObject, "scenesProgramTransitionPopover")
    assert transition_button is not None
    assert transition_popover is not None
    transition_button.clicked.emit()
    QCoreApplication.processEvents()
    assert transition_popover.property("visible") is True
    assert transition_popover.property("parent").objectName() == "scenesWorkspace"
    transition_popover.close()

    camera_scene_id = next(
        str(widget.bridge.scenesModel.get(row)["id"])
        for row in range(widget.bridge.scenesModel.rowCount())
        if widget.bridge.scenesModel.get(row)["name"] == "Camera"
    )
    widget.bridge.selectScene(camera_scene_id)
    QCoreApplication.processEvents()
    layer_id = str(widget.bridge.layersModel.get(0)["id"])
    layer_item = _find_quick_item(root, f"scenesCanvasLayer-{layer_id}")
    assert layer_item is not None
    widget.bridge.applyPreciseTransform(
        layer_id,
        {
            "x": 0.2,
            "y": 0.2,
            "width": 0.5,
            "height": 0.5,
            "cropLeft": 0.0,
            "cropTop": 0.0,
            "cropRight": 0.0,
            "cropBottom": 0.0,
            "rotation": 0.0,
        },
    )
    QCoreApplication.processEvents()
    layer_item.setProperty("displayX", 0.6)
    widget.bridge.resetLayerTransform(layer_id)
    QCoreApplication.processEvents()
    assert float(layer_item.property("displayX")) == 0.0
    assert float(layer_item.property("displayWidth")) == 1.0

    widget.resize(1000, 700)
    QCoreApplication.processEvents()
    canvas = widget._qml.rootObject().findChild(QObject, "scenesCanvas")
    assert canvas is not None
    assert canvas.property("width") > 300


def test_precise_transform_constructs_without_bridge_warnings(qt_object_owner) -> None:
    configure_qml_controls_style()
    engine = QQmlEngine(qt_object_owner)
    engine.setOutputWarningsToStandardError(False)
    warnings = []
    engine.warnings.connect(lambda errors: warnings.extend(error.toString() for error in errors))
    component = QQmlComponent(engine, QUrl.fromLocalFile(str(
        REPO_ROOT / "src/solin/qml/Solin/ScenesTransformDialog.qml",
    )), engine)
    assert component.status() == QQmlComponent.Status.Ready, component.errorString()
    dialog = component.create()
    assert dialog is not None, component.errorString()
    dialog.setParent(engine)
    QCoreApplication.processEvents()
    assert not warnings, "\n".join(warnings)


@pytest.fixture
def precise_transform_editor(scene_editor_factory, tmp_path):
    _, controller, widget, _close = scene_editor_factory(_profile_paths(tmp_path))
    layer = controller.document.scene(widget.bridge.selectedSceneId).layers[0]
    widget.bridge.selectLayer(layer.id)
    widget.resize(1000, 760)
    widget.show()
    QCoreApplication.processEvents()
    assert widget._qml.status() is QQuickWidget.Status.Ready
    dialog = widget._qml.rootObject().findChild(QObject, "scenesTransformDialog")
    assert dialog is not None
    return controller, widget, dialog


@pytest.mark.parametrize("rect", [
    NormalizedRect(x=-1.48, y=-0.25, width=1.5, height=0.5),
    NormalizedRect(x=0.123456789, y=-0.000012345, width=0.001234567, height=0.009876543),
    NormalizedRect(x=NormalizedRect.MINIMUM_POSITION, y=NormalizedRect.MAXIMUM_POSITION,
                   width=NormalizedRect.MINIMUM_SIZE, height=NormalizedRect.MAXIMUM_SIZE),
    NormalizedRect(x=NormalizedRect.MAXIMUM_POSITION, y=NormalizedRect.MINIMUM_POSITION,
                   width=NormalizedRect.MAXIMUM_SIZE, height=NormalizedRect.MINIMUM_SIZE),
], ids=["off-canvas", "sub-percent", "model-limits", "opposite-model-limits"])
def test_precise_transform_open_save_preserves_unedited_geometry(
    precise_transform_editor, rect: NormalizedRect,
) -> None:
    controller, widget, dialog = precise_transform_editor
    bridge = widget.bridge
    layer = controller.document.scene(bridge.selectedSceneId).layers[0]
    original = replace(layer, rect=rect, rotation_degrees=12.3456789,
                       crop=Crop(left=0.49996, top=0.123456789, right=0.5))
    controller.documents.update_layer(bridge.selectedSceneId, layer.id, original)
    bridge.selectLayer(layer.id)

    for _ in range(2):
        assert QMetaObject.invokeMethod(dialog, "openForLayer")
        assert dialog.property("visible")
        assert QMetaObject.invokeMethod(dialog, "save")
        assert not dialog.property("visible")
        assert controller.document.scene(bridge.selectedSceneId).layers[0] == original


@pytest.mark.parametrize(("field_name", "text", "expected"), [
    ("X", "-148.25", {"rect": {"x": -1.4825}}),
    ("Y", f"{NormalizedRect.MAXIMUM_POSITION * 100:.2f}",
     {"rect": {"y": NormalizedRect.MAXIMUM_POSITION}}),
    ("Width", f"{NormalizedRect.MINIMUM_SIZE * 100:.2f}",
     {"rect": {"width": NormalizedRect.MINIMUM_SIZE}}),
    ("Height", f"{NormalizedRect.MAXIMUM_SIZE * 100:.2f}",
     {"rect": {"height": NormalizedRect.MAXIMUM_SIZE}}),
    ("CropLeft", "12.36", {"crop": {"left": 0.1236}}),
    ("Rotation", "45.67", {"rotation_degrees": 45.67}),
])
def test_precise_transform_saves_pending_edit_and_preserves_other_fields(
    precise_transform_editor, field_name, text, expected,
) -> None:
    controller, widget, dialog = precise_transform_editor
    bridge = widget.bridge
    layer = controller.document.scene(bridge.selectedSceneId).layers[0]
    original = replace(
        layer,
        rect=NormalizedRect(x=-1.480012345, y=0.123456789,
                            width=0.001234567, height=1.500000123),
        crop=Crop(left=0.123456789, top=0.234567891,
                  right=0.000012345, bottom=0.000023456),
        rotation_degrees=12.3456789,
    )
    controller.documents.update_layer(bridge.selectedSceneId, layer.id, original)
    revision = controller.document.revision
    assert QMetaObject.invokeMethod(dialog, "openForLayer")
    field = dialog.findChild(QQuickItem, "scenesTransform" + field_name)
    assert field is not None
    assert field.scale() == 1.0
    editor = field.property("contentItem")
    editor.forceActiveFocus()
    QTest.keyClick(widget._qml, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    QTest.keyClicks(widget._qml, text)
    # Save before focus loss/Enter commits the SpinBox value.
    assert QMetaObject.invokeMethod(dialog, "save")

    changes = dict(expected)
    for name in ("rect", "crop"):
        if name in changes:
            changes[name] = replace(getattr(original, name), **changes[name])
    assert controller.document.scene(bridge.selectedSceneId).layers[0] == replace(
        original, **changes,
    )
    assert controller.document.revision == revision + 1
    bridge.undo()
    assert controller.document.scene(bridge.selectedSceneId).layers[0] == original


@pytest.mark.parametrize("commit_key", [Qt.Key.Key_Return, Qt.Key.Key_Tab], ids=["enter", "tab"])
def test_precise_transform_edits_displayed_percentage_in_place(
    precise_transform_editor, commit_key,
) -> None:
    controller, widget, dialog = precise_transform_editor
    bridge = widget.bridge
    layer = controller.document.scene(bridge.selectedSceneId).layers[0]
    original = replace(layer, rect=NormalizedRect(x=0.125))
    controller.documents.update_layer(bridge.selectedSceneId, layer.id, original)
    assert QMetaObject.invokeMethod(dialog, "openForLayer")
    field = dialog.findChild(QQuickItem, "scenesTransformX")
    field.property("contentItem").forceActiveFocus()
    QTest.keyClick(widget._qml, Qt.Key.Key_End)
    QTest.keyClick(widget._qml, Qt.Key.Key_Backspace)
    QTest.keyClicks(widget._qml, "6")
    QTest.keyClick(widget._qml, commit_key)
    assert QMetaObject.invokeMethod(dialog, "save")
    assert controller.document.scene(bridge.selectedSceneId).layers[0] == replace(
        original, rect=replace(original.rect, x=0.1256),
    )


def test_precise_transform_cancel_discards_pending_input(precise_transform_editor) -> None:
    controller, widget, dialog = precise_transform_editor
    original = controller.document
    assert QMetaObject.invokeMethod(dialog, "openForLayer")
    field = dialog.findChild(QQuickItem, "scenesTransformX")
    _set_edited_text(field.property("contentItem"), "-148.00")
    assert QMetaObject.invokeMethod(dialog, "close")
    assert controller.document == original
    assert QMetaObject.invokeMethod(dialog, "openForLayer")
    assert QMetaObject.invokeMethod(dialog, "save")
    assert controller.document.scene(widget.bridge.selectedSceneId).layers[0].rect.x == 0


def test_program_recording_control_and_settings_share_the_injected_state(
    scene_editor_factory,
    tmp_path: Path,
) -> None:
    recording = _Recording(tmp_path / "Videos" / "Solin")
    workspace, controller, widget, _close_editor = scene_editor_factory(
        _profile_paths(tmp_path), recording=recording, engine_ready=True,
    )
    show_and_activate(widget, size=QSize(1280, 760))
    assert _wait_until(lambda: widget._qml.status() is QQuickWidget.Status.Ready)

    root = widget._qml.rootObject()
    assert root is not None
    wait_until(lambda: root.width() == 1280, description="wide recording layout")
    recording_button = root.findChild(QQuickItem, "scenesProgramRecordingButton")
    recording_popover = root.findChild(QObject, "scenesRecordingPopover")
    microphone = root.findChild(QQuickItem, "scenesRecordingMicrophone")
    resolution = root.findChild(QQuickItem, "scenesRecordingResolution")
    system_audio = root.findChild(QQuickItem, "scenesRecordingSystemAudio")
    choose_folder = root.findChild(QQuickItem, "scenesRecordingChooseFolder")
    audio_warning = root.findChild(QQuickItem, "scenesRecordingAudioWarning")
    assert recording_button is not None and not recording_button.isVisible()
    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, True)
    assert _wait_until(recording_button.isVisible)
    assert recording_button.property("expanded") is True
    assert recording_popover is not None
    assert microphone is not None
    assert resolution is not None
    assert resolution.property("count") == 4
    assert resolution.property("currentValue") == 720
    assert resolution.property("enabled") is True
    resolution.setProperty("currentIndex", 3)
    resolution.activated.emit(3)
    assert recording.configuration.resolution == 1080
    recording.set_resolution(540)
    assert _wait_until(lambda: resolution.property("currentValue") == 540)
    assert system_audio is not None
    assert choose_folder is not None
    assert audio_warning is not None and not audio_warning.isVisible()

    recording_button.toggleRequested.emit()
    assert _wait_until(lambda: widget.bridge.recordingStatus == "recording")
    assert recording_button.property("active") is True
    assert widget.bridge.profileChangesBlocked

    recording_button.settingsRequested.emit()
    QCoreApplication.processEvents()
    assert recording_popover.property("visible") is True
    assert recording.refresh_count == 1
    assert microphone.property("count") == 3
    assert system_audio.property("count") == 3
    assert choose_folder.property("enabled") is False
    assert resolution.property("enabled") is False
    recording.state = replace(
        recording.state,
        system_audio_warning="System audio unavailable; recording silence.",
    )
    recording.state_changed.emit(recording.state)
    assert _wait_until(audio_warning.isVisible)
    recording_popover.close()

    widget.resize(450, 400)
    wait_until(
        lambda: root.width() == 450 and not recording_button.property("expanded"),
        description="compact recording layout",
    )
    assert recording_button.property("expanded") is False
    recording_button.settingsRequested.emit()
    QCoreApplication.processEvents()
    popover_content = recording_popover.property("contentItem")
    assert isinstance(popover_content, QQuickItem)
    assert popover_content.height() <= 296
    assert popover_content.property("contentHeight") > popover_content.height()
    recording_popover.close()

    recording_button.toggleRequested.emit()
    assert _wait_until(lambda: widget.bridge.recordingStatus == "idle")
    assert resolution.property("enabled") is True
    assert widget.bridge.profileChangesBlocked
    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, False)
    assert not widget.bridge.profileChangesBlocked


def test_qml_header_and_popover_can_cancel_while_waiting_for_microphone(
    scene_editor_factory, tmp_path,
):
    recording = _Recording(tmp_path)
    _workspace, controller, widget, _close_editor = scene_editor_factory(
        _profile_paths(tmp_path), recording=recording, engine_ready=True,
    )
    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, True)
    show_and_activate(widget, size=QSize(1280, 760))
    assert _wait_until(lambda: widget._qml.status() is QQuickWidget.Status.Ready)
    root = widget._qml.rootObject()
    header = root.findChild(QQuickItem, "scenesProgramRecordingButton")
    popover_button = root.findChild(QQuickItem, "scenesRecordingPopoverToggle")
    assert header is not None and popover_button is not None
    waiting = ProgramRecordingState(
        status=ProgramRecordingStatus.STARTING,
        active_config=recording.configuration,
        waiting_for_microphone_access=True,
    )
    for cancel in (header.toggleRequested.emit, popover_button.clicked.emit):
        recording.state = waiting
        recording.state_changed.emit(waiting)
        assert _wait_until(lambda: header.property("canToggle"))
        assert popover_button.property("enabled")
        assert header.property("actionLabel") == popover_button.property("text") == "Cancel"
        cancel()
        assert recording.state.status is ProgramRecordingStatus.IDLE


def test_canvas_framing_shortcuts_overlay_and_responsive_actions(
    scene_editor_factory, tmp_path: Path
) -> None:
    workspace, controller, widget, _close_editor = scene_editor_factory(_profile_paths(tmp_path))
    widget.resize(1280, 760)
    widget.show()
    assert _wait_until(lambda: widget._qml.status() is QQuickWidget.Status.Ready)

    root = widget._qml.rootObject()
    assert root is not None
    camera_scene_id = next(
        str(widget.bridge.scenesModel.get(row)["id"])
        for row in range(widget.bridge.scenesModel.rowCount())
        if widget.bridge.scenesModel.get(row)["name"] == "Camera"
    )
    widget.bridge.selectScene(camera_scene_id)
    layer_id = str(widget.bridge.layersModel.get(0)["id"])
    widget.bridge.selectLayer(layer_id)
    QCoreApplication.processEvents()

    canvas = root.findChild(QQuickItem, "scenesCanvas")
    toolbar = root.findChild(QQuickItem, "scenesFramingToolbar")
    begin_button = root.findChild(QQuickItem, "scenesBeginFramingButton")
    overlay = root.findChild(QQuickItem, "scenesFramingOverlay")
    fill_menu_item = root.findChild(QObject, "scenesFillCropMenuItem")
    mirror_menu_item = root.findChild(QObject, "scenesMirrorLayerMenuItem")
    drawer_toggle = root.findChild(QQuickItem, "scenesDrawerToggle")
    assert canvas is not None
    assert toolbar is not None and toolbar.isVisible()
    assert begin_button is not None and begin_button.property("actionEnabled") is True
    assert overlay is not None and not overlay.isVisible()
    assert fill_menu_item is not None
    assert fill_menu_item.property("text") == "Fill canvas from crop"
    assert mirror_menu_item is not None
    assert mirror_menu_item.property("text") == "Mirror horizontally"
    assert mirror_menu_item.property("checkable") is True
    assert mirror_menu_item.property("checked") is False
    assert drawer_toggle is not None

    widget.bridge.setLayerMirrored(layer_id, True)
    QCoreApplication.processEvents()
    assert mirror_menu_item.property("checked") is True
    widget.bridge.setLayerLocked(layer_id, True)
    QCoreApplication.processEvents()
    assert mirror_menu_item.property("enabled") is False
    widget.bridge.setLayerLocked(layer_id, False)
    widget.bridge.setLayerMirrored(layer_id, False)
    QCoreApplication.processEvents()

    revision = controller.document.revision
    drawer_toggle.forceActiveFocus()
    QTest.keyClick(widget._qml, Qt.Key.Key_F)
    QCoreApplication.processEvents()
    assert not widget.bridge.framingActive

    canvas.forceActiveFocus()
    QTest.keyClick(widget._qml, Qt.Key.Key_F)
    QCoreApplication.processEvents()
    assert widget.bridge.framingActive
    assert overlay.isVisible()

    QTest.keyClick(widget._qml, Qt.Key.Key_Escape)
    QCoreApplication.processEvents()
    assert not widget.bridge.framingActive
    assert not overlay.isVisible()
    assert controller.document.revision == revision

    canvas.forceActiveFocus()
    QTest.keyClick(widget._qml, Qt.Key.Key_F)
    widget.bridge.updateLayerFraming(
        {
            "operation": "scale",
            "scale": 0.5,
            "anchorX": 0.5,
            "anchorY": 0.5,
        }
    )
    QTest.keyClick(widget._qml, Qt.Key.Key_Return)
    QCoreApplication.processEvents()
    assert not widget.bridge.framingActive
    assert controller.document.revision == revision + 1

    widget.resize(450, 620)
    QCoreApplication.processEvents()
    assert begin_button.property("showLabel") is False


def test_framing_waits_for_full_source_and_reopens_the_applied_overlay(
    scene_editor_factory, tmp_path: Path,
) -> None:
    source_preview = EditorSourcePreview()
    pending: Future[SceneSourcePreview] = Future()
    source_preview.responses.append(pending)
    _, controller, widget, _ = scene_editor_factory(_profile_paths(tmp_path), source_preview=source_preview)
    widget.resize(1280, 760)
    widget.show()
    assert _wait_until(lambda: widget._qml.status() is QQuickWidget.Status.Ready)
    layer = controller.document.scene(widget.bridge.selectedSceneId).layers[0]
    widget.bridge.selectLayer(layer.id)
    root = widget._qml.rootObject()
    canvas = root.findChild(QQuickItem, "scenesCanvas")
    overlay = root.findChild(QQuickItem, "scenesFramingOverlay")
    apply_button = root.findChild(QQuickItem, "scenesCommitFramingButton")
    layer_item = _find_quick_item(root, f"scenesCanvasLayer-{layer.id}")
    assert canvas is not None and overlay is not None and apply_button is not None and layer_item is not None
    canvas.forceActiveFocus()
    QTest.keyClick(widget._qml, Qt.Key.Key_F)
    assert widget.bridge.framingActive and not widget.bridge.framingReady
    assert not apply_button.property("actionEnabled")
    assert not overlay.isVisible()
    assert not layer_item.isVisible()
    center = canvas.mapToScene(QPointF(canvas.width() / 2, canvas.height() / 2))
    QTest.mouseClick(widget._qml, Qt.MouseButton.LeftButton, pos=center.toPoint())
    assert widget.bridge.framingActive

    pending.set_result(SceneSourcePreview(1920, 1080))
    assert _wait_until(lambda: widget.bridge.framingReady)
    assert overlay.isVisible()
    assert apply_button.property("actionEnabled")
    widget.bridge.updateLayerFraming({"operation": "scale", "scale": 0.5})
    QTest.keyClick(widget._qml, Qt.Key.Key_Return)
    assert not widget.bridge.framingActive
    revision = controller.document.revision
    QTest.keyClick(widget._qml, Qt.Key.Key_F)
    assert widget.bridge.framingActive
    assert canvas.property("framingDraft")["width"] == pytest.approx(0.5)
    assert canvas.property("framingDraft")["x"] == pytest.approx(0.25)
    widget.bridge.updateLayerFraming({"operation": "scale", "scale": 2.0})
    assert canvas.property("framingDraft")["width"] == pytest.approx(1.0)
    QTest.keyClick(widget._qml, Qt.Key.Key_Escape)
    assert not widget.bridge.framingActive
    assert controller.document.revision == revision
    assert layer_item.isVisible()


def test_alt_handle_drag_crops_and_framing_keyboard_commits_the_crop(
    scene_editor_factory, tmp_path: Path
) -> None:
    workspace, controller, widget, _close_editor = scene_editor_factory(_profile_paths(tmp_path))
    widget.resize(1280, 760)
    widget.show()
    assert _wait_until(lambda: widget._qml.status() is QQuickWidget.Status.Ready)
    scene = next(scene for scene in controller.document.scenes if scene.name == "Camera")
    layer = scene.layers[0]
    controller.documents.update_layer(
        scene.id, layer.id,
        replace(layer, rect=NormalizedRect(x=0.2, y=0.2, width=0.6, height=0.6)),
    )
    widget.bridge.selectScene(scene.id)
    widget.bridge.selectLayer(layer.id)
    QCoreApplication.processEvents()
    root = widget._qml.rootObject()
    layer_item = _find_quick_item(root, f"scenesCanvasLayer-{layer.id}")
    assert layer_item is not None
    center = layer_item.mapToScene(QPointF(layer_item.width() / 2, layer_item.height() / 2))
    QTest.mouseClick(widget._qml, Qt.MouseButton.LeftButton, pos=center.toPoint())
    start = layer_item.mapToScene(QPointF(0, layer_item.height() / 2))
    end = start + QPointF(40, 0)
    for event_type, point, button, buttons in (
        (QEvent.Type.MouseButtonPress, start, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton),
        (QEvent.Type.MouseMove, end, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton),
        (QEvent.Type.MouseButtonRelease, end, Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton),
    ):
        QCoreApplication.sendEvent(widget._qml, QMouseEvent(
            event_type, point, point, button, buttons, Qt.KeyboardModifier.AltModifier,
        ))
        QCoreApplication.processEvents()
    cropped = controller.document.scene(scene.id).layers[0]
    assert cropped.crop.left > 0
    assert cropped.crop.right == 0
    assert cropped.rect.x > 0.2
    assert cropped.rect.width < 0.6
    QTest.keyClick(widget._qml, Qt.Key.Key_F)
    assert widget.bridge.framingActive
    QTest.keyClick(widget._qml, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
    QTest.keyClick(widget._qml, Qt.Key.Key_Return)
    QCoreApplication.processEvents()
    assert not widget.bridge.framingActive
    framed = controller.document.scene(scene.id).layers[0]
    assert framed.rect == NormalizedRect()
    assert framed.crop != cropped.crop


def test_responsive_drawer_toggle_reflects_the_drawer_state(
    scene_editor_factory, tmp_path: Path
) -> None:
    workspace, controller, widget, _close_editor = scene_editor_factory(_profile_paths(tmp_path))
    widget.resize(1000, 700)
    widget.show()
    assert _wait_until(lambda: widget._qml.status() is QQuickWidget.Status.Ready)

    root = widget._qml.rootObject()
    assert root is not None
    workspace_item = root.findChild(QObject, "scenesWorkspace")
    toggle = root.findChild(QObject, "scenesDrawerToggle")
    toggle_icon = root.findChild(QObject, "scenesDrawerToggleIcon")
    assert isinstance(workspace_item, QQuickItem)
    assert isinstance(toggle, QQuickItem)
    assert isinstance(toggle_icon, QQuickItem)
    assert toggle.isVisible()
    assert toggle.property("open") is False
    assert QColor(toggle.property("color")).alpha() == 0
    closed_icon_source = str(toggle_icon.property("source"))

    workspace_item.setProperty("drawerOpen", True)

    assert _wait_until(lambda: toggle.property("open") is True)
    assert _wait_until(lambda: QColor(toggle.property("color")).alpha() > 0)
    assert str(toggle_icon.property("source")) != closed_icon_source


def test_merge_transition_can_be_chosen_in_the_program_popover(
    scene_editor_factory,
    tmp_path: Path,
) -> None:
    _workspace, _controller, widget, _close_editor = scene_editor_factory(_profile_paths(tmp_path))
    widget.resize(1280, 760)
    widget.show()
    QCoreApplication.processEvents()
    root = widget._qml.rootObject()
    assert root is not None

    root.findChild(QQuickItem, "scenesProgramTransitionButton").clicked.emit()
    QCoreApplication.processEvents()
    root.findChild(QQuickItem, "scenesProgramTransitionMergeChoice").clicked.emit()
    root.findChild(QQuickItem, "scenesProgramTransitionApply").clicked.emit()

    assert _wait_until(lambda: widget.bridge.programTransitionKind == "merge")
    assert widget.bridge.programTransitionLabel == "Merge · 350 ms"


def test_transition_duration_fields_apply_uncommitted_text_and_persist(
    scene_editor_factory,
    scene_workspace_factory,
    request,
    tmp_path: Path,
) -> None:
    paths = _profile_paths(tmp_path)
    workspace, controller, widget, close_editor = scene_editor_factory(paths)
    widget.resize(1280, 760)
    widget.show()
    QCoreApplication.processEvents()
    root = widget._qml.rootObject()
    assert root is not None

    transition_button = root.findChild(QQuickItem, "scenesProgramTransitionButton")
    transition_duration = root.findChild(
        QQuickItem, "scenesProgramTransitionDuration"
    )
    transition_apply = root.findChild(QQuickItem, "scenesProgramTransitionApply")
    assert transition_button is not None
    assert transition_duration is not None
    assert transition_apply is not None
    transition_button.clicked.emit()
    QCoreApplication.processEvents()

    global_editor = transition_duration.property("contentItem")
    global_unit = root.findChild(QQuickItem, "scenesProgramTransitionDuration-unit")
    assert isinstance(global_editor, QQuickItem)
    assert global_unit is not None
    assert global_editor.property("selectByMouse") is True
    assert global_editor.property("text") == "350"
    assert global_unit.property("text") == "ms"
    global_editor.forceActiveFocus()
    QTest.keyClick(widget._qml, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    QTest.keyClicks(widget._qml, "725")
    QCoreApplication.processEvents()
    assert transition_duration.property("value") == 350
    assert global_editor.property("text") == "725"

    transition_apply.clicked.emit()
    assert _wait_until(lambda: widget.bridge.programTransitionDurationMs == 725)

    scene_id = widget.bridge.selectedSceneId
    widget.bridge.setSceneTransitionOverride(
        scene_id,
        TransitionKind.DISSOLVE.value,
        -1,
    )
    duration_dialog = root.findChild(
        QObject, "scenesTransitionOverrideDurationDialog"
    )
    override_duration = root.findChild(
        QQuickItem, "scenesTransitionOverrideDuration"
    )
    override_apply = root.findChild(
        QQuickItem, "scenesTransitionOverrideDurationApply"
    )
    assert duration_dialog is not None
    assert override_duration is not None
    assert override_apply is not None
    duration_dialog.openFor(scene_id, TransitionKind.DISSOLVE.value, 725)
    QCoreApplication.processEvents()

    override_editor = override_duration.property("contentItem")
    assert isinstance(override_editor, QQuickItem)
    assert override_editor.property("selectByMouse") is True
    override_editor.forceActiveFocus()
    QTest.keyClick(widget._qml, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    QTest.keyClicks(widget._qml, "825")
    QCoreApplication.processEvents()
    assert override_duration.property("value") == 725
    assert override_editor.property("text") == "825"

    override_apply.clicked.emit()
    assert _wait_until(
        lambda: controller.documents.effective_transition(scene_id).duration_ms == 825
    )


    close_editor()

    reopened_workspace = scene_workspace_factory(paths, seed_names=_seed_names())
    reopened_controller = SceneRuntimeController(reopened_workspace, _Projection())
    request.addfinalizer(reopened_controller.close)
    assert reopened_controller.document.transition_policy.default.duration_ms == 725
    assert reopened_controller.documents.effective_transition(scene_id).duration_ms == 825


def test_scene_qml_sources_describe_both_reorder_ghosts_and_responsive_drawer() -> None:
    qml_dir = Path("src/solin/qml/Solin")
    scene_panel = (qml_dir / "ScenesScenePanel.qml").read_text(encoding="utf-8")
    source_panel = (qml_dir / "ScenesSourcePanel.qml").read_text(encoding="utf-8")
    workspace = (qml_dir / "ScenesWorkspace.qml").read_text(encoding="utf-8")
    menu_item = (qml_dir / "ScenesMenuItem.qml").read_text(encoding="utf-8")

    assert "dragTargetIndex" in scene_panel and "reorderScene" in scene_panel
    assert "dragTargetIndex" in source_panel and "reorderLayer" in source_panel
    assert "width >= 1180" in workspace
    assert "sceneRailVisible: width >= 1180" in workspace
    assert "sourceRailVisible: width >= 760" in workspace
    assert "width < 760" in workspace
    assert "drawerOpen" in workspace
    assert "replaceAll" not in source_panel
    assert "dragGhostY = boundedGhostY" in scene_panel
    assert "dragGhostY = boundedGhostY" in source_panel
    assert "enabled: root.dragActive" in scene_panel
    assert "enabled: root.dragActive" in source_panel
    assert "visible: !root.sourceRailVisible" in workspace
    assert "clip: true" in workspace
    assert "acceptedButtons: Qt.AllButtons" in workspace
    assert "border.color: outputButton.active ? root.success" not in workspace
    assert "border.color: root.borderStrong" in workspace
    assert "profileMenu.open()" not in workspace
    assert "sourceMenu.open()" not in workspace
    assert "transformMenu.open()" not in workspace
    assert "menu.popup(anchor, x, y)" in workspace
    assert "interactionDirty" in (qml_dir / "ScenesCanvas.qml").read_text(encoding="utf-8")
    assert "id: sceneMenu" in workspace
    assert "id: sceneMenu" not in scene_panel
    assert "image://sceneicons/grip" not in scene_panel
    assert "root.beginDrag(sceneRow" in scene_panel
    assert "beginPointerOverride(" in scene_panel
    assert "beginPointerOverride(" in source_panel
    assert "endPointerOverride(dragCursorSource)" in scene_panel
    assert "endPointerOverride(dragCursorSource)" in source_panel
    assert "Keys.onPressed" in scene_panel
    assert "Keys.onPressed" in source_panel
    assert "Qt.AltModifier" in scene_panel and "Qt.AltModifier" in source_panel
    assert "root.bridge.beginPointer(cursorSource, Number(cursorShape))" in scene_panel
    assert "root.bridge.beginPointer(cursorSource, Number(cursorShape))" in source_panel
    assert "root.bridge.updatePointer(cursorSource, Number(cursorShape))" in scene_panel
    assert "root.bridge.updatePointer(cursorSource, Number(cursorShape))" in source_panel
    assert "title: qsTr(\"Fit\")" in workspace
    assert 'objectName: "scenesProgramTransitionButton"' in workspace
    assert 'objectName: "scenesProgramTransitionPopover"' in workspace
    assert 'title: qsTr("Transition override")' in workspace
    assert 'text: qsTr("Use profile transition")' in workspace
    assert 'text: qsTr("Fade through black")' in workspace
    assert "setProgramTransition(" in workspace
    assert "setSceneTransitionOverride(" in workspace
    assert "indicator: Item { visible: false }" in menu_item
    assert menu_item.count('root.checked ? "✓  "') == 1
    assert "indicator: Item { visible: false }" in (
        qml_dir / "ScenesMenuItem.qml"
    ).read_text(encoding="utf-8")


def test_scene_and_source_drag_handles_update_the_native_cursor(
    scene_editor_factory, tmp_path: Path
) -> None:
    workspace, controller, widget, _close_editor = scene_editor_factory(_profile_paths(tmp_path))
    show_and_activate(widget, size=QSize(1280, 760))
    root = widget._qml.rootObject()
    assert root is not None
    wait_until(lambda: root.width() == 1280, description="wide scene editor layout")

    scene_id = str(widget.bridge.scenesModel.get(0)["id"])
    assert _wait_until(
        lambda: _find_quick_item(root, f"scenesSceneDrag-{scene_id}") is not None
    )
    scene_drag = _find_quick_item(root, f"scenesSceneDrag-{scene_id}")
    assert scene_drag is not None
    scene_point = scene_drag.mapToScene(
        QPointF(scene_drag.width() / 2, scene_drag.height() / 2)
    ).toPoint()
    mouse_move(widget._qml, scene_point)
    assert _wait_until(
        lambda: widget._qml.quickWindow().cursor().shape()
        == Qt.CursorShape.OpenHandCursor
    )
    scene_drag_point = scene_point + QPoint(0, int(scene_drag.height()) + 12)
    mouse_press(widget._qml, Qt.MouseButton.LeftButton, pos=scene_point)
    try:
        mouse_move(widget._qml, scene_drag_point)
        wait_until(
            lambda: QApplication.overrideCursor() is not None
            and QApplication.overrideCursor().shape() == Qt.CursorShape.ClosedHandCursor,
            description="scene drag cursor",
        )
    finally:
        mouse_release(widget._qml, Qt.MouseButton.LeftButton, pos=scene_drag_point)
    assert _wait_until(lambda: QApplication.overrideCursor() is None)

    layer_id = str(widget.bridge.layersModel.get(0)["id"])
    source_drag = _find_quick_item(root, f"scenesSourceDrag-{layer_id}")
    assert source_drag is not None
    source_point = source_drag.mapToScene(
        QPointF(source_drag.width() / 2, source_drag.height() / 2)
    ).toPoint()
    mouse_move(widget._qml, QPoint(1, 1))
    mouse_move(widget._qml, source_point)
    wait_until(
        lambda: widget._qml.quickWindow().cursor().shape() == Qt.CursorShape.OpenHandCursor,
        description="source drag hover cursor",
    )
    source_drag_point = source_point + QPoint(0, int(source_drag.height()) + 12)
    mouse_press(widget._qml, Qt.MouseButton.LeftButton, pos=source_point)
    try:
        mouse_move(widget._qml, source_drag_point)
        wait_until(
            lambda: QApplication.overrideCursor() is not None
            and QApplication.overrideCursor().shape() == Qt.CursorShape.ClosedHandCursor,
            description="source drag cursor",
        )
    finally:
        mouse_release(widget._qml, Qt.MouseButton.LeftButton, pos=source_drag_point)
    assert _wait_until(lambda: QApplication.overrideCursor() is None)


def test_scene_qml_attaches_ptz_keys_to_an_item() -> None:
    ptz_popup = Path("src/solin/qml/Solin/ScenesPtzPopup.qml").read_text(encoding="utf-8")

    assert "contentItem: FocusScope" in ptz_popup
    assert "Keys.onPressed" in ptz_popup
    assert ptz_popup.index("Keys.onPressed") > ptz_popup.index("contentItem: FocusScope")



@pytest.mark.parametrize("configure", [False, True])
@pytest.mark.parametrize("initially_empty", [False, True])
def test_camera_dialog_updates_on_device_events_and_preserves_user_choices(
    scene_editor_factory, tmp_path, monkeypatch, request, configure, initially_empty,
) -> None:
    callbacks = []

    def subscribe(callback):
        callbacks.append(callback)
        return SimpleNamespace(close=lambda: None)

    workspace, controller, widget, _close = scene_editor_factory(
        _profile_paths(tmp_path), camera_device_notifications=subscribe,
    )
    request.addfinalizer(controller.stop_engine)
    controller._camera_refresh_timer.setInterval(0)
    mode = LocalVideoFormat(CameraMediaType.RAW, "NV12", 1280, 720, 30, 1)
    usb = LocalCameraDevice(
        "camera://usb", "USB camera", False, (mode,),
        LocalCameraProbe(LocalCameraProbeStatus.READY, "libobs"),
    )
    integrated = replace(usb, device_id="camera://integrated", display_name="Integrated camera")
    initial = LocalCameraDiscovery(True, True, 1, () if initially_empty else (integrated,))
    scans = []

    def discover(**_kwargs):
        future = Future()
        scans.append(future)
        return future

    widget.show()
    QCoreApplication.processEvents()
    dialog = widget._qml.rootObject().findChild(QObject, "scenesCameraDialog")
    if configure:
        widget.bridge.selectScene(CAMERA_SCENE_ID)
        widget.bridge.selectLayer("configured-camera-layer")
    monkeypatch.setattr(controller, "_engine", SimpleNamespace(list_local_cameras=discover))
    controller._set_engine_ready(True)

    def open_dialog():
        if configure:
            assert QMetaObject.invokeMethod(dialog, "openForSelectedCamera")
        else:
            assert QMetaObject.invokeMethod(dialog, "openForCamera", Q_ARG("QVariant", "local_camera"))
        QCoreApplication.processEvents()

    before_document, before_resources = controller.document, workspace.resources
    open_dialog()
    assert len(scans) == 1
    scans[0].set_result(initial)
    if not initially_empty:
        _choose_local_device(dialog, integrated.device_id)
        assert QMetaObject.invokeMethod(dialog, "selectResolution", Q_ARG("QVariant", "1280x720"))
    dialog.setProperty("layerName", "Operator's camera layer")
    selected_device, selected_mode = dialog.property("deviceId"), dialog.property("formatId")

    callbacks[0]()  # Simulate the OS event, without touching a UI refresh control.
    wait_until(lambda: len(scans) == 2, description="automatic camera refresh")
    scans[1].set_result(replace(initial, generation=2, devices=(*initial.devices, usb)))
    QCoreApplication.processEvents()
    combo = dialog.findChild(QObject, "cameraDeviceCombo")
    assert any(item["id"] == usb.device_id and item["available"] for item in _qml_value(combo.property("model")))
    assert dialog.property("deviceId") == selected_device
    assert dialog.property("formatId") == selected_mode
    assert dialog.property("layerName") == "Operator's camera layer"

    _choose_local_device(dialog, usb.device_id)
    assert QMetaObject.invokeMethod(dialog, "selectResolution", Q_ARG("QVariant", "1280x720"))
    selected_mode = dialog.property("formatId")
    callbacks[0]()
    wait_until(lambda: len(scans) == 3, description="camera removal refresh")
    scans[2].set_result(replace(initial, generation=3))
    QCoreApplication.processEvents()
    missing = next(item for item in _qml_value(combo.property("model")) if item["id"] == usb.device_id)
    assert missing["available"] is False
    assert dialog.property("deviceId") == usb.device_id
    assert dialog.property("formatId") == selected_mode

    assert QMetaObject.invokeMethod(dialog, "close")
    wait_until(lambda: not controller._camera_inventory_active, description="camera dialog closed")
    callbacks[0]()
    QCoreApplication.processEvents()
    assert len(scans) == 3
    open_dialog()
    assert len(scans) == 4
    scans[3].set_result(replace(initial, generation=4, devices=(usb,)))
    assert controller.document == before_document
    assert workspace.resources == before_resources
    assert len(callbacks) == 1
    assert QMetaObject.invokeMethod(dialog, "close")


def test_camera_dialog_keeps_dependent_modes_and_selection_after_refresh(
    scene_editor_factory, tmp_path, monkeypatch,
) -> None:
    _workspace, controller, widget, _close_editor = scene_editor_factory(_profile_paths(tmp_path))
    hd = LocalVideoFormat(CameraMediaType.JPEG, "MJPG", 1920, 1080, 30_000, 1_001)
    low_rate = replace(hd, fps_numerator=15, fps_denominator=1)
    raw = replace(hd, media_type=CameraMediaType.RAW, pixel_format="NV12")
    sd = LocalVideoFormat(CameraMediaType.RAW, "YUY2", 640, 480, 30, 1)
    camera = LocalCameraDevice("camera://usb", "USB camera", False,
        (hd, low_rate, raw, sd), LocalCameraProbe(LocalCameraProbeStatus.READY, "libobs"))
    discovery = LocalCameraDiscovery(supported=True, ready=True, generation=1, devices=(camera,))
    controller._set_local_cameras(discovery)
    refreshes = []
    monkeypatch.setattr(controller, "refresh_local_cameras", lambda force=True: refreshes.append(force))
    widget.resize(1000, 760)
    widget.show()
    QCoreApplication.processEvents()
    dialog = widget._qml.rootObject().findChild(QObject, "scenesCameraDialog")
    assert dialog is not None
    assert QMetaObject.invokeMethod(dialog, "openForCamera", Q_ARG("QVariant", "local_camera"))
    QCoreApplication.processEvents()
    assert refreshes == [False]
    device_combo = dialog.findChild(QObject, "cameraDeviceCombo")
    resolution_combo = dialog.findChild(QObject, "cameraResolutionCombo")
    fps_combo = dialog.findChild(QObject, "cameraFrameRateCombo")
    format_combo = dialog.findChild(QObject, "cameraFormatCombo")
    assert all((device_combo, resolution_combo, fps_combo, format_combo))
    _choose_local_device(dialog, camera.device_id)
    assert QMetaObject.invokeMethod(dialog, "selectResolution", Q_ARG("QVariant", "1920x1080"))
    QCoreApplication.processEvents()
    assert resolution_combo.property("count") == 3  # Automatic, HD, SD.
    assert fps_combo.property("count") == 2  # Only rates supported at HD.
    assert format_combo.property("count") == 2  # Only formats supported at HD / 29.97.
    selected_id = dialog.property("formatId")
    assert not format_combo.property("visible")
    controller._set_local_cameras(replace(discovery, generation=2, devices=(replace(camera, formats=(sd, raw, low_rate, hd)),)))
    QCoreApplication.processEvents()
    assert dialog.property("formatId") == selected_id
    assert resolution_combo.property("currentText") == "1920 × 1080"
    assert fps_combo.property("currentText") == "29.97"
    controller._set_local_cameras(replace(discovery, generation=3, devices=()))
    QCoreApplication.processEvents()
    assert dialog.property("deviceId") == "camera://usb"
    assert dialog.property("formatId") == selected_id
    assert "Unavailable device" in device_combo.property("currentText")
    assert "1920 × 1080" in resolution_combo.property("currentText")
    assert not fps_combo.property("enabled")
    assert QMetaObject.invokeMethod(dialog, "close")



def test_camera_dialog_validates_custom_rate_and_retains_it_during_refresh(
    scene_editor_factory, tmp_path, monkeypatch,
) -> None:
    _workspace, controller, widget, _close_editor = scene_editor_factory(_profile_paths(tmp_path))
    mode = LocalVideoFormat(CameraMediaType.RAW, "NV12", 1280, 720, 30, 1)
    rates = LocalVideoFrameRateRange(
        mode.media_type, mode.pixel_format, mode.width, mode.height,
        LocalVideoFrameInterval(1, 30), LocalVideoFrameInterval(1, 10),
    )
    camera = LocalCameraDevice("camera://usb", "USB camera", False,
        (mode,), LocalCameraProbe(LocalCameraProbeStatus.READY, "libobs"), frame_rate_ranges=(rates,))
    discovery = LocalCameraDiscovery(supported=True, ready=True, generation=1, devices=(camera,))
    controller._set_local_cameras(discovery)
    monkeypatch.setattr(controller, "refresh_local_cameras", lambda force=True: None)
    widget.show()
    QCoreApplication.processEvents()
    dialog = widget._qml.rootObject().findChild(QObject, "scenesCameraDialog")
    assert QMetaObject.invokeMethod(dialog, "openForCamera", Q_ARG("QVariant", "local_camera"))
    _choose_local_device(dialog, camera.device_id)
    assert QMetaObject.invokeMethod(dialog, "selectResolution", Q_ARG("QVariant", "1280x720"))
    QCoreApplication.processEvents()
    field = dialog.findChild(QObject, "cameraCustomFrameRateField")
    assert not field.property("visible")
    dialog.setProperty("advancedExpanded", True)
    assert field.property("visible")
    assert QMetaObject.invokeMethod(dialog, "applyCustomFrameRate", Q_ARG("QVariant", "20"))
    QCoreApplication.processEvents()
    mode_id = dialog.property("formatId")
    fps_combo = dialog.findChild(QObject, "cameraFrameRateCombo")
    assert fps_combo.property("currentText") == "20"
    assert not dialog.property("customFrameRateInvalid")
    controller._set_local_cameras(replace(discovery, generation=2))
    QCoreApplication.processEvents()
    assert dialog.property("formatId") == mode_id
    assert fps_combo.property("currentText") == "20"
    message = dialog.findChild(QObject, "cameraCapabilitiesMessage")
    assert not message.property("visible")
    assert QMetaObject.invokeMethod(dialog, "applyCustomFrameRate", Q_ARG("QVariant", "31"))
    assert dialog.property("customFrameRateInvalid")
    assert dialog.property("formatId") == mode_id
    assert QMetaObject.invokeMethod(dialog, "close")



def test_camera_dialog_updates_capture_status_when_frames_recover(
    scene_editor_factory, tmp_path, monkeypatch,
) -> None:
    workspace, controller, widget, _close_editor = scene_editor_factory(_profile_paths(tmp_path))
    monkeypatch.setattr(controller, "refresh_local_cameras", lambda force=True: None)
    controller._set_local_cameras(LocalCameraDiscovery(supported=True, ready=True, generation=1, devices=()))
    widget.show()
    QCoreApplication.processEvents()
    dialog = widget._qml.rootObject().findChild(QObject, "scenesCameraDialog")
    assert QMetaObject.invokeMethod(dialog, "openForCamera", Q_ARG("QVariant", "local_camera"))
    camera_id = workspace.configured_cameras[0].id
    dialog.setProperty("cameraId", camera_id)
    controller._consume_engine_event(SourceHealthEvent(
        source_id=camera_id, status=SourceHealthStatus.FAILED, error_code="camera_no_frames",
    ))
    QCoreApplication.processEvents()
    message = dialog.findChild(QObject, "cameraCapabilitiesMessage")
    assert "No frames received" in message.property("text")
    controller._consume_engine_event(SourceHealthEvent(source_id=camera_id, status=SourceHealthStatus.READY))
    QCoreApplication.processEvents()
    assert "No frames received" not in message.property("text")
    assert QMetaObject.invokeMethod(dialog, "close")


@pytest.mark.parametrize("query_succeeds", [True, False])
def test_camera_dialog_queries_custom_size_before_exposing_its_frame_rates(
    scene_editor_factory, tmp_path, monkeypatch, query_succeeds,
) -> None:
    _workspace, controller, widget, _close_editor = scene_editor_factory(_profile_paths(tmp_path))
    mode = LocalVideoFormat(CameraMediaType.RAW, "YUY2", 640, 480, 30, 1)
    camera = LocalCameraDevice("camera://usb", "Camera", False, (mode,),
        LocalCameraProbe(LocalCameraProbeStatus.READY, "v4l2"),
        resolution_ranges=(LocalVideoResolutionRange(
            mode.media_type, mode.pixel_format, 320, 1920, 16, 240, 1080, 16,
        ),))
    discovery = LocalCameraDiscovery(supported=True, ready=True, generation=1, devices=(camera,))
    controller._set_local_cameras(discovery)
    monkeypatch.setattr(controller, "refresh_local_cameras", lambda force=True: None)
    pending = Future()
    requests = []
    monkeypatch.setattr(controller, "query_local_camera_modes",
        lambda *args: requests.append(args) or pending, raising=False)
    widget.show()
    QCoreApplication.processEvents()
    dialog = widget._qml.rootObject().findChild(QObject, "scenesCameraDialog")
    assert QMetaObject.invokeMethod(dialog, "openForCamera", Q_ARG("QVariant", "local_camera"))
    _choose_local_device(dialog, camera.device_id)
    width = dialog.findChild(QObject, "cameraCustomWidthField")
    height = dialog.findChild(QObject, "cameraCustomHeightField")
    assert width is not None and height is not None
    width.setProperty("text", "1281")
    height.setProperty("text", "720")
    assert QMetaObject.invokeMethod(dialog, "requestCustomResolution")
    assert not requests
    assert dialog.property("customResolutionError")
    width.setProperty("text", "1280")
    assert QMetaObject.invokeMethod(dialog, "requestCustomResolution")
    assert dialog.property("customResolutionPending")
    assert requests == [(camera.device_id, 1280, 720)]
    assert dialog.property("formatId") == ""
    if not query_succeeds:
        pending.set_exception(RuntimeError("native query failed"))
        QCoreApplication.processEvents()
        assert not dialog.property("customResolutionPending")
        assert "Supported modes could not be retrieved" in dialog.property("customResolutionError")
        assert dialog.property("formatId") == ""
        assert QMetaObject.invokeMethod(dialog, "close")
        return
    queried = replace(camera, formats=(replace(mode, width=1280, height=720, fps_numerator=20),), resolution_ranges=())
    controller._set_local_cameras(replace(discovery, devices=(replace(camera, formats=(*camera.formats, *queried.formats)),)))
    pending.set_result(replace(discovery, devices=(queried,)))
    QCoreApplication.processEvents()
    QCoreApplication.processEvents()
    assert not dialog.property("customResolutionPending")
    assert not dialog.property("customResolutionError")
    fps = dialog.findChild(QObject, "cameraFrameRateCombo")
    assert fps.property("currentText") == "20"
    assert fps.property("count") == 1
    assert dialog.findChild(QObject, "cameraResolutionCombo").property("currentText") == "1280 × 720"
    assert QMetaObject.invokeMethod(dialog, "close")



def _qml_value(value):
    return value.toVariant() if hasattr(value, "toVariant") else value


def _choose_local_device(dialog, device_id: str) -> None:
    combo = dialog.findChild(QObject, "cameraDeviceCombo")
    devices = _qml_value(combo.property("model"))
    index = next(index for index, device in enumerate(devices) if device["id"] == device_id)
    combo.setProperty("currentIndex", index)
    assert QMetaObject.invokeMethod(combo, "activated", Q_ARG(int, index))
    QCoreApplication.processEvents()


def _set_edited_text(field, text: str) -> None:
    field.setProperty("text", text)
    assert QMetaObject.invokeMethod(field, "textEdited")
    QCoreApplication.processEvents()


@pytest.mark.parametrize("allowed", [True, False])
def test_new_local_camera_waits_for_permission_before_saving(
    scene_editor_factory, tmp_path, monkeypatch, allowed,
):
    from solin.ui.qml.scenes_bridge import ScenesBridge

    workspace, controller, widget, _ = scene_editor_factory(_profile_paths(tmp_path))
    access = {"granted": False}
    monkeypatch.setattr(ScenesBridge, "requestLocalCameraAccess",
                        lambda self: "granted" if access["granted"] else "pending")
    camera = LocalCameraDevice(
        "native-pc-camera-id", "PC Camera", False,
        (LocalVideoFormat(CameraMediaType.RAW, "NV12", 640, 480, 30, 1),),
        LocalCameraProbe(LocalCameraProbeStatus.READY, "avfoundation"),
    )
    controller._set_local_cameras(LocalCameraDiscovery(
        supported=True, ready=True, generation=1, devices=(camera,),
    ))
    monkeypatch.setattr(controller, "refresh_local_cameras", lambda force=True: None)
    widget.bridge.selectScene(CONTENT_SCENE_ID)
    widget.resize(1100, 760)
    widget.show()
    QCoreApplication.processEvents()
    dialog = widget._qml.rootObject().findChild(QObject, "scenesCameraDialog")
    assert QMetaObject.invokeMethod(dialog, "openForCamera", Q_ARG("QVariant", "local_camera"))
    _choose_local_device(dialog, camera.device_id)
    before = workspace.configured_cameras
    assert QMetaObject.invokeMethod(dialog, "save")
    assert dialog.property("visible") and dialog.property("cameraAccessPending")
    assert workspace.configured_cameras == before

    access["granted"] = allowed
    widget.bridge.localCameraAccessResolved.emit(allowed)
    QCoreApplication.processEvents()
    assert not dialog.property("cameraAccessPending")
    if allowed:
        assert not dialog.property("visible")
        saved = next(item for item in workspace.configured_cameras
                     if item.configuration.device_id == camera.device_id)
        assert saved.name == camera.display_name
    else:
        assert dialog.property("visible") and dialog.property("validationError")
        assert workspace.configured_cameras == before


@pytest.mark.parametrize("physical_device", [False, True])
def test_new_local_camera_requires_a_physical_device_and_preserves_legacy_edit(
    scene_editor_factory, tmp_path, monkeypatch, physical_device,
) -> None:
    workspace, controller, widget, _close = scene_editor_factory(_profile_paths(tmp_path))
    device = LocalCameraDevice(
        "camera://physical", "Lectern camera", False,
        (LocalVideoFormat(CameraMediaType.RAW, "NV12", 1280, 720, 30, 1),),
        LocalCameraProbe(LocalCameraProbeStatus.READY, "libobs"),
    )
    controller._set_local_cameras(LocalCameraDiscovery(
        supported=True, ready=True, generation=1,
        devices=(device,) if physical_device else (),
    ))
    monkeypatch.setattr(controller, "refresh_local_cameras", lambda force=True: None)
    widget.show()
    QCoreApplication.processEvents()
    dialog = widget._qml.rootObject().findChild(QObject, "scenesCameraDialog")
    assert QMetaObject.invokeMethod(dialog, "openForCamera", Q_ARG("QVariant", "local_camera"))
    devices = _qml_value(dialog.findChild(QObject, "cameraDeviceCombo").property("model"))
    assert all(device["id"] for device in devices)
    if physical_device:
        assert dialog.property("deviceId") == device.device_id
        assert dialog.findChild(QObject, "cameraLayerNameField").property("text") == device.display_name
    else:
        assert not dialog.findChild(QObject, "cameraSaveButton").property("enabled")
        cameras = workspace.configured_cameras
        assert QMetaObject.invokeMethod(dialog, "save")
        assert dialog.property("visible")
        assert workspace.configured_cameras == cameras
    assert QMetaObject.invokeMethod(dialog, "close")
    widget.bridge.selectScene(CAMERA_SCENE_ID)
    widget.bridge.selectLayer("configured-camera-layer")
    assert QMetaObject.invokeMethod(dialog, "openForSelectedCamera")
    assert dialog.property("deviceId") == ""
    assert dialog.property("cameraId") == DEFAULT_CAMERA_SOURCE_ID
    assert not dialog.findChild(QObject, "cameraConnectionNameField").property("visible")
    assert dialog.findChild(QObject, "cameraDeviceCombo").property("currentIndex") >= 0
    assert QMetaObject.invokeMethod(dialog, "save")
    assert not dialog.property("visible")
    assert workspace.configured_cameras[0].configuration.device_id == ""


def test_source_menu_has_stable_choices(scene_editor_factory, tmp_path) -> None:
    _workspace, _controller, widget, _close = scene_editor_factory(_profile_paths(tmp_path))
    root = widget._qml.rootObject()
    menu = root.findChild(QObject, "scenesAddSourceMenu")
    # Camera, network camera, Solin Content, scene, a separator, and the hosted
    # meeting's remote participants (1, 2, both).
    assert menu.property("count") == 8
    assert [root.findChild(QObject, name).property("text") for name in (
        "scenesAddCameraMenuItem", "scenesAddNetworkCameraMenuItem", "scenesAddSceneMenuItem",
        "scenesAddRemoteParticipant1MenuItem", "scenesAddRemoteParticipant2MenuItem",
        "scenesAddRemoteParticipantPairMenuItem",
    )] == ["Camera", "Network camera", "Scene", "Remote participant 1", "Remote participant 2",
           "Two remote participants"]
    assert root.findChild(QObject, "scenesRenameLayerMenuItem").property("text") == "Rename…"
    assert root.findChild(QObject, "scenesConfigureCameraMenuItem").property("text") == "Configure camera…"


def test_local_camera_reuses_disconnected_device_and_allows_repeated_layers(
    scene_editor_factory, tmp_path, monkeypatch,
) -> None:
    workspace, controller, widget, _close = scene_editor_factory(_profile_paths(tmp_path))
    monkeypatch.setattr(controller, "refresh_local_cameras", lambda force=True: None)
    camera = SourceDefinition(
        id="registered-usb", name="Room camera", kind=SourceKind.LOCAL_CAMERA,
        configuration=LocalCameraConfig(device_id="camera://offline"),
    )
    workspace.upsert_camera(camera, add_to_active_document=True)
    controller._set_local_cameras(LocalCameraDiscovery(supported=True, ready=True, generation=1, devices=()))
    widget.resize(1000, 760)
    widget.show()
    QCoreApplication.processEvents()
    dialog = widget._qml.rootObject().findChild(QObject, "scenesCameraDialog")
    for alias in ("Wide shot", "Close shot"):
        assert QMetaObject.invokeMethod(dialog, "openForCamera", Q_ARG("QVariant", "local_camera"))
        _choose_local_device(dialog, camera.configuration.device_id)
        assert dialog.property("cameraId") == camera.id
        assert dialog.property("reusingCamera")
        assert dialog.findChild(QObject, "cameraReuseSummary").property("visible")
        assert not dialog.findChild(QObject, "cameraResolutionCombo").property("visible")
        alias_field = dialog.findChild(QObject, "cameraLayerNameField")
        assert alias_field.property("text") == camera.name
        _set_edited_text(alias_field, alias)
        _choose_local_device(dialog, camera.configuration.device_id)
        assert alias_field.property("text") == alias
        assert QMetaObject.invokeMethod(dialog, "save")
        assert not dialog.property("visible")
    scene = controller.document.scene(widget.bridge.selectedSceneId)
    layers = [layer for layer in scene.layers if layer.source_id == camera.id]
    assert [layer.name for layer in layers] == ["Wide shot", "Close shot"]
    assert sum(source.id == camera.id for source in workspace.configured_cameras) == 1


@pytest.mark.parametrize("stale_target", ["scene", "profile"])
def test_network_camera_names_errors_and_stale_scene_keep_the_draft(
    scene_editor_factory, tmp_path, stale_target,
) -> None:
    workspace, controller, widget, _close = scene_editor_factory(_profile_paths(tmp_path))
    widget.resize(1000, 760)
    widget.show()
    QCoreApplication.processEvents()
    dialog = widget._qml.rootObject().findChild(QObject, "scenesCameraDialog")
    assert QMetaObject.invokeMethod(dialog, "openForCamera", Q_ARG("QVariant", "rtsp_camera"))
    connection = dialog.findChild(QObject, "cameraConnectionNameField")
    alias = dialog.findChild(QObject, "cameraLayerNameField")
    uri = dialog.findChild(QObject, "cameraUriField")
    _set_edited_text(connection, "Shared room feed")
    assert alias.property("text") == "Shared room feed"
    _set_edited_text(alias, "Lectern")
    _set_edited_text(connection, "Main connection")
    assert alias.property("text") == "Lectern"
    uri.setProperty("text", "invalid-address")
    count = len(workspace.configured_cameras)
    assert QMetaObject.invokeMethod(dialog, "save")
    assert dialog.property("visible")
    assert dialog.findChild(QObject, "cameraSaveError").property("text")
    assert alias.property("text") == "Lectern"
    assert len(workspace.configured_cameras) == count
    uri.setProperty("text", "rtsp://192.0.2.10/live")
    context = _qml_value(dialog.property("editContext"))
    assert context["requestId"]
    if stale_target == "scene":
        other = next(scene.id for scene in controller.document.scenes if scene.id != context["sceneId"])
        widget.bridge.selectScene(other)
    else:
        widget.bridge.createSceneProfile("Other scene profile")
        profile = next(profile for profile in widget.bridge.sceneProfiles if not profile["active"])
        widget.bridge.activateSceneProfile(profile["id"])
    assert QMetaObject.invokeMethod(dialog, "save")
    assert dialog.property("visible")
    assert _qml_value(dialog.property("editContext")) == context
    assert alias.property("text") == "Lectern"
    assert len(workspace.configured_cameras) == count
    assert dialog.findChild(QObject, "cameraSaveError").property("text")
    assert QMetaObject.invokeMethod(dialog, "close")


def test_network_existing_choice_searches_reuses_and_does_not_edit_shared_name(
    scene_editor_factory, tmp_path,
) -> None:
    workspace, controller, widget, _close = scene_editor_factory(_profile_paths(tmp_path))
    camera_id = widget.bridge.addCamera({
        "kind": "rtsp_camera", "name": "Rear connection", "layerName": "Rear",
        "uri": "rtsp://192.0.2.20/live",
    }, widget.bridge.sourceEditContext())
    assert camera_id
    source_id = controller.document.scene(widget.bridge.selectedSceneId).layers[-1].source_id
    widget.resize(1000, 760)
    widget.show()
    QCoreApplication.processEvents()
    dialog = widget._qml.rootObject().findChild(QObject, "scenesCameraDialog")
    assert QMetaObject.invokeMethod(dialog, "openForCamera", Q_ARG("QVariant", "rtsp_camera"))
    assert dialog.property("connectionChoicePending")
    assert not dialog.findChild(QObject, "cameraConnectionNameField").property("visible")
    assert not dialog.findChild(QObject, "cameraSaveButton").property("enabled")
    selector = dialog.findChild(QObject, "cameraNetworkSelector")
    assert selector.property("selectedId") == ""
    search = selector.findChild(QObject, "cameraNetworkSelectorSearch")
    search.setProperty("text", "rear")
    assert len(_qml_value(selector.property("filteredOptions"))) == 1
    search.forceActiveFocus()
    QTest.keyClick(widget._qml, Qt.Key.Key_Return)
    assert dialog.property("cameraId") == source_id
    assert not dialog.property("connectionChoicePending")
    assert dialog.property("reusingCamera")
    _set_edited_text(dialog.findChild(QObject, "cameraLayerNameField"), "Rear detail")
    assert QMetaObject.invokeMethod(dialog, "save")
    assert not dialog.property("visible")
    assert next(camera for camera in workspace.configured_cameras if camera.id == source_id).name == "Rear connection"
    layers = [layer for layer in controller.document.scene(widget.bridge.selectedSceneId).layers if layer.source_id == source_id]
    assert [layer.name for layer in layers] == ["Rear", "Rear detail"]
    assert QMetaObject.invokeMethod(dialog, "openForCamera", Q_ARG("QVariant", "rtsp_camera"))
    assert dialog.property("connectionChoicePending")
    selector.findChild(QObject, "cameraNetworkSelectorSearch").forceActiveFocus()
    QTest.keyClick(widget._qml, Qt.Key.Key_Return)
    assert not dialog.property("connectionChoicePending")
    assert dialog.property("cameraId") == ""
    assert dialog.findChild(QObject, "cameraConnectionNameField").property("visible")
    assert QMetaObject.invokeMethod(dialog, "close")


@pytest.mark.parametrize("camera_scene", [True, False])
def test_layer_rename_f2_preserves_shared_camera_and_rejects_stale_context(
    scene_editor_factory, tmp_path, camera_scene,
) -> None:
    workspace, controller, widget, _close = scene_editor_factory(_profile_paths(tmp_path))
    scene_id = CAMERA_SCENE_ID if camera_scene else next(
        scene.id for scene in controller.document.scenes if scene.id != CAMERA_SCENE_ID
    )
    widget.bridge.selectScene(scene_id)
    layer_id = widget.bridge.layersModel.get(0)["id"]
    widget.bridge.selectLayer(layer_id)
    widget.resize(1000, 760)
    show_and_activate(widget)
    canvas = widget._qml.rootObject().findChild(QQuickItem, "scenesCanvas")
    canvas.forceActiveFocus()
    QTest.keyClick(widget._qml, Qt.Key.Key_F2)
    dialog = widget._qml.rootObject().findChild(QObject, "scenesRenameLayerDialog")
    assert _wait_until(lambda: dialog.property("visible"))
    name = dialog.findChild(QObject, "scenesRenameLayerNameField")
    name.setProperty("text", "  ")
    assert QMetaObject.invokeMethod(dialog, "save")
    assert dialog.property("visible")
    shared_names = [camera.name for camera in workspace.configured_cameras]
    name.setProperty("text", "Speaker")
    assert QMetaObject.invokeMethod(dialog, "save")
    assert not dialog.property("visible")
    assert widget.bridge.selectedLayer["name"] == "Speaker"
    assert [camera.name for camera in workspace.configured_cameras] == shared_names
    assert QMetaObject.invokeMethod(dialog, "openForLayer")
    name.setProperty("text", "Stale rename")
    other = next(scene.id for scene in controller.document.scenes if scene.id != scene_id)
    widget.bridge.selectScene(other)
    assert QMetaObject.invokeMethod(dialog, "save")
    assert dialog.property("visible")
    assert dialog.findChild(QObject, "scenesRenameLayerError").property("text")
    assert next(layer for layer in controller.document.scene(scene_id).layers if layer.id == layer_id).name == "Speaker"
    assert QMetaObject.invokeMethod(dialog, "close")


def test_nested_scene_search_disables_cycles_and_captures_target_context(
    scene_editor_factory, tmp_path,
) -> None:
    _workspace, controller, widget, _close = scene_editor_factory(_profile_paths(tmp_path))
    widget.bridge.createScene("Outer composition")
    outer_id = widget.bridge.selectedSceneId
    assert widget.bridge.addSceneReference(CAMERA_SCENE_ID, "Camera inset", widget.bridge.sourceEditContext())
    widget.bridge.selectScene(CAMERA_SCENE_ID)
    widget.resize(1000, 760)
    widget.show()
    QCoreApplication.processEvents()
    root = widget._qml.rootObject()
    dialog = root.findChild(QObject, "scenesReferenceDialog")
    assert QMetaObject.invokeMethod(dialog, "openForScene")
    choices = _qml_value(dialog.property("choices"))
    cyclic = next(choice for choice in choices if choice["id"] == outer_id)
    assert cyclic["available"] is False and cyclic["reason"]
    selector = dialog.findChild(QObject, "scenesReferenceSelector")
    search = selector.findChild(QObject, "scenesReferenceSelectorSearch")
    search.setProperty("text", "Outer")
    QCoreApplication.processEvents()
    assert len(_qml_value(selector.property("filteredOptions"))) == 1
    search.forceActiveFocus()
    QTest.keyClick(widget._qml, Qt.Key.Key_Return)
    assert dialog.property("sceneId") == ""
    assert not dialog.findChild(QObject, "scenesReferenceAddButton").property("enabled")
    search.setProperty("text", "Content")
    QCoreApplication.processEvents()
    QTest.keyClick(widget._qml, Qt.Key.Key_Return)
    assert dialog.property("canAdd")
    name = dialog.findChild(QObject, "scenesReferenceNameField")
    _set_edited_text(name, "Content inset")
    assert QMetaObject.invokeMethod(dialog, "save")
    assert not dialog.property("visible")
    assert controller.document.scene(CAMERA_SCENE_ID).layers[-1].name == "Content inset"



def test_camera_configuration_updates_shared_settings_and_keeps_layer_alias(
    scene_editor_factory, tmp_path,
) -> None:
    workspace, controller, widget, _close = scene_editor_factory(_profile_paths(tmp_path))
    widget.resize(1000, 760)
    widget.show()
    QCoreApplication.processEvents()
    root = widget._qml.rootObject()
    dialog = root.findChild(QObject, "scenesCameraDialog")
    assert QMetaObject.invokeMethod(dialog, "openForCamera", Q_ARG("QVariant", "rtsp_camera"))
    _set_edited_text(dialog.findChild(QObject, "cameraConnectionNameField"), "Room connection")
    _set_edited_text(dialog.findChild(QObject, "cameraLayerNameField"), "Speaker inset")
    dialog.findChild(QObject, "cameraUriField").setProperty("text", "rtsp://192.0.2.30/live")
    assert QMetaObject.invokeMethod(dialog, "save")
    assert not dialog.property("visible")
    scene = controller.document.scene(widget.bridge.selectedSceneId)
    layer = next(layer for layer in scene.layers if layer.name == "Speaker inset")
    # Repeated Enter/click on the completed draft must not insert another occurrence.
    assert QMetaObject.invokeMethod(dialog, "save")
    assert controller.document.scene(scene.id).layers == scene.layers
    widget.bridge.selectLayer(layer.id)
    assert QMetaObject.invokeMethod(root.findChild(QObject, "scenesConfigureCameraMenuItem"), "triggered")
    assert dialog.property("visible")
    assert not dialog.property("addToScene")
    assert dialog.property("cameraId") == layer.source_id
    assert not dialog.findChild(QObject, "cameraLayerNameField").property("visible")
    _set_edited_text(dialog.findChild(QObject, "cameraConnectionNameField"), "Renamed connection")
    assert QMetaObject.invokeMethod(dialog, "save")
    assert not dialog.property("visible")
    assert next(camera for camera in workspace.configured_cameras if camera.id == layer.source_id).name == "Renamed connection"
    assert next(current for current in controller.document.scene(scene.id).layers if current.id == layer.id).name == "Speaker inset"


def test_ambiguous_local_device_blocks_creation_with_inline_explanation(
    scene_editor_factory, tmp_path, monkeypatch,
) -> None:
    workspace, controller, widget, _close = scene_editor_factory(_profile_paths(tmp_path))
    device = LocalCameraDevice(
        "camera://ambiguous", "Room camera", False,
        (LocalVideoFormat(CameraMediaType.RAW, "NV12", 1280, 720, 30, 1),),
        LocalCameraProbe(LocalCameraProbeStatus.READY, "libobs"),
    )
    controller._set_local_cameras(LocalCameraDiscovery(
        supported=True, ready=True, generation=1, devices=(device,),
    ))
    monkeypatch.setattr(controller, "refresh_local_cameras", lambda force=True: None)
    original_lookup = workspace.local_camera_for_device

    def lookup(device_id):
        if device_id == device.device_id:
            raise LocalCameraConflictError("Conflicting connections")
        return original_lookup(device_id)

    monkeypatch.setattr(workspace, "local_camera_for_device", lookup)
    widget.resize(1000, 760)
    widget.show()
    QCoreApplication.processEvents()
    dialog = widget._qml.rootObject().findChild(QObject, "scenesCameraDialog")
    assert QMetaObject.invokeMethod(dialog, "openForCamera", Q_ARG("QVariant", "local_camera"))
    _choose_local_device(dialog, device.device_id)
    assert dialog.property("deviceConflict")
    assert not dialog.property("editingSettings")
    assert not dialog.findChild(QObject, "cameraSaveButton").property("enabled")
    message = dialog.findChild(QObject, "cameraDeviceConflictMessage")
    assert message.property("visible")
    assert "conflicting camera connections" in message.property("text")
    cameras = workspace.configured_cameras
    assert QMetaObject.invokeMethod(dialog, "save")
    assert dialog.property("visible")
    assert workspace.configured_cameras == cameras
    monkeypatch.setattr(workspace, "local_camera_for_device", original_lookup)
    _choose_local_device(dialog, device.device_id)
    assert not dialog.property("deviceConflict")
    assert dialog.findChild(QObject, "cameraSaveButton").property("enabled")
    assert QMetaObject.invokeMethod(dialog, "close")


@pytest.mark.parametrize("viewport", [(420, 540), (760, 620)])
@pytest.mark.parametrize("kind", ["local_camera", "rtsp_camera"])
def test_source_dialog_keeps_actions_visible_while_advanced_body_scrolls(
    scene_editor_factory, tmp_path, monkeypatch, viewport, kind,
) -> None:
    _workspace, controller, widget, _close = scene_editor_factory(_profile_paths(tmp_path))
    monkeypatch.setattr(controller, "refresh_local_cameras", lambda force=True: None)
    controller._set_local_cameras(LocalCameraDiscovery(
        supported=True, ready=True, generation=1,
        devices=(LocalCameraDevice(
            "camera://physical", "Lectern camera", False,
            (LocalVideoFormat(CameraMediaType.RAW, "NV12", 1280, 720, 30, 1),),
            LocalCameraProbe(LocalCameraProbeStatus.READY, "libobs"),
        ),),
    ))
    widget.resize(*viewport)
    widget.show()
    QCoreApplication.processEvents()
    dialog = widget._qml.rootObject().findChild(QObject, "scenesCameraDialog")
    assert QMetaObject.invokeMethod(dialog, "openForCamera", Q_ARG("QVariant", kind))
    dialog.setProperty("advancedExpanded", True)
    QCoreApplication.processEvents()
    header = dialog.property("header")
    footer = dialog.property("footer")
    scroll = dialog.property("contentItem")
    flickable = scroll.property("contentItem")
    save = dialog.findChild(QQuickItem, "cameraSaveButton")
    header_position = header.mapToScene(QPointF())
    footer_position = footer.mapToScene(QPointF())
    assert header_position.y() >= 0
    assert footer_position.y() + footer.height() <= widget._qml.height() + 1
    assert save.mapToScene(QPointF()).x() + save.width() <= widget._qml.width() + 1
    assert float(scroll.property("contentWidth")) <= scroll.width() + 1
    assert float(flickable.property("contentHeight")) > flickable.height()
    flickable.setProperty("contentY", float(flickable.property("contentHeight")) - flickable.height())
    QCoreApplication.processEvents()
    assert header.mapToScene(QPointF()) == header_position
    assert footer.mapToScene(QPointF()) == footer_position
    assert save.isVisible()
    assert QMetaObject.invokeMethod(dialog, "close")


def test_rename_footer_insets_actions_from_dialog_edges(scene_editor_factory, tmp_path) -> None:
    _workspace, _controller, widget, _close = scene_editor_factory(_profile_paths(tmp_path))
    widget.bridge.selectScene(CAMERA_SCENE_ID)
    widget.bridge.selectLayer("configured-camera-layer")
    widget.resize(420, 540)
    widget.show()
    QCoreApplication.processEvents()
    dialog = widget._qml.rootObject().findChild(QObject, "scenesRenameLayerDialog")
    assert QMetaObject.invokeMethod(dialog, "openForLayer")
    QCoreApplication.processEvents()
    footer = dialog.property("footer")
    save = dialog.findChild(QQuickItem, "scenesRenameLayerSaveButton")
    position = save.mapToItem(footer, QPointF())
    assert footer.width() - position.x() - save.width() >= 18
    assert footer.height() - position.y() - save.height() >= 18
    assert not dialog.property("nameError")
    assert save.property("enabled")  # The layer's own unchanged name remains valid.
    assert QMetaObject.invokeMethod(dialog, "close")


@pytest.mark.parametrize("flow", [
    "rename", "new_camera", "reuse_camera", "new_local_camera", "reuse_local_camera", "scene_reference",
])
def test_source_names_validate_live_and_block_duplicate_submissions(
    scene_editor_factory, tmp_path, monkeypatch, flow,
) -> None:
    workspace, controller, widget, _close = scene_editor_factory(_profile_paths(tmp_path))
    bridge = widget.bridge
    scene_id = bridge.selectedSceneId
    original = controller.document.scene(scene_id).layers[0]
    if flow == "rename":
        added = bridge.addConfiguredCamera(DEFAULT_CAMERA_SOURCE_ID, "Inset", bridge.sourceEditContext())
        assert added
        bridge.selectLayer(added)
    elif flow == "reuse_camera":
        assert bridge.addCamera({
            "kind": "rtsp_camera", "name": "Room connection", "layerName": "Room inset",
            "uri": "rtsp://192.0.2.10/live",
        }, bridge.sourceEditContext())
    elif flow in ("new_local_camera", "reuse_local_camera"):
        device = LocalCameraDevice(
            "camera://physical", "Room camera", False,
            (LocalVideoFormat(CameraMediaType.RAW, "NV12", 1280, 720, 30, 1),),
            LocalCameraProbe(LocalCameraProbeStatus.READY, "libobs"),
        )
        controller._set_local_cameras(LocalCameraDiscovery(
            supported=True, ready=True, generation=1, devices=(device,),
        ))
        monkeypatch.setattr(controller, "refresh_local_cameras", lambda force=True: None)
        if flow == "reuse_local_camera":
            workspace.upsert_camera(SourceDefinition(
                id="registered-room", name="Room camera", kind=SourceKind.LOCAL_CAMERA,
                configuration=LocalCameraConfig(device_id=device.device_id),
            ), add_to_active_document=True)
    widget.resize(760, 620)
    widget.show()
    QCoreApplication.processEvents()
    root = widget._qml.rootObject()
    if flow == "rename":
        dialog = root.findChild(QObject, "scenesRenameLayerDialog")
        assert QMetaObject.invokeMethod(dialog, "openForLayer")
        name = dialog.findChild(QObject, "scenesRenameLayerNameField")
        error_name = "scenesRenameLayerNameError"
        save_name = "scenesRenameLayerSaveButton"
        submission_error_name = "scenesRenameLayerError"
    elif flow == "scene_reference":
        dialog = root.findChild(QObject, "scenesReferenceDialog")
        assert QMetaObject.invokeMethod(dialog, "openForScene")
        choice = next(choice for choice in _qml_value(dialog.property("choices")) if choice["available"])
        assert QMetaObject.invokeMethod(dialog, "selectScene", Q_ARG("QVariant", choice))
        name = dialog.findChild(QObject, "scenesReferenceNameField")
        error_name = "scenesReferenceNameError"
        save_name = "scenesReferenceAddButton"
        submission_error_name = "scenesReferenceError"
    else:
        dialog = root.findChild(QObject, "scenesCameraDialog")
        local = flow in ("new_local_camera", "reuse_local_camera")
        kind = "local_camera" if local else "rtsp_camera"
        assert QMetaObject.invokeMethod(dialog, "openForCamera", Q_ARG("QVariant", kind))
        if local:
            assert dialog.property("reusingCamera") == (flow == "reuse_local_camera")
        elif flow == "reuse_camera":
            selector = dialog.findChild(QObject, "cameraNetworkSelector")
            selector.findChild(QObject, "cameraNetworkSelectorSearch").setProperty("text", "Room")
            assert QMetaObject.invokeMethod(selector, "chooseCurrent")
            assert dialog.property("reusingCamera")
        else:
            _set_edited_text(dialog.findChild(QObject, "cameraConnectionNameField"), "Room connection")
            dialog.findChild(QObject, "cameraUriField").setProperty("text", "rtsp://192.0.2.10/live")
        name = dialog.findChild(QObject, "cameraLayerNameField")
        error_name = "cameraLayerNameError"
        save_name = "cameraSaveButton"
        submission_error_name = "cameraSaveError"
    _set_edited_text(name, "  " + original.name.swapcase() + "  ")
    error = dialog.findChild(QObject, error_name)
    assert error is not None
    assert error.property("visible")
    assert error.property("text") == "A source with this name already exists in this scene."
    save = dialog.findChild(QObject, save_name)
    assert not save.property("enabled")
    layers = controller.document.scene(scene_id).layers
    assert QMetaObject.invokeMethod(dialog, "save")
    name.forceActiveFocus()
    QTest.keyClick(widget._qml, Qt.Key.Key_Return)
    assert dialog.property("visible")
    assert controller.document.scene(scene_id).layers == layers
    # A rejected bridge submission must not leave its old error beside a corrected draft.
    assert not bridge.addConfiguredCamera(DEFAULT_CAMERA_SOURCE_ID, original.name, bridge.sourceEditContext())
    assert bridge.sourceEditError
    assert dialog.findChild(QObject, submission_error_name).property("text")
    # "Camera" already names a layer in another scene, which must not conflict.
    _set_edited_text(name, "Camera")
    assert not error.property("visible")
    assert not dialog.findChild(QObject, submission_error_name).property("text")
    assert save.property("enabled")
    # Revalidate a draft when another layer acquires and then releases its name.
    conflict = bridge.addConfiguredCamera(DEFAULT_CAMERA_SOURCE_ID, "Camera", bridge.sourceEditContext())
    assert conflict
    assert error.property("visible")
    assert not save.property("enabled")
    assert bridge.renameLayer(conflict, "Another inset", bridge.sourceEditContext())
    assert not error.property("visible")
    assert save.property("enabled")
    assert QMetaObject.invokeMethod(dialog, "save")
    assert not dialog.property("visible")
    assert any(layer.name == "Camera" for layer in controller.document.scene(scene_id).layers)


class _Onvif:
    def __init__(self, *, cameras=(), details=None, error=None) -> None:
        self.cameras = tuple(cameras)
        self.details = details
        self.error = error
        self.queries: list[str] = []

    def discover(self, cancellation=None):
        return self.cameras

    def query(self, device_service, credentials, cancellation=None):
        self.queries.append(device_service)
        if self.error is not None:
            raise self.error
        return self.details


_ONVIF_CAMERA = OnvifDiscoveredCamera(
    key="urn:uuid:acme",
    device_service="http://192.0.2.40/onvif/device_service",
    host="192.0.2.40",
    port=80,
    name="Acme",
    hardware="PTZ-200",
    location="Hall",
)
_ONVIF_DETAILS = OnvifDeviceDetails(
    device_service="http://192.0.2.40/onvif/device_service",
    ptz_endpoint="http://192.0.2.40/onvif/ptz_service",
    profiles=(
        OnvifMediaProfile("main", "MainStream", "rtsp://192.0.2.40/main", True),
        OnvifMediaProfile("sub", "SubStream", "rtsp://192.0.2.40/sub", False),
    ),
)


def _open_network_camera_dialog(widget, onvif: _Onvif):
    widget.bridge._onvif = onvif
    widget.resize(1000, 760)
    widget.show()
    QCoreApplication.processEvents()
    dialog = widget._qml.rootObject().findChild(QObject, "scenesCameraDialog")
    assert QMetaObject.invokeMethod(dialog, "openForCamera", Q_ARG("QVariant", "rtsp_camera"))
    return dialog


def _find_cameras_on_the_network(dialog) -> None:
    dialog.findChild(QObject, "cameraFindNetworkButton").clicked.emit()
    assert _wait_until(
        lambda: any(choice.get("discovered") for choice in _qml_value(dialog.property("networkChoices"))),
        timeout_ms=5000,
    )


def _choose_network_option(widget, dialog, search_text: str) -> None:
    selector = dialog.findChild(QObject, "cameraNetworkSelector")
    search = selector.findChild(QObject, "cameraNetworkSelectorSearch")
    search.setProperty("text", search_text)
    QCoreApplication.processEvents()
    search.forceActiveFocus()
    QTest.keyClick(widget._qml, Qt.Key.Key_Return)
    QCoreApplication.processEvents()


def test_found_network_camera_fills_its_stream_and_ptz_settings(
    scene_editor_factory, tmp_path,
) -> None:
    workspace, controller, widget, _close = scene_editor_factory(_profile_paths(tmp_path))
    onvif = _Onvif(cameras=[_ONVIF_CAMERA], details=_ONVIF_DETAILS)
    dialog = _open_network_camera_dialog(widget, onvif)

    _find_cameras_on_the_network(dialog)
    assert dialog.findChild(QObject, "cameraFindNetworkStatus").property("text") == "Cameras found: 1"
    discovered = next(
        choice for choice in _qml_value(dialog.property("networkChoices")) if choice.get("discovered")
    )
    assert discovered["name"] == "Acme PTZ-200"
    assert discovered["reason"] == "192.0.2.40 · Hall · Found on the network"

    _choose_network_option(widget, dialog, "Acme")
    uri = dialog.findChild(QObject, "cameraUriField")
    assert _wait_until(lambda: uri.property("text") == "rtsp://192.0.2.40/main", timeout_ms=5000)
    assert onvif.queries == ["http://192.0.2.40/onvif/device_service"]
    assert dialog.findChild(QObject, "cameraConnectionNameField").property("text") == "Acme PTZ-200"
    assert dialog.findChild(QObject, "cameraLayerNameField").property("text") == "Acme PTZ-200"
    assert dialog.findChild(QObject, "cameraStreamCombo").property("visible")
    assert dialog.property("ptzProtocol") == "onvif"
    assert dialog.findChild(QObject, "cameraDiscoveredStatus").property("text").startswith("Connected.")
    assert dialog.findChild(QObject, "cameraNetworkSelector").property("selectedId") == "onvif:urn:uuid:acme"

    assert QMetaObject.invokeMethod(dialog, "selectStream", Q_ARG("QVariant", 1))
    assert uri.property("text") == "rtsp://192.0.2.40/sub"
    assert QMetaObject.invokeMethod(dialog, "save")
    assert not dialog.property("visible")

    camera = next(camera for camera in workspace.configured_cameras if camera.name == "Acme PTZ-200")
    assert camera.configuration.uri == "rtsp://192.0.2.40/sub"
    # The sub stream cannot move, so PTZ keeps the profile that can.
    assert camera.configuration.ptz_binding.endpoint == "http://192.0.2.40/onvif/ptz_service"
    assert camera.configuration.ptz_binding.profile_token == "main"


def test_found_network_camera_asks_for_its_login_when_refused(
    scene_editor_factory, tmp_path,
) -> None:
    _workspace, _controller, widget, _close = scene_editor_factory(_profile_paths(tmp_path))
    onvif = _Onvif(cameras=[_ONVIF_CAMERA], error=OnvifDiscoveryError("onvif_authentication_failed"))
    dialog = _open_network_camera_dialog(widget, onvif)
    _find_cameras_on_the_network(dialog)

    _choose_network_option(widget, dialog, "Acme")

    status = dialog.findChild(QObject, "cameraDiscoveredStatus")
    assert _wait_until(lambda: "needs its login" in status.property("text"), timeout_ms=5000)
    assert dialog.findChild(QObject, "cameraDiscoveredConnectRow").property("visible")
    assert dialog.findChild(QObject, "cameraUriField").property("text") == ""
    assert dialog.property("ptzProtocol") == ""

    onvif.error = None
    onvif.details = _ONVIF_DETAILS
    dialog.findChild(QObject, "cameraDiscoveredConnectButton").clicked.emit()
    assert _wait_until(
        lambda: dialog.findChild(QObject, "cameraUriField").property("text") == "rtsp://192.0.2.40/main",
        timeout_ms=5000,
    )
    assert QMetaObject.invokeMethod(dialog, "close")


def test_ptz_finder_reads_onvif_settings_from_the_camera_address(
    scene_editor_factory, tmp_path,
) -> None:
    _workspace, _controller, widget, _close = scene_editor_factory(_profile_paths(tmp_path))
    onvif = _Onvif(details=_ONVIF_DETAILS)
    dialog = _open_network_camera_dialog(widget, onvif)
    _choose_network_option(widget, dialog, "New")
    dialog.findChild(QObject, "cameraUriField").setProperty("text", "rtsp://192.0.2.40:554/live")
    QCoreApplication.processEvents()

    dialog.findChild(QObject, "cameraPtzFindButton").clicked.emit()
    QCoreApplication.processEvents()
    choices = _qml_value(dialog.property("ptzFinderChoices"))
    assert choices[0]["id"] == "__address__"
    assert choices[0]["deviceService"] == "http://192.0.2.40/onvif/device_service"
    assert QMetaObject.invokeMethod(dialog, "queryPtz", Q_ARG("QVariant", choices[0]))

    status = dialog.findChild(QObject, "cameraPtzFinderStatus")
    assert _wait_until(
        lambda: status.property("text") == "PTZ settings filled in from the camera.", timeout_ms=5000,
    )
    assert not dialog.property("ptzFinderOpen")
    assert _qml_value(dialog.property("ptzProfiles")) == [
        {"token": "main", "name": "MainStream", "uri": "rtsp://192.0.2.40/main", "ptz": True,
         "username": "", "password": ""},
    ]
    assert QMetaObject.invokeMethod(dialog, "close")


def test_address_search_finds_a_camera_behind_a_router(scene_editor_factory, tmp_path) -> None:
    _workspace, _controller, widget, _close = scene_editor_factory(_profile_paths(tmp_path))

    class _AddressOnvif(_Onvif):
        def search(self, target, cancellation=None):
            self.queries.append(f"search:{target}")
            return self.cameras

    onvif = _AddressOnvif(cameras=[_ONVIF_CAMERA], details=_ONVIF_DETAILS)
    dialog = _open_network_camera_dialog(widget, onvif)
    field = dialog.findChild(QObject, "cameraSearchAddressField")
    button = dialog.findChild(QObject, "cameraSearchAddressButton")
    assert not button.property("enabled")

    field.setProperty("text", "192.0.2.0/24")
    QCoreApplication.processEvents()
    assert button.property("enabled")
    button.clicked.emit()

    assert _wait_until(
        lambda: any(choice.get("discovered") for choice in _qml_value(dialog.property("networkChoices"))),
        timeout_ms=5000,
    )
    assert onvif.queries == ["search:192.0.2.0/24"]
    assert dialog.findChild(QObject, "cameraFindNetworkStatus").property("text") == "Cameras found: 1"
    assert QMetaObject.invokeMethod(dialog, "close")


def test_choosing_a_found_camera_that_is_saved_reuses_its_connection(
    scene_editor_factory, tmp_path,
) -> None:
    workspace, _controller, widget, _close = scene_editor_factory(_profile_paths(tmp_path))
    saved_id = widget.bridge.addCamera({
        "kind": "rtsp_camera", "name": "Hall", "layerName": "Hall",
        "uri": "rtsp://192.0.2.40:554/live",
    }, widget.bridge.sourceEditContext())
    assert saved_id
    source_id = next(camera.id for camera in workspace.configured_cameras if camera.name == "Hall")
    onvif = _Onvif(cameras=[_ONVIF_CAMERA], details=_ONVIF_DETAILS)
    dialog = _open_network_camera_dialog(widget, onvif)
    _find_cameras_on_the_network(dialog)

    _choose_network_option(widget, dialog, "Acme")

    assert dialog.property("cameraId") == source_id
    assert dialog.property("reusingCamera")
    assert onvif.queries == []  # nothing to ask: the saved connection is reused
    count = len(workspace.configured_cameras)
    _set_edited_text(dialog.findChild(QObject, "cameraLayerNameField"), "Hall again")
    assert QMetaObject.invokeMethod(dialog, "save")
    assert len(workspace.configured_cameras) == count



def test_ptz_finder_keeps_the_stream_login_it_succeeded_with(scene_editor_factory, tmp_path) -> None:
    _workspace, _controller, widget, _close = scene_editor_factory(_profile_paths(tmp_path))
    onvif = _Onvif(details=_ONVIF_DETAILS)
    dialog = _open_network_camera_dialog(widget, onvif)
    _choose_network_option(widget, dialog, "New")
    dialog.findChild(QObject, "cameraUriField").setProperty("text", "rtsp://192.0.2.40:554/live")
    dialog.findChild(QObject, "cameraStreamUsernameField").setProperty("text", "operator")
    dialog.findChild(QObject, "cameraStreamPasswordField").setProperty("text", "stream-secret")
    QCoreApplication.processEvents()
    choices = _qml_value(dialog.property("ptzFinderChoices"))

    assert QMetaObject.invokeMethod(dialog, "queryPtz", Q_ARG("QVariant", choices[0]))
    status = dialog.findChild(QObject, "cameraPtzFinderStatus")
    assert _wait_until(
        lambda: status.property("text") == "PTZ settings filled in from the camera.", timeout_ms=5000,
    )

    # Saving must not drop the login the camera just accepted.
    assert dialog.findChild(QObject, "cameraPtzUsernameField").property("text") == "operator"
    assert dialog.findChild(QObject, "cameraPtzPasswordField").property("text") == "stream-secret"
    assert QMetaObject.invokeMethod(dialog, "close")


@pytest.mark.parametrize("sub_login", [
    ("sub-viewer", "sub-secret"),
    ("viewer", "sub-secret"),
    ("", ""),
])
def test_found_camera_stream_login_follows_selected_profile(
    scene_editor_factory, tmp_path, monkeypatch, sub_login,
) -> None:
    workspace, _controller, widget, _close = scene_editor_factory(_profile_paths(tmp_path))
    saved_credentials = []
    monkeypatch.setattr(widget.bridge, "_credentials", SimpleNamespace(
        save=lambda credentials: saved_credentials.append(credentials) or "stream-credential",
    ))
    details = OnvifDeviceDetails(
        device_service=_ONVIF_DETAILS.device_service,
        ptz_endpoint="",
        profiles=(
            OnvifMediaProfile(
                "main", "MainStream", "rtsp://192.0.2.40/main", False,
                stream_username="viewer", stream_password="stream-secret",
            ),
            OnvifMediaProfile(
                "sub", "SubStream", "rtsp://192.0.2.40/sub", False,
                stream_username=sub_login[0], stream_password=sub_login[1],
            ),
        ),
    )
    onvif = _Onvif(cameras=[_ONVIF_CAMERA], details=details)
    dialog = _open_network_camera_dialog(widget, onvif)
    _find_cameras_on_the_network(dialog)

    _choose_network_option(widget, dialog, "Acme")

    uri = dialog.findChild(QObject, "cameraUriField")
    assert _wait_until(lambda: uri.property("text") == "rtsp://192.0.2.40/main", timeout_ms=5000)
    assert dialog.findChild(QObject, "cameraStreamUsernameField").property("text") == "viewer"
    assert dialog.findChild(QObject, "cameraStreamPasswordField").property("text") == "stream-secret"
    for index in (1, 0, 1):
        assert QMetaObject.invokeMethod(dialog, "selectStream", Q_ARG("QVariant", index))
        expected = sub_login if index else ("viewer", "stream-secret")
        assert dialog.findChild(QObject, "cameraStreamUsernameField").property("text") == expected[0]
        assert dialog.findChild(QObject, "cameraStreamPasswordField").property("text") == expected[1]

    assert QMetaObject.invokeMethod(dialog, "save")
    assert not dialog.property("visible")
    camera = next(camera for camera in workspace.configured_cameras if camera.name == "Acme PTZ-200")
    assert camera.configuration.uri == "rtsp://192.0.2.40/sub"
    assert camera.credential_ref == ("stream-credential" if sub_login[0] else "")
    assert [(login.username, login.password) for login in saved_credentials] == (
        [sub_login] if sub_login[0] else []
    )


@pytest.mark.parametrize("edit_before_profile", [True, False])
@pytest.mark.parametrize("manual_login", [
    ("operator", "operator-secret"),
    (None, "corrected-secret"),
    ("viewer", None),
    ("", ""),
])
def test_selecting_stream_preserves_manual_login_until_dialog_is_reopened(
    scene_editor_factory, tmp_path, manual_login, edit_before_profile,
) -> None:
    _workspace, _controller, widget, _close = scene_editor_factory(_profile_paths(tmp_path))
    dialog = _open_network_camera_dialog(widget, _Onvif())
    profiles = [
        {"uri": "rtsp://192.0.2.40/main", "username": "viewer", "password": "stream-secret"},
        {"uri": "rtsp://192.0.2.40/sub", "username": "sub-viewer", "password": "sub-secret"},
    ]
    dialog.setProperty("onvifStreams", profiles)
    if not edit_before_profile:
        assert QMetaObject.invokeMethod(dialog, "selectStream", Q_ARG("QVariant", 0))
    username = dialog.findChild(QObject, "cameraStreamUsernameField")
    password = dialog.findChild(QObject, "cameraStreamPasswordField")
    for field, value in zip((username, password), manual_login, strict=True):
        if value is not None:
            _set_edited_text(field, value)
    expected = (username.property("text"), password.property("text"))

    assert QMetaObject.invokeMethod(dialog, "selectStream", Q_ARG("QVariant", 1))
    assert dialog.findChild(QObject, "cameraUriField").property("text") == profiles[1]["uri"]
    assert (username.property("text"), password.property("text")) == expected

    assert QMetaObject.invokeMethod(dialog, "close")
    assert QMetaObject.invokeMethod(dialog, "openForCamera", Q_ARG("QVariant", "rtsp_camera"))
    dialog.setProperty("onvifStreams", profiles)
    assert QMetaObject.invokeMethod(dialog, "selectStream", Q_ARG("QVariant", 1))
    assert (username.property("text"), password.property("text")) == ("sub-viewer", "sub-secret")
