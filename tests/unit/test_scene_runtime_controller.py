from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack
from concurrent.futures import CancelledError, Future
from dataclasses import replace
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
from typing import cast

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QThread, QTimer

from solin.controllers import scene_runtime_controller
from solin.controllers.scene_runtime_controller import (
    ScenePtzEvent,
    SceneRuntimeController,
    content_category_for_projection,
)
from solin.core.scenes.application import SceneDocumentService
from solin.core.scenes.camera_discovery_process import CAMERA_DISCOVERY_DEADLINE_MS
from solin.core.scenes.engine import (
    DEFAULT_ENGINE_STARTUP_DEADLINE_MS,
    EngineHealthEvent,
    FrameChannelDescriptor,
    FrameChannelTransport,
    FrameEgressReadyEvent,
    FrameProducerKind,
    LocalCameraDevice,
    LocalCameraDiscovery,
    LocalCameraProbe,
    LocalCameraProbeStatus,
    LocalVideoFormat,
    LocalVideoResolutionRange,
    MediaPlaybackEvent,
    MediaPreviewUnavailableEvent,
    MediaPresentationReadyEvent,
    MediaTrackSelectedEvent,
    OutputHealthEvent,
    OutputWindowTarget,
    SceneEngine,
    SceneEngineAck,
    SceneEngineCapabilities,
    SceneEngineEvent,
    SceneEngineHealth,
    SceneEngineSnapshot,
    SceneEngineStatus,
    ScenePreparation,
    SceneSourcePreview,
    SourceHealthEvent,
    SourceHealthStatus,
    WindowOutputBus,
    WindowTargetLostEvent,
    scene_window_channel,
)
from solin.core.scenes.model import (
    DELIVERY_BUSES,
    BusId,
    CameraPreset,
    CameraMediaType,
    ContentCategory,
    Crop,
    DEFAULT_CAMERA_SOURCE_ID,
    LocalCameraConfig,
    NormalizedRect,
    OnvifPtzBinding,
    OutputMode,
    PtzTimeoutPolicy,
    RecallPtzPresetAction,
    SceneDocument,
    SceneLayer,
    SceneReferenceConfig,
    SceneValidationError,
    SourceDefinition,
    SourceKind,
    SolinContentConfig,
    SolinContentMode,
    TransitionKind,
    TransitionSpec,
    VideoColorRange,
    VideoColorSpace,
    VideoPixelFormat,
)
from solin.core.foundation.runtime_paths import ProfilePaths
from solin.core.scenes.ptz import (
    PtzControlKind,
    PtzControlResult,
    PtzRecallResult,
    PtzRecallStatus,
)
from solin.core.scenes.ipc_protocol import PROTOCOL_VERSION, SceneIpcEnvelope
from solin.core.scenes.output_health import OutputHealth, OutputHealthStatus
from solin.core.scenes.process_engine import (
    SceneEngineCommandRejectedError,
    SceneEngineProcessConfig,
    SceneEngineProcessError,
    SceneEngineRequestTimeoutError,
    SubprocessSceneEngine,
)
from solin.core.scenes.media_control import (
    ContentSourceKind,
    MediaPlaybackNativeState,
    MediaPlaybackState,
)
from solin.core.scenes.presets import (
    CAMERA_SCENE_ID,
    CONTENT_CAMERA_PIP_SCENE_ID,
    CONTENT_SCENE_ID,
    NO_SIGNAL_SCENE_ID,
    SceneSeedNames,
    create_default_scene_document,
)
from solin.core.scenes.runtime import (
    SceneRuntimeService,
    create_initial_runtime_state,
)
from tests._qt import wait_until


def _document() -> SceneDocument:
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
        document_id="test-scene-document",
        created_at="2026-08-02T12:00:00+00:00",
    )


def test_local_video_formats_enforce_the_native_media_budget() -> None:
    with pytest.raises(ValueError, match="media budget"):
        LocalVideoFormat(
            media_type=CameraMediaType.RAW,
            pixel_format="NV12",
            width=3840,
            height=3840,
            fps_numerator=30,
            fps_denominator=1,
        )
    with pytest.raises(ValueError, match="frame rate"):
        LocalVideoFormat(
            media_type=CameraMediaType.RAW,
            pixel_format="NV12",
            width=1920,
            height=1080,
            fps_numerator=120,
            fps_denominator=1,
        )


@pytest.mark.parametrize(
    ("numerator", "denominator"),
    [
        (10_000_000, 333_333),
        (10_000_000, 166_667),
        (2_147_483_647, 143_165_577),
        (2_147_483_647, 35_791_395),
        (1, 2_147_483_647),
    ],
)
def test_local_video_formats_preserve_exact_native_frame_rates(
    numerator: int, denominator: int
) -> None:
    video_format = LocalVideoFormat(
        media_type=CameraMediaType.JPEG,
        pixel_format="JPEG",
        width=1920,
        height=1080,
        fps_numerator=numerator,
        fps_denominator=denominator,
    )

    assert video_format.fps_numerator == numerator
    assert video_format.fps_denominator == denominator


@pytest.mark.parametrize(
    ("numerator", "denominator"),
    [
        (2_147_483_648, 2_147_483_647),
        (1, 2_147_483_648),
        (20_000_000, 666_666),
        (10_000_000, 166_666),
        (10_000_000, 0),
        (0, 1),
        (True, 1),
        (1, True),
    ],
)
def test_local_video_formats_reject_invalid_native_frame_rates(
    numerator: int, denominator: int
) -> None:
    with pytest.raises(ValueError):
        LocalVideoFormat(
            media_type=CameraMediaType.JPEG,
            pixel_format="JPEG",
            width=1920,
            height=1080,
            fps_numerator=numerator,
            fps_denominator=denominator,
        )


class _Projection:
    def __init__(self) -> None:
        self.state = {"type": "idle"}
        self.session_id = 0
        self.idle_media_path = ""
        self._listeners: set[Callable[[], None]] = set()

    def subscribe(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._listeners.add(listener)
        return lambda: self._listeners.discard(listener)

    def set_type(self, state_type: str) -> None:
        self.set_state({"type": state_type})

    def set_idle_media_path(self, path: str) -> None:
        self.idle_media_path = path
        for listener in tuple(self._listeners):
            listener()

    def set_state(self, state: dict[str, object]) -> None:
        self.state = state
        self.session_id += 1
        for listener in tuple(self._listeners):
            listener()


class _Workspace:
    def __init__(
        self,
        documents: SceneDocumentService,
        runtime: SceneRuntimeService,
    ) -> None:
        self.documents = documents
        self.runtime = runtime

    def subscribe(self, _listener: Callable) -> Callable[[], None]:
        return lambda: None

    def close(self) -> None:
        self.runtime.close()


class _Engine:
    generation = "engine-generation-1"

    def __init__(self) -> None:
        self.session_id = ""
        self.health = SceneEngineHealth(
            status=SceneEngineStatus.STOPPED,
            session_id="not-started",
            process_generation="not-started",
            process_id=None,
            last_heartbeat_monotonic=None,
            restart_count=0,
        )
        self.snapshots: list[tuple[str, SceneEngineSnapshot]] = []
        self.preparations: list[tuple[str, BusId, str, int, TransitionSpec]] = []
        self.preparation_content_media_epochs: list[int | None] = []
        self.preparation_content_source_kinds: list[ContentSourceKind] = []
        self.video_ready = True
        self.cleared_content_epochs: list[int] = []
        self.offscreen_frame_epochs: list[int] = []
        self.offscreen_video_epochs: list[int] = []
        self.takes: list[tuple[str, ScenePreparation]] = []
        self.outputs: list[tuple[str, BusId, bool]] = []
        self.renders: list[tuple[str, BusId, bool]] = []
        self.window_target_updates: list[
            tuple[str, tuple[OutputWindowTarget, ...]]
        ] = []
        self.preview_geometries = []
        self.editor_source_previews = []
        self.cancelled: list[str] = []
        self.stopped = False
        self.listener: Callable[[SceneEngineEvent], None] | None = None
        self.start_deadline_ms = 0

    def subscribe(
        self,
        listener: Callable[[SceneEngineEvent], None],
    ) -> Callable[[], None]:
        self.listener = listener
        return lambda: setattr(self, "listener", None)

    def emit_health(self, status: SceneEngineStatus) -> None:
        assert self.listener is not None
        self.listener(
            EngineHealthEvent(
                SceneEngineHealth(
                    status=status,
                    session_id=self.session_id,
                    process_generation=self.generation,
                    process_id=1234,
                    last_heartbeat_monotonic=10.0,
                    restart_count=1,
                )
            )
        )

    def start(
        self,
        *,
        session_id: str,
        deadline_ms: int,
    ) -> Future[SceneEngineCapabilities]:
        assert deadline_ms > 0
        self.start_deadline_ms = deadline_ms
        self.session_id = session_id
        return _completed(
            SceneEngineCapabilities(
                protocol_version=PROTOCOL_VERSION,
                process_generation=self.generation,
                local_cameras=True,
                rtsp_cameras=True,
                hardware_compositing=True,
                virtual_camera=True,
                program_recording=True,
                audio_input_capture=True,
                system_audio_capture=True,
            )
        )

    def hydrate(
        self,
        snapshot: SceneEngineSnapshot,
        *,
        request_id: str,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]:
        assert deadline_ms > 0
        self.snapshots.append((request_id, snapshot))
        return _completed(self._ack(request_id, snapshot.sequence, snapshot.document.revision))

    def reconcile_local_cameras(self, topology_revision, *, request_id, deadline_ms):
        return _completed(self._ack(request_id, 0, 0))

    def list_local_cameras(
        self,
        *,
        request_id: str,
        deadline_ms: int,
    ) -> Future[LocalCameraDiscovery]:
        assert request_id
        assert deadline_ms > 0
        return _completed(
            LocalCameraDiscovery(
                supported=True,
                ready=True,
                generation=1,
                devices=(
                    LocalCameraDevice(
                        device_id="camera://one",
                        display_name="Camera one",
                        software_device=False,
                        formats=(
                            LocalVideoFormat(
                                media_type=CameraMediaType.RAW,
                                pixel_format="NV12",
                                width=1920,
                                height=1080,
                                fps_numerator=30,
                                fps_denominator=1,
                            ),
                        ),
                        probe=LocalCameraProbe(
                            status=LocalCameraProbeStatus.READY,
                            backend="media_foundation",
                        ),
                    ),
                ),
            )
        )

    def set_content_presentation(
        self, content_media_epoch: int, *, source_kind: ContentSourceKind, document_revision: int,
        request_id: str, sequence: int, deadline_ms: int,
    ) -> Future[SceneEngineAck]:
        assert deadline_ms > 0
        if source_kind is ContentSourceKind.IDLE:
            self.cleared_content_epochs.append(content_media_epoch)
        elif source_kind is ContentSourceKind.FRAMES:
            self.offscreen_frame_epochs.append(content_media_epoch)
        elif source_kind is ContentSourceKind.NATIVE_MEDIA:
            self.offscreen_video_epochs.append(content_media_epoch)
        return _completed(self._ack(request_id, sequence, document_revision))

    def set_thumbnail_egress(self, *_args, request_id, sequence, **_kwargs):
        return _completed(self._ack(request_id, sequence, 0))

    def prepare_scene(
        self,
        bus_id: BusId,
        scene_id: str,
        *,
        transition: TransitionSpec,
        document_revision: int,
        request_id: str,
        sequence: int,
        deadline_ms: int,
        content_media_epoch: int | None = None,
        content_source_kind: ContentSourceKind = ContentSourceKind.FRAMES,
    ) -> Future[ScenePreparation]:
        assert deadline_ms > 0
        self.preparations.append((request_id, bus_id, scene_id, sequence, transition))
        self.preparation_content_media_epochs.append(content_media_epoch)
        self.preparation_content_source_kinds.append(content_source_kind)
        if (
            self.video_ready and content_media_epoch is not None
            and content_source_kind is ContentSourceKind.NATIVE_MEDIA
        ):
            assert self.listener is not None
            self.listener(MediaPresentationReadyEvent(
                self.session_id, self.generation, content_media_epoch, has_video=True,
            ))
        return _completed(
            ScenePreparation(
                request_id=request_id,
                session_id=self.session_id,
                process_generation=self.generation,
                sequence=sequence,
                document_revision=document_revision,
                bus_id=bus_id,
                scene_id=scene_id,
                preparation_token=f"prepared-{sequence}",
                transition=transition,
            )
        )

    def take_prepared(
        self,
        preparation: ScenePreparation,
        *,
        request_id: str,
        sequence: int,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]:
        assert deadline_ms > 0
        self.takes.append((request_id, preparation))
        return _completed(self._ack(request_id, sequence, preparation.document_revision))

    def cancel_preparation(self, request_id: str) -> None:
        self.cancelled.append(request_id)

    def set_idle_screen(self, state, *, request_id, sequence, deadline_ms):
        self.idle_updates = [*getattr(self, "idle_updates", []), state]
        revision = self.snapshots[-1][1].document.revision
        return _completed(self._ack(request_id, sequence, revision))

    def preview_layer_geometry(
        self,
        bus_id,
        scene_id,
        layer,
        *,
        document_revision,
        request_id,
        sequence,
        deadline_ms,
    ):
        assert deadline_ms > 0
        self.preview_geometries.append(
            (request_id, bus_id, scene_id, layer, document_revision, sequence)
        )
        return _completed(self._ack(request_id, sequence, document_revision))

    def set_editor_source_preview(
        self, scene_id, layer_id, *, document_revision, request_id, sequence, deadline_ms,
    ):
        assert deadline_ms > 0
        self.editor_source_previews.append((scene_id, layer_id, document_revision, sequence))
        return _completed(SceneSourcePreview(1920, 1080) if layer_id is not None else SceneSourcePreview())

    def set_output_enabled(
        self,
        bus_id: BusId,
        enabled: bool,
        *,
        request_id: str,
        sequence: int,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]:
        assert deadline_ms > 0
        self.outputs.append((request_id, bus_id, enabled))
        revision = self.snapshots[-1][1].document.revision
        return _completed(self._ack(request_id, sequence, revision))

    def set_render_enabled(
        self,
        bus_id: BusId,
        enabled: bool,
        *,
        request_id: str,
        sequence: int,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]:
        assert deadline_ms > 0
        self.renders.append((request_id, bus_id, enabled))
        revision = self.snapshots[-1][1].document.revision
        return _completed(self._ack(request_id, sequence, revision))

    def set_window_targets(
        self,
        targets: tuple[OutputWindowTarget, ...],
        *,
        request_id: str,
        sequence: int,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]:
        assert deadline_ms > 0
        self.window_target_updates.append((request_id, targets))
        revision = self.snapshots[-1][1].document.revision
        return _completed(self._ack(request_id, sequence, revision))

    def stop(self) -> None:
        self.stopped = True

    def _ack(self, request_id: str, sequence: int, revision: int) -> SceneEngineAck:
        return SceneEngineAck(
            request_id=request_id,
            session_id=self.session_id,
            process_generation=self.generation,
            sequence=sequence,
            document_revision=revision,
            applied=True,
        )


def _completed(value):
    future = Future()
    future.set_result(value)
    return future


def _failed(error: BaseException):
    future = Future()
    future.set_exception(error)
    return future


def test_editor_full_source_preview_is_independent_from_authored_geometry(request) -> None:
    engine = _Engine()
    documents, _, controller = _runtime_controller(request, engine, _Projection(), request_ids=())
    controller.start_engine()
    scene = documents.document.scene(CONTENT_CAMERA_PIP_SCENE_ID)
    layer = scene.layers[0]
    revision = documents.document.revision
    snapshots = len(engine.snapshots)
    assert controller.set_editor_source_preview(scene.id, layer.id).result() == SceneSourcePreview(1920, 1080)
    assert controller.set_editor_source_preview(scene.id, None).result() == SceneSourcePreview()
    assert [call[:2] for call in engine.editor_source_previews] == [(scene.id, layer.id), (scene.id, None)]
    assert documents.document.revision == revision
    assert documents.document.scene(scene.id).layers[0] == layer
    assert len(engine.snapshots) == snapshots
    assert engine.preview_geometries == []


def test_editor_source_preview_returns_unavailable_until_engine_is_ready(request) -> None:
    engine = _Engine()
    documents, _, controller = _runtime_controller(request, engine, _Projection(), request_ids=())
    scene = documents.document.scene(CONTENT_CAMERA_PIP_SCENE_ID)
    assert controller.set_editor_source_preview(scene.id, scene.layers[0].id).result().error_code == "runtime_unavailable"
    assert controller.set_editor_source_preview(scene.id, None).result() == SceneSourcePreview()
    assert engine.editor_source_previews == []


def test_editor_source_preview_invalidates_when_content_or_engine_changes(request) -> None:
    engine = _Engine()
    projection = _Projection()
    _, _, controller = _runtime_controller(request, engine, projection, request_ids=())
    controller.start_engine()
    invalidations = []
    controller.editor_source_preview_invalidated.connect(lambda: invalidations.append(True))
    projection.set_state({"type": "image"})
    assert invalidations
    invalidations.clear()
    controller._set_engine_ready(False)
    assert invalidations == [True]


class _PendingGeometryEngine(_Engine):
    def __init__(self, *, defer_hydration: bool = False) -> None:
        super().__init__()
        self.defer_hydration = defer_hydration
        self.hydration_futures: list[Future[SceneEngineAck]] = []
        self.geometry_futures: list[Future[SceneEngineAck]] = []

    def hydrate(self, snapshot, *, request_id, deadline_ms):
        completed = super().hydrate(snapshot, request_id=request_id, deadline_ms=deadline_ms)
        if not self.defer_hydration:
            return completed
        future: Future[SceneEngineAck] = Future()
        self.hydration_futures.append(future)
        return future

    def finish_hydration(self, index: int) -> None:
        request_id, snapshot = self.snapshots[index]
        self.hydration_futures[index].set_result(
            self._ack(request_id, snapshot.sequence, snapshot.document.revision)
        )

    def preview_layer_geometry(self, *args, **kwargs):
        super().preview_layer_geometry(*args, **kwargs)
        future: Future[SceneEngineAck] = Future()
        self.geometry_futures.append(future)
        return future

    def finish_geometry(self, index: int) -> None:
        request_id, _bus, _scene, _layer, revision, sequence = self.preview_geometries[index]
        self.geometry_futures[index].set_result(self._ack(request_id, sequence, revision))


@pytest.mark.parametrize("geometry", ["rect", "crop"])
@pytest.mark.parametrize(
    ("scene_id", "layer_id"),
    [(scene.id, layer.id) for scene in _document().scenes for layer in scene.layers],
)
def test_committed_geometry_reaches_every_layer_without_preview_or_rehydrate(
    request,
    scene_id: str, layer_id: str, geometry: str,
) -> None:
    engine = _Engine()
    documents, _runtime, controller = _runtime_controller(
        request,
        engine, _Projection(), request_ids=("hydrate", "committed-geometry"),
    )
    controller.start_engine()
    layer = next(layer for layer in documents.document.scene(scene_id).layers if layer.id == layer_id)
    updated = replace(layer, **{
        geometry: NormalizedRect(x=0.2, y=0.1, width=0.5, height=0.6)
        if geometry == "rect" else Crop(left=0.1, bottom=0.2),
    })

    documents.update_layer(scene_id, layer_id, updated)
    documents.undo()
    documents.redo()

    assert [item[3] for item in engine.preview_geometries] == [updated, layer, updated]
    assert all(item[2] == scene_id for item in engine.preview_geometries)
    assert all(item[4] == engine.snapshots[0][1].document.revision for item in engine.preview_geometries)
    assert len(engine.snapshots) == 1


def test_batch_geometry_commit_undo_redo_sends_all_layers(request) -> None:
    engine = _Engine()
    documents, _runtime, controller = _runtime_controller(
        request,
        engine, _Projection(), request_ids=("hydrate",),
    )
    controller.start_engine()
    scene = documents.document.scene(CONTENT_CAMERA_PIP_SCENE_ID)
    updated_layers = tuple(
        replace(layer, crop=Crop(left=0.1), rect=NormalizedRect(width=0.7, height=0.8))
        for layer in scene.layers
    )

    documents.update_scene(scene.id, replace(scene, layers=updated_layers))
    documents.undo()
    documents.redo()

    assert [item[3] for item in engine.preview_geometries] == list(
        updated_layers + scene.layers + updated_layers
    )
    assert len(engine.snapshots) == 1


@pytest.mark.parametrize("geometry", ["rect", "crop"])
def test_hidden_geometry_waits_until_visibility_hydrates_the_authored_layout(request, geometry: str) -> None:
    engine = _Engine()
    documents, _runtime, controller = _runtime_controller(
        request,
        engine, _Projection(), request_ids=("hydrate",),
    )
    errors: list[str] = []
    controller.engine_error.connect(errors.append)
    controller.start_engine()
    scene = documents.document.scene(CONTENT_CAMERA_PIP_SCENE_ID)
    hidden = replace(scene.layers[0], visible=False)
    documents.update_layer(scene.id, hidden.id, hidden)
    baseline = len(engine.snapshots)
    updated = replace(hidden, **{
        geometry: NormalizedRect(width=0.7, height=0.8)
        if geometry == "rect" else Crop(left=0.1),
    })

    documents.update_layer(scene.id, hidden.id, updated)
    documents.undo()
    documents.redo()
    controller.preview_layer_geometry(scene.id, updated)

    assert engine.preview_geometries == []
    assert len(engine.snapshots) == baseline
    assert errors == []
    revealed = replace(updated, visible=True)
    documents.update_layer(scene.id, hidden.id, revealed)
    assert len(engine.snapshots) == baseline + 1
    assert engine.snapshots[-1][1].document.scene(scene.id).layers[0] == revealed


def test_batch_geometry_history_sends_only_visible_layers(request) -> None:
    engine = _Engine()
    documents, _runtime, controller = _runtime_controller(
        request,
        engine, _Projection(), request_ids=("hydrate",),
    )
    controller.start_engine()
    scene = documents.document.scene(CONTENT_CAMERA_PIP_SCENE_ID)
    documents.update_layer(scene.id, scene.layers[0].id, replace(scene.layers[0], visible=False))
    scene = documents.document.scene(scene.id)
    baseline = len(engine.snapshots)
    updated = tuple(replace(layer, crop=Crop(left=0.2)) for layer in scene.layers)

    documents.update_scene(scene.id, replace(scene, layers=updated))
    documents.undo()
    documents.redo()

    assert [item[3] for item in engine.preview_geometries] == [
        updated[1], scene.layers[1], updated[1],
    ]
    assert len(engine.snapshots) == baseline


def test_geometry_queue_preserves_other_layer_commits_and_latest_mouse_move(request) -> None:
    engine = _PendingGeometryEngine()
    documents, _runtime, controller = _runtime_controller(
        request,
        engine, _Projection(), request_ids=("hydrate",),
    )
    controller.start_engine()
    scene = documents.document.scene(CONTENT_CAMERA_PIP_SCENE_ID)
    first, second = scene.layers[:2]
    controller.preview_layer_geometry(scene.id, replace(first, rect=replace(first.rect, x=0.1)))
    committed = replace(second, crop=Crop(left=0.2))
    documents.update_layer(scene.id, second.id, committed)
    controller.preview_layer_geometry(scene.id, replace(first, rect=replace(first.rect, x=0.2)))
    latest = replace(first, rect=replace(first.rect, x=0.3))
    controller.preview_layer_geometry(scene.id, latest)
    documents.update_layer(scene.id, first.id, latest)

    engine.finish_geometry(0)
    assert engine.preview_geometries[1][3] == committed
    engine.finish_geometry(1)
    assert engine.preview_geometries[2][3] == latest
    engine.finish_geometry(2)
    assert len(engine.preview_geometries) == 3
    assert len(engine.snapshots) == 1


def test_batch_undo_during_pending_geometry_keeps_all_layer_restorations(request) -> None:
    engine = _PendingGeometryEngine()
    documents, _runtime, controller = _runtime_controller(
        request,
        engine, _Projection(), request_ids=("hydrate",),
    )
    controller.start_engine()
    scene = documents.document.scene(CONTENT_CAMERA_PIP_SCENE_ID)
    documents.update_scene(
        scene.id,
        replace(scene, layers=tuple(replace(layer, crop=Crop(left=0.2)) for layer in scene.layers)),
    )

    documents.undo()
    engine.finish_geometry(0)
    engine.finish_geometry(1)
    engine.finish_geometry(2)

    restored = {item[3].id: item[3] for item in engine.preview_geometries}
    assert restored == {layer.id: layer for layer in scene.layers}
    assert len(engine.preview_geometries) == 3
    assert len(engine.snapshots) == 1


@pytest.mark.parametrize("graph_changes", [False, True])
def test_geometry_waits_for_hydration_and_uses_the_applied_revision(request, graph_changes: bool) -> None:
    engine = _PendingGeometryEngine(defer_hydration=True)
    documents, _runtime, controller = _runtime_controller(
        request,
        engine, _Projection(), request_ids=("hydrate",),
    )
    controller.start_engine()
    scene = documents.document.scene(CONTENT_CAMERA_PIP_SCENE_ID)
    first, second = scene.layers[:2]
    if graph_changes:
        documents.rename_scene(scene.id, "Renamed scene")
    committed = replace(first, crop=Crop(left=0.2))
    documents.update_layer(scene.id, first.id, committed)
    preview = replace(second, rect=replace(second.rect, x=0.3))
    controller.preview_layer_geometry(scene.id, preview)

    assert engine.preview_geometries == []
    engine.finish_hydration(0)
    if graph_changes:
        assert engine.preview_geometries == []
        assert len(engine.snapshots) == 2
        engine.finish_hydration(1)
    revision = engine.snapshots[-1][1].document.revision
    assert engine.preview_geometries[0][3:5] == (committed, revision)
    engine.finish_geometry(0)
    assert engine.preview_geometries[1][3:5] == (preview, revision)
    engine.finish_geometry(1)
    assert len(engine.snapshots) == (2 if graph_changes else 1)


def test_graph_hydration_supersedes_queued_geometry_for_deleted_layers(request) -> None:
    engine = _PendingGeometryEngine()
    documents, _runtime, controller = _runtime_controller(
        request,
        engine, _Projection(), request_ids=("hydrate",),
    )
    controller.start_engine()
    scene = documents.document.scene(CONTENT_CAMERA_PIP_SCENE_ID)
    first, second = scene.layers[:2]
    controller.preview_layer_geometry(scene.id, replace(first, crop=Crop(left=0.1)))
    controller.preview_layer_geometry(scene.id, replace(first, crop=Crop(left=0.2)))
    committed = replace(second, crop=Crop(left=0.3))
    documents.update_layer(scene.id, second.id, committed)
    documents.delete_layer(scene.id, first.id)
    latest = replace(committed, crop=Crop(left=0.4))
    documents.update_layer(scene.id, second.id, latest)

    assert len(engine.snapshots) == 1
    engine.finish_geometry(0)

    assert len(engine.snapshots) == 2
    assert engine.snapshots[-1][1].document.scene(scene.id).layers == (latest,)
    assert engine.preview_geometries[1][3] == latest
    assert engine.preview_geometries[1][4] == engine.snapshots[-1][1].document.revision
    engine.finish_geometry(1)
    assert len(engine.preview_geometries) == 2


@pytest.mark.parametrize("emit_failure", [False, True])
def test_restart_hydrates_commits_and_ignores_old_geometry_completion(request, emit_failure: bool) -> None:
    engine = _PendingGeometryEngine()
    documents, _runtime, controller = _runtime_controller(
        request,
        engine, _Projection(), request_ids=("hydrate",),
    )
    errors: list[str] = []
    controller.engine_error.connect(errors.append)
    controller.start_engine()
    scene = documents.document.scene(CONTENT_CAMERA_PIP_SCENE_ID)
    first, second = scene.layers[:2]
    committed = replace(first, crop=Crop(left=0.1))
    documents.update_layer(scene.id, first.id, committed)
    other_commit = replace(second, crop=Crop(left=0.2))
    documents.update_layer(scene.id, second.id, other_commit)
    if emit_failure:
        engine.emit_health(SceneEngineStatus.FAILED)
    engine.generation = "engine-generation-2"
    engine.emit_health(SceneEngineStatus.READY)

    assert len(engine.snapshots) == 2
    assert engine.snapshots[-1][1].document.scene(scene.id).layers == (committed, other_commit)
    assert len(engine.preview_geometries) == 1
    latest = replace(other_commit, crop=Crop(left=0.3))
    documents.update_layer(scene.id, second.id, latest)
    engine.geometry_futures[0].set_exception(RuntimeError("stale sensitive error"))
    assert errors == []
    engine.finish_geometry(1)
    assert len(engine.preview_geometries) == 2
    assert engine.preview_geometries[1][3] == latest


@pytest.mark.parametrize("failure", ["rejected", "exception", "invalid", "cancelled", "timeout"])
@pytest.mark.parametrize("committed", [False, True])
def test_geometry_failure_reports_commits_and_continues_other_layers(
    request,
    failure: str, committed: bool,
) -> None:
    engine = _PendingGeometryEngine()
    documents, _runtime, controller = _runtime_controller(
        request,
        engine, _Projection(), request_ids=("hydrate",),
    )
    errors: list[str] = []
    controller.engine_error.connect(errors.append)
    controller.start_engine()
    scene = documents.document.scene(CONTENT_CAMERA_PIP_SCENE_ID)
    first, second = scene.layers[:2]
    updated = replace(first, crop=Crop(left=0.1))
    if committed:
        documents.update_layer(scene.id, first.id, updated)
    else:
        controller.preview_layer_geometry(scene.id, updated)
    other_commit = replace(second, crop=Crop(left=0.2))
    documents.update_layer(scene.id, second.id, other_commit)
    def fail_geometry(index: int) -> None:
        request_id, _bus, _scene, _layer, revision, sequence = engine.preview_geometries[index]
        ack = engine._ack(request_id, sequence, revision)
        future = engine.geometry_futures[index]
        if failure == "rejected":
            future.set_result(
                replace(ack, applied=False, error_code="unknown_layer", error_message="sensitive detail")
            )
        elif failure == "invalid":
            future.set_result(replace(ack, document_revision=revision + 1))
        elif failure == "cancelled":
            future.cancel()
        elif failure == "timeout":
            future.set_exception(SceneEngineRequestTimeoutError("sensitive detail"))
        else:
            future.set_exception(RuntimeError("sensitive detail"))

    fail_geometry(0)
    assert errors == []
    assert engine.preview_geometries[1][3] == other_commit
    engine.finish_geometry(1)
    if committed:
        assert engine.preview_geometries[2][3] == updated
        fail_geometry(2)
    assert len(errors) == (1 if committed else 0)
    assert all("sensitive" not in error for error in errors)
    if errors:
        assert controller.last_engine_error_code == (
            "unknown_layer" if failure == "rejected" else
            "engine_request_timed_out" if failure == "timeout" else
            "unexpected_engine_response"
        )
    assert len(engine.preview_geometries) == (3 if committed else 2)
    assert len(engine.snapshots) == 1


def test_synchronous_geometry_dispatch_failure_does_not_wedge_the_queue(request) -> None:
    class _RaisingGeometryEngine(_Engine):
        def preview_layer_geometry(self, *args, **kwargs):
            if not self.preview_geometries:
                super().preview_layer_geometry(*args, **kwargs)
                raise SceneEngineCommandRejectedError("unknown_layer")
            return super().preview_layer_geometry(*args, **kwargs)

    engine = _RaisingGeometryEngine()
    documents, _runtime, controller = _runtime_controller(
        request,
        engine, _Projection(), request_ids=("hydrate",),
    )
    errors: list[str] = []
    controller.engine_error.connect(errors.append)
    controller.start_engine()
    scene = documents.document.scene(CONTENT_CAMERA_PIP_SCENE_ID)
    updated = replace(scene, layers=tuple(replace(layer, crop=Crop(left=0.1)) for layer in scene.layers))

    documents.update_scene(scene.id, updated)

    assert [item[3] for item in engine.preview_geometries] == [*updated.layers, updated.layers[0]]
    assert errors == []
    assert len(engine.snapshots) == 1


@pytest.mark.parametrize("recovers", [False, True])
def test_committed_geometry_failure_retries_once_without_starving_other_layers(request, recovers: bool) -> None:
    engine = _PendingGeometryEngine()
    documents, _runtime, controller = _runtime_controller(
        request,
        engine, _Projection(), request_ids=("hydrate",),
    )
    errors: list[str] = []
    controller.engine_error.connect(errors.append)
    controller.start_engine()
    scene = documents.document.scene(CONTENT_CAMERA_PIP_SCENE_ID)
    first, second = scene.layers[:2]
    committed = replace(first, crop=Crop(left=0.1))
    other = replace(second, crop=Crop(left=0.2))
    documents.update_layer(scene.id, first.id, committed)
    documents.update_layer(scene.id, second.id, other)

    engine.geometry_futures[0].set_exception(SceneEngineRequestTimeoutError("sensitive detail"))
    assert engine.preview_geometries[1][3] == other
    engine.finish_geometry(1)
    assert [item[3] for item in engine.preview_geometries] == [committed, other, committed]
    assert errors == []
    if recovers:
        engine.finish_geometry(2)
        assert controller.last_engine_error_code == ""
    else:
        engine.geometry_futures[2].set_exception(SceneEngineRequestTimeoutError("sensitive detail"))
        assert errors == ["Scene engine layer_geometry failed (engine_request_timed_out)"]
    assert len(engine.preview_geometries) == 3
    assert len(engine.snapshots) == 1


def test_failed_commit_does_not_replay_geometry_superseded_by_a_newer_commit(request) -> None:
    engine = _PendingGeometryEngine()
    documents, _runtime, controller = _runtime_controller(
        request,
        engine, _Projection(), request_ids=("hydrate",),
    )
    errors: list[str] = []
    controller.engine_error.connect(errors.append)
    controller.start_engine()
    scene = documents.document.scene(CONTENT_SCENE_ID)
    first = replace(scene.layers[0], crop=Crop(left=0.1))
    latest = replace(first, crop=Crop(left=0.2))
    documents.update_layer(scene.id, first.id, first)
    documents.update_layer(scene.id, first.id, latest)

    engine.geometry_futures[0].set_exception(SceneEngineRequestTimeoutError("timeout"))
    engine.finish_geometry(1)

    assert [item[3] for item in engine.preview_geometries] == [first, latest]
    assert errors == []
    assert len(engine.snapshots) == 1


@pytest.mark.parametrize("outcome", ["applied", "rejected", "failed"])
def test_profile_hydration_holds_geometry_until_the_profile_outcome(
    scene_workspace_factory,
    request,
    tmp_path: Path,
    outcome: str,
) -> None:
    workspace, collection = _real_workspace(scene_workspace_factory, tmp_path)
    engine = _PendingGeometryEngine()
    ids = iter((
        "hydrate", "initial-window-replay", "profile", "profile-window-replay",
        "geometry", "new-geometry",
    ))
    controller = SceneRuntimeController(
        workspace, _Projection(), engine=cast(SceneEngine, engine),
        request_id_factory=lambda: next(ids), session_id="test-session",
    )
    request.addfinalizer(controller.close)
    controller.start_engine()
    engine.defer_hydration = True
    controller.activate_scene_profile(collection.id)
    scene = controller.document.scene(CONTENT_SCENE_ID)
    committed = replace(scene.layers[0], crop=Crop(left=0.1))
    controller.documents.update_layer(scene.id, committed.id, committed)
    assert engine.preview_geometries == []
    request_id, snapshot = engine.snapshots[-1]
    ack = engine._ack(request_id, snapshot.sequence, snapshot.document.revision)
    if outcome == "failed":
        engine.hydration_futures[0].set_exception(SceneEngineRequestTimeoutError("timeout"))
    else:
        engine.hydration_futures[0].set_result(
            ack if outcome == "applied" else replace(ack, applied=False, error_code="unknown_layer")
        )

    if outcome == "applied":
        assert engine.preview_geometries == []
        assert workspace.active_collection.id == collection.id
        new_scene = controller.document.scene(CONTENT_SCENE_ID)
        latest = replace(new_scene.layers[0], crop=Crop(left=0.2))
        controller.documents.update_layer(new_scene.id, latest.id, latest)
        assert engine.preview_geometries[0][3] == latest
    else:
        assert engine.preview_geometries[0][3] == committed
        assert engine.preview_geometries[0][4] == engine.snapshots[0][1].document.revision
    engine.finish_geometry(0)
    assert len(engine.snapshots) == 2


def test_preview_geometry_coalesces_mouse_moves_without_hydrating_each_frame(request) -> None:
    class _PendingPreviewEngine(_Engine):
        def __init__(self) -> None:
            super().__init__()
            self.preview_futures: list[Future[SceneEngineAck]] = []

        def preview_layer_geometry(self, *args, **kwargs):
            future: Future[SceneEngineAck] = Future()
            self.preview_futures.append(future)
            super().preview_layer_geometry(*args, **kwargs)
            return future

    engine = _PendingPreviewEngine()
    documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        _Projection(),
        request_ids=("hydrate", "preview-1", "preview-2"),
    )
    controller.start_engine()
    scene = documents.document.scenes[0]
    layer = scene.layers[0]

    controller.preview_layer_geometry(
        scene.id,
        replace(layer, rect=replace(layer.rect, x=0.1)),
    )
    controller.preview_layer_geometry(
        scene.id,
        replace(layer, rect=replace(layer.rect, x=0.2)),
    )
    controller.preview_layer_geometry(
        scene.id,
        replace(layer, rect=replace(layer.rect, x=0.3)),
    )
    documents.update_layer(
        scene.id,
        layer.id,
        replace(layer, rect=replace(layer.rect, x=0.3)),
    )

    assert len(engine.preview_geometries) == 1
    assert len(engine.snapshots) == 1
    first = engine.preview_geometries[0]
    engine.preview_futures[0].set_result(
        engine._ack(first[0], first[5], first[4])
    )

    assert len(engine.preview_geometries) == 2
    assert engine.preview_geometries[-1][3].rect.x == 0.3
    assert len(engine.snapshots) == 1

    second = engine.preview_geometries[-1]
    engine.preview_futures[-1].set_result(
        engine._ack(second[0], second[5], second[4])
    )
    # Committing the geometry must NOT re-hydrate: the final transform was already
    # applied live by the coalesced preview, so the graph is never rebuilt (which
    # would re-open every source, e.g. cameras).
    assert len(engine.snapshots) == 1


class _PtzExecutor:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, int]] = []
        self.futures: list[Future[PtzRecallResult]] = []
        self.cancelled: list[Future[PtzRecallResult]] = []
        self.moves: list[tuple[str, float, float, float]] = []
        self.stops: list[str] = []
        self.stored: list[str] = []
        self.closed = False

    def recall(
        self,
        *,
        camera_source_id,
        binding,
        preset,
        timeout_ms,
    ) -> Future[PtzRecallResult]:
        assert isinstance(binding, OnvifPtzBinding)
        self.calls.append((camera_source_id, preset.id, timeout_ms))
        future: Future[PtzRecallResult] = Future()
        self.futures.append(future)
        return future

    def cancel(self, future: Future[PtzRecallResult]) -> None:
        self.cancelled.append(future)

    def move(
        self,
        *,
        camera_source_id,
        binding,
        pan,
        tilt,
        zoom,
    ):
        del binding
        self.moves.append((camera_source_id, pan, tilt, zoom))
        return _completed(
            PtzControlResult(
                request_id="move",
                camera_source_id=camera_source_id,
                kind=PtzControlKind.MOVE,
                status=PtzRecallStatus.SUCCEEDED,
            )
        )

    def stop(self, *, camera_source_id, binding):
        del binding
        self.stops.append(camera_source_id)
        return _completed(
            PtzControlResult(
                request_id="stop",
                camera_source_id=camera_source_id,
                kind=PtzControlKind.STOP,
                status=PtzRecallStatus.SUCCEEDED,
            )
        )

    def store_preset(self, *, camera_source_id, binding, preset):
        del binding
        self.stored.append(preset.id)
        return _completed(
            PtzControlResult(
                request_id="store",
                camera_source_id=camera_source_id,
                kind=PtzControlKind.STORE_PRESET,
                status=PtzRecallStatus.SUCCEEDED,
            )
        )

    def close(self) -> None:
        self.closed = True


def _document_with_ptz_action(
    policy: PtzTimeoutPolicy,
    *,
    scene_id: str = CONTENT_SCENE_ID,
) -> SceneDocument:
    document = _document()
    source = document.source(DEFAULT_CAMERA_SOURCE_ID)
    assert isinstance(source.configuration, LocalCameraConfig)
    source = replace(
        source,
        configuration=replace(
            source.configuration,
            ptz_binding=OnvifPtzBinding(
                endpoint="https://camera.test/onvif/ptz",
                profile_token="profile-1",
            ),
        ),
    )
    preset = CameraPreset(
        id="preset-wide",
        camera_source_id=source.id,
        name="Wide",
        remote_token="remote-wide",
    )
    scene = document.scene(scene_id)
    scene = replace(
        scene,
        entry_actions=(
            RecallPtzPresetAction(
                preset_id=preset.id,
                timeout_ms=2500,
                on_timeout=policy,
            ),
        ),
    )
    return replace(
        document,
        sources=tuple(source if item.id == source.id else item for item in document.sources),
        scenes=tuple(scene if item.id == scene.id else item for item in document.scenes),
        camera_presets=(preset,),
    )


def _ptz_result(status: PtzRecallStatus, error_code: str = "") -> PtzRecallResult:
    return PtzRecallResult(
        request_id="ptz-request",
        camera_source_id=DEFAULT_CAMERA_SOURCE_ID,
        preset_id="preset-wide",
        status=status,
        error_code=error_code,
    )


def _runtime_controller(
    request,
    engine: _Engine,
    projection: _Projection,
    *,
    request_ids: tuple[str, ...],
    document: SceneDocument | None = None,
    ptz=None,
    cleanup: ExitStack | None = None,
    camera_device_notifications=None,
) -> tuple[SceneDocumentService, SceneRuntimeService, SceneRuntimeController]:
    documents = SceneDocumentService(document or _document())
    runtime = SceneRuntimeService(
        documents,
        create_initial_runtime_state(documents.document),
    )
    runtime.select_base_scenes({bus_id: CAMERA_SCENE_ID for bus_id in DELIVERY_BUSES})
    cleanup = ExitStack() if cleanup is None else cleanup
    request.addfinalizer(cleanup.close)
    cleanup.callback(runtime.close)

    def _ids():
        # Named ids first, then anonymous ones. Three buses means more traffic than
        # a fixture can sensibly enumerate, and running out used to abort dispatch
        # silently (SceneRuntimeService._commit swallows listener exceptions),
        # which quietly changed what a test was exercising.
        yield from request_ids
        counter = 0
        while True:
            counter += 1
            yield f"auto-{counter}"

    ids = _ids()
    controller = SceneRuntimeController(
        _Workspace(documents, runtime),
        projection,
        engine=engine,
        ptz=ptz,
        request_id_factory=lambda: next(ids),
        session_id="test-session",
        camera_device_notifications=camera_device_notifications,
    )
    # Once constructed, the controller owns the runtime through its workspace.
    cleanup.pop_all()
    cleanup.callback(controller.close)
    return documents, runtime, controller


@pytest.mark.parametrize("enabled", [True, False], ids=["enable", "disable"])
@pytest.mark.parametrize("complete", [True, False], ids=["finishes-after-5s", "exceeds-10s"])
def test_output_lifecycle_allows_bounded_broker_shutdown(
    request, monkeypatch, enabled, complete,
):
    engine = _Engine()
    documents, _, controller = _runtime_controller(
        request, engine, _Projection(), request_ids=(),
    )
    controller.start_engine()
    if not enabled:
        controller.set_output_enabled(BusId.VIRTUAL_CAMERA, True)
    _deliver_controller_results(controller)

    # Exercise the real request deadline and ACK machinery without a process.
    now = 100.0
    transport = SubprocessSceneEngine(
        SceneEngineProcessConfig(executable=Path("unused-engine")),
        monotonic=lambda: now,
    )
    transport._started = transport._ready = True
    transport._session_id = engine.session_id
    transport._process_generation = engine.generation
    transport._document_revision = documents.document.revision
    sent: list[SceneIpcEnvelope] = []
    monkeypatch.setattr(transport, "_write", lambda envelope, _process: sent.append(envelope))
    monkeypatch.setattr(engine, "set_output_enabled", transport.set_output_enabled)

    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, enabled)
    command, = sent
    assert command.payload == {"bus_id": BusId.VIRTUAL_CAMERA.value, "enabled": enabled}
    future = transport._pending[command.request_id].future
    now = 105.0
    transport._expire_requests(now)
    _deliver_controller_results(controller)
    assert not future.done()
    assert not controller.last_engine_error_code

    if complete:
        transport._receive(
            replace(command, message_type="ack", payload={
                "applied": True, "error_code": "", "error_message": "",
            }),
            engine.generation,
        )
        _deliver_controller_results(controller)
        assert cast(SceneEngineAck, future.result(timeout=0)).applied
        assert not controller.last_engine_error_code
    else:
        now = 109.99
        transport._expire_requests(now)
        assert not future.done()
        now = 110.01
        transport._expire_requests(now)
        _deliver_controller_results(controller)
        with pytest.raises(SceneEngineRequestTimeoutError):
            future.result(timeout=0)
        assert controller.last_engine_error_code == "engine_request_timed_out"
    assert not transport._pending


class _OutputHealthEngine(_Engine):
    def __init__(self):
        super().__init__()
        self.output_events: list[OutputHealthEvent] = []

    def set_output_enabled(self, bus_id, enabled, *, sequence, **kwargs):
        self.output_events.append(OutputHealthEvent(
            bus_id, OutputHealth(OutputHealthStatus.READY if enabled else OutputHealthStatus.STOPPED, generation=1),
            self.session_id, self.generation, sequence,
        ))
        return super().set_output_enabled(bus_id, enabled, sequence=sequence, **kwargs)


@pytest.mark.parametrize("obsolete", ["session", "process", "request", "future_request"])
def test_output_health_requires_current_process_scope_and_request(request, obsolete):
    engine = _OutputHealthEngine()
    _, _, controller = _runtime_controller(request, engine, _Projection(), request_ids=())
    controller.start_engine()
    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, True)
    ready = engine.output_events[-1]
    current = replace(ready, state=OutputHealth(OutputHealthStatus.RECOVERING, "retry", 2))
    controller._consume_engine_event(current)
    changed = []
    controller.output_health_changed.connect(changed.append)
    stale = replace(ready, **{
        "session": {"session_id": "another-session"},
        "process": {"process_generation": "another-process"},
        "request": {"sequence": ready.sequence - 1},
        "future_request": {"sequence": ready.sequence + 1},
    }[obsolete])

    controller._consume_engine_event(stale)
    assert controller.output_health(BusId.VIRTUAL_CAMERA) == current.state
    assert changed == []
    fresh = replace(ready, state=OutputHealth(OutputHealthStatus.READY, generation=2))
    controller._consume_engine_event(fresh)
    controller._consume_engine_event(fresh)
    assert changed == [BusId.VIRTUAL_CAMERA]
    assert controller.output_health(BusId.VIRTUAL_CAMERA) == fresh.state


def test_current_request_accepts_zero_generation_stop_and_observation_failure(request):
    engine = _OutputHealthEngine()
    _, _, controller = _runtime_controller(request, engine, _Projection(), request_ids=())
    controller.start_engine()
    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, True)
    ready = engine.output_events[-1]
    controller._consume_engine_event(ready)
    failed = replace(ready, state=OutputHealth(OutputHealthStatus.FAILED, "output_observation_failed"))
    controller._consume_engine_event(failed)
    assert controller.output_health(BusId.VIRTUAL_CAMERA) == failed.state
    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, False)
    stopped = replace(engine.output_events[-1], state=OutputHealth())
    controller._consume_engine_event(stopped)
    assert controller.output_health(BusId.VIRTUAL_CAMERA) == OutputHealth()


def test_new_output_dispatch_invalidates_ready_and_rejects_previous_enable(request):
    engine = _OutputHealthEngine()
    _, _, controller = _runtime_controller(request, engine, _Projection(), request_ids=())
    controller.start_engine()
    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, True)
    first = engine.output_events[-1]
    controller._consume_engine_event(first)
    assert controller.output_health(BusId.VIRTUAL_CAMERA).status is OutputHealthStatus.READY

    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, False)
    controller._consume_engine_event(first)
    assert controller.output_health(BusId.VIRTUAL_CAMERA).status is OutputHealthStatus.STOPPED
    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, True)
    controller._consume_engine_event(first)
    assert controller.output_health(BusId.VIRTUAL_CAMERA).status is OutputHealthStatus.STARTING
    controller._consume_engine_event(engine.output_events[-1])
    assert controller.output_health(BusId.VIRTUAL_CAMERA).status is OutputHealthStatus.READY


def test_output_dispatch_registers_correlation_before_synchronous_health_event(request):
    class ImmediateHealthEngine(_OutputHealthEngine):
        def set_output_enabled(self, *args, **kwargs):
            result = super().set_output_enabled(*args, **kwargs)
            self.listener(self.output_events[-1])
            return result

    engine = ImmediateHealthEngine()
    _, _, controller = _runtime_controller(request, engine, _Projection(), request_ids=())
    controller.start_engine()
    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, True)
    assert controller.output_health(BusId.VIRTUAL_CAMERA).status is OutputHealthStatus.READY


@pytest.mark.parametrize("status", [OutputHealthStatus.RECOVERING, OutputHealthStatus.FAILED])
def test_output_failure_during_hydration_preserves_applied_scene_graph(request, status):
    class HydrateHealthEngine(_Engine):
        def hydrate(self, snapshot, **kwargs):
            self.listener(OutputHealthEvent(
                BusId.VIRTUAL_CAMERA, OutputHealth(status, "virtual_camera_unavailable", 1),
                self.session_id, self.generation, snapshot.sequence,
            ))
            return super().hydrate(snapshot, **kwargs)

    engine = HydrateHealthEngine()
    _, _, controller = _runtime_controller(request, engine, _Projection(), request_ids=())
    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, True)
    controller.start_engine()
    assert controller.applied_scenes == controller.desired_scenes
    assert controller.native_window_routing_ready
    assert not controller.last_engine_error_code
    assert controller.runtime.state.output(BusId.VIRTUAL_CAMERA).enabled
    assert controller.output_health(BusId.VIRTUAL_CAMERA).status is status


def test_output_change_while_hydration_waits_retires_old_ready_until_new_snapshot(request):
    engine = _PendingGeometryEngine(defer_hydration=True)
    _, _, controller = _runtime_controller(request, engine, _Projection(), request_ids=())
    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, True)
    controller.start_engine()
    original = OutputHealthEvent(
        BusId.VIRTUAL_CAMERA, OutputHealth(OutputHealthStatus.READY, generation=1),
        engine.session_id, engine.generation, engine.snapshots[0][1].sequence,
    )
    controller._consume_engine_event(original)
    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, False)
    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, True)
    controller._consume_engine_event(original)
    assert controller.output_health(BusId.VIRTUAL_CAMERA).status is OutputHealthStatus.STARTING

    engine.finish_hydration(0)
    assert len(engine.snapshots) == 2
    controller._consume_engine_event(original)
    assert controller.output_health(BusId.VIRTUAL_CAMERA).status is OutputHealthStatus.STARTING
    latest = replace(original, sequence=engine.snapshots[1][1].sequence)
    controller._consume_engine_event(latest)
    assert controller.output_health(BusId.VIRTUAL_CAMERA) == latest.state


@pytest.mark.parametrize("reset", ["stop", "generation", *[
    status.value for status in SceneEngineStatus if status is not SceneEngineStatus.READY
]])
def test_output_health_is_invalidated_when_engine_becomes_unavailable_or_restarts(request, reset):
    engine = _OutputHealthEngine()
    _, _, controller = _runtime_controller(request, engine, _Projection(), request_ids=())
    controller.start_engine()
    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, True)
    old = engine.output_events[-1]
    controller._consume_engine_event(old)
    if reset == "stop":
        controller.stop_engine()
    elif reset == "generation":
        engine.generation = "engine-generation-2"
        engine.emit_health(SceneEngineStatus.READY)
    else:
        engine.emit_health(SceneEngineStatus(reset))
    controller._consume_engine_event(old)
    assert controller.output_health(BusId.VIRTUAL_CAMERA).status is not OutputHealthStatus.READY
    assert controller.runtime.state.output(BusId.VIRTUAL_CAMERA).enabled


def test_profile_hydration_accepts_only_its_own_output_health(pending_profile_health):
    _, collection, controller, engine, _ = pending_profile_health
    original = OutputHealthEvent(
        BusId.VIRTUAL_CAMERA, OutputHealth(OutputHealthStatus.READY, generation=1),
        engine.session_id, engine.generation, engine.snapshots[0][1].sequence,
    )
    controller.activate_scene_profile(collection.id)
    controller._consume_engine_event(original)
    assert controller.output_health(BusId.VIRTUAL_CAMERA).status is not OutputHealthStatus.READY
    fresh = replace(original, sequence=engine.snapshots[1][1].sequence)
    controller._consume_engine_event(fresh)
    engine.finish_hydration(1)
    assert controller.output_health(BusId.VIRTUAL_CAMERA) == fresh.state


@pytest.mark.parametrize("applied", [True, False])
def test_profile_hydration_deferred_by_idle_replaces_output_request_correlation(
    scene_workspace_factory, request, tmp_path, applied,
):
    workspace, collection = _real_workspace(scene_workspace_factory, tmp_path)
    engine = _PendingIdleEngine()
    controller = SceneRuntimeController(
        workspace, _Projection(), engine=engine, session_id="test-session",
    )
    request.addfinalizer(controller.close)
    controller.start_engine()
    original = OutputHealthEvent(
        BusId.VIRTUAL_CAMERA, OutputHealth(OutputHealthStatus.READY, generation=1),
        engine.session_id, engine.generation, engine.snapshots[0][1].sequence,
    )
    controller.request_idle_media("candidate.mp4")
    future = controller.activate_scene_profile(collection.id)
    assert len(engine.snapshots) == 1
    engine.finish_idle(0, applied=applied)
    _deliver_controller_results(controller)
    assert future.result().applied
    assert len(engine.snapshots) == 2

    controller._consume_engine_event(original)
    assert controller.output_health(BusId.VIRTUAL_CAMERA).status is OutputHealthStatus.STOPPED
    stopped = replace(original, state=OutputHealth(), sequence=engine.snapshots[1][1].sequence)
    controller._consume_engine_event(stopped)
    assert controller.output_health(BusId.VIRTUAL_CAMERA) == stopped.state


def _deliver_controller_results(controller: SceneRuntimeController) -> None:
    """Deliver this controller's queued callbacks until transactions stop advancing."""
    for _ in range(100):
        previous = dict(controller._pending)
        QCoreApplication.sendPostedEvents(controller, QEvent.Type.MetaCall)
        if controller._pending == previous:
            return
    pytest.fail("Scene controller did not settle after delivering queued results")


def test_runtime_controller_cleanup_releases_subscriptions_after_an_assertion() -> None:
    engine = _Engine()
    projection = _Projection()
    with pytest.raises(AssertionError, match="simulated runtime assertion failure"):
        with ExitStack() as finalizers:
            request = SimpleNamespace(addfinalizer=finalizers.callback)
            _documents, _runtime, controller = _runtime_controller(
                request,
                engine,
                projection,
                request_ids=("hydrate",),
            )
            controller.start_engine()
            assert engine.listener is not None
            assert projection._listeners
            raise AssertionError("simulated runtime assertion failure")

    assert engine.stopped
    assert engine.listener is None
    assert not projection._listeners


def _preview_egress_descriptor() -> FrameChannelDescriptor:
    return FrameChannelDescriptor(
        channel_id="scene-preview",
        generation=1,
        producer_kind=FrameProducerKind.NATIVE_COMPOSITOR,
        transport=FrameChannelTransport.SHARED_MEMORY_BGRA,
        handle_token="scene-preview-mapping",
        width=1920,
        height=1080,
        pixel_format=VideoPixelFormat.BGRA,
        color_space=VideoColorSpace.SRGB,
        color_range=VideoColorRange.FULL,
    )


def _content_ingress_descriptor(
    *,
    generation: int,
) -> FrameChannelDescriptor:
    return FrameChannelDescriptor(
        channel_id="content-ingress",
        generation=generation,
        producer_kind=FrameProducerKind.SOLIN_OFFSCREEN,
        transport=FrameChannelTransport.SHARED_MEMORY_BGRA,
        handle_token=f"content-ingress-{generation}",
        width=1920,
        height=1080,
        pixel_format=VideoPixelFormat.BGRA,
        color_space=VideoColorSpace.SRGB,
        color_range=VideoColorRange.FULL,
    )


def test_content_ingress_generation_hydration_preserves_live_program_before_animated_take(request) -> None:
    class _PendingPrepareEngine(_Engine):
        def __init__(self) -> None:
            super().__init__()
            self.prepare_futures: list[Future[ScenePreparation]] = []

        def prepare_scene(self, *args, **kwargs):
            super().prepare_scene(*args, **kwargs)
            future: Future[ScenePreparation] = Future()
            self.prepare_futures.append(future)
            return future

    projection = _Projection()
    engine = _PendingPrepareEngine()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        projection,
        request_ids=(
            "initial-hydrate", "initial-window-replay",
            "prepare-program",
            "transport-hydrate",
            "transport-window-replay",
            "prepare-program-current-transport",
        ),
    )
    controller.set_content_ingress(
        _content_ingress_descriptor(generation=1)
    )
    controller.start_engine()
    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == CAMERA_SCENE_ID

    projection.set_type("video")
    controller.set_content_ingress(
        _content_ingress_descriptor(generation=2)
    )

    _, handoff = engine.snapshots[-1]
    assert dict(handoff.active_scenes)[BusId.VIRTUAL_CAMERA] == CAMERA_SCENE_ID
    assert engine.cancelled == ["prepare-program"]
    assert engine.preparations[-1][0] == "prepare-program-current-transport"
    assert engine.preparations[-1][1] is BusId.VIRTUAL_CAMERA
    assert engine.preparations[-1][-1].kind is not TransitionKind.CUT


def test_content_ingress_generation_retirement_waits_for_the_animated_program_exit(request) -> None:
    class _SwitchablePrepareEngine(_Engine):
        def __init__(self) -> None:
            super().__init__()
            self.defer_preparation = False
            self.prepare_futures: list[Future[ScenePreparation]] = []

        def prepare_scene(self, *args, **kwargs):
            completed = super().prepare_scene(*args, **kwargs)
            if not self.defer_preparation:
                return completed
            future: Future[ScenePreparation] = Future()
            self.prepare_futures.append(future)
            return future

    projection = _Projection()
    engine = _SwitchablePrepareEngine()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        projection,
        request_ids=(
            "initial-hydrate", "initial-window-replay",
            "prepare-program-exit",
            "take-program-exit",
            "transport-hydrate",
            "prepare-media-exit",
            "take-media-exit",
        ),
    )
    projection.set_type("video")
    controller.set_content_ingress(
        _content_ingress_descriptor(generation=1)
    )
    controller.start_engine()
    _deliver_controller_results(controller)
    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == CONTENT_SCENE_ID
    engine.defer_preparation = True

    projection.set_type("idle")
    controller.set_content_ingress(
        _content_ingress_descriptor(generation=2)
    )

    assert len(engine.snapshots) == 1
    assert engine.cancelled == []
    request_id, bus_id, scene_id, sequence, transition = engine.preparations[-1]
    engine.prepare_futures[-1].set_result(
        ScenePreparation(
            request_id=request_id,
            session_id=engine.session_id,
            process_generation=engine.generation,
            sequence=sequence,
            document_revision=controller.document.revision,
            bus_id=bus_id,
            scene_id=scene_id,
            preparation_token="prepared-program-exit",
            transition=transition,
        )
    )

    assert engine.takes[0][0] == "take-program-exit"
    assert len(engine.snapshots) == 2
    assert dict(engine.snapshots[-1][1].active_scenes)[BusId.VIRTUAL_CAMERA] == (
        CAMERA_SCENE_ID
    )


def test_projection_categories_are_explicit_and_unknown_types_fail_safe() -> None:
    assert content_category_for_projection({"type": "idle"}) is ContentCategory.IDLE
    assert content_category_for_projection(
        {"type": "video", "is_audio": True}
    ) is ContentCategory.IDLE
    assert content_category_for_projection(
        {"type": "video", "is_audio": False}
    ) is ContentCategory.VIDEO
    assert content_category_for_projection({"type": "removed_projection_type"}) is (
        ContentCategory.EXTERNAL_STREAM
    )


@pytest.mark.parametrize("state", list(MediaPlaybackState))
@pytest.mark.parametrize("slot", [0, 1])
def test_playback_events_are_forwarded_without_changing_engine_health(request, state, slot) -> None:
    engine = _Engine()
    cleanup = ExitStack()
    _documents, runtime, controller = _runtime_controller(
        request,
        engine, _Projection(), request_ids=(), cleanup=cleanup,
    )
    try:
        controller.start_engine()
        assert engine.listener is not None
        source_health = SourceHealthEvent(
            source_id=DEFAULT_CAMERA_SOURCE_ID,
            status=SourceHealthStatus.FAILED,
            error_code="local_camera_stream_failed",
        )
        engine.listener(source_health)
        events: list[SceneEngineEvent] = []
        readiness: list[bool] = []
        controller.engine_event.connect(events.append)
        controller.engine_ready_changed.connect(readiness.append)
        snapshot_count = len(engine.snapshots)
        event = MediaPlaybackEvent(MediaPlaybackNativeState(
            state=state, position_ms=1200, duration_ms=5000,
            error_code="media_open_failed" if state is MediaPlaybackState.ERROR else "",
            slot=slot,
        ))

        engine.listener(event)

        assert controller.last_engine_error_code == ""
        assert events == [event]
        assert controller.engine_ready
        assert readiness == []
        assert len(engine.snapshots) == snapshot_count
        assert controller.source_health(DEFAULT_CAMERA_SOURCE_ID) == source_health
    finally:
        cleanup.close()


def test_meeting_audio_levels_are_forwarded_without_an_engine_error(request) -> None:
    from solin.core.scenes.engine import MeetingAudioLevelsEvent

    engine = _Engine()
    cleanup = ExitStack()
    _documents, _runtime, controller = _runtime_controller(
        request, engine, _Projection(), request_ids=(), cleanup=cleanup,
    )
    try:
        controller.start_engine()
        assert engine.listener is not None
        events: list[SceneEngineEvent] = []
        controller.engine_event.connect(events.append)
        event = MeetingAudioLevelsEvent(hall_db=-24.0, program_db=-18.0, gain_db=6.0)

        engine.listener(event)

        assert events == [event]
        assert controller.last_engine_error_code == ""
    finally:
        cleanup.close()


def test_source_health_is_retained_until_ready_or_stopped(request) -> None:
    engine = _Engine()
    _documents, runtime, controller = _runtime_controller(
        request,
        engine,
        _Projection(),
        request_ids=("hydrate",),
    )
    controller.start_engine()
    assert engine.listener is not None

    failed = SourceHealthEvent(
        source_id=DEFAULT_CAMERA_SOURCE_ID,
        status=SourceHealthStatus.FAILED,
        error_code="local_camera_stream_failed",
    )
    engine.listener(failed)
    assert controller.source_health(DEFAULT_CAMERA_SOURCE_ID) == failed

    ready = SourceHealthEvent(
        source_id=DEFAULT_CAMERA_SOURCE_ID,
        status=SourceHealthStatus.READY,
    )
    engine.listener(ready)
    assert controller.source_health(DEFAULT_CAMERA_SOURCE_ID) == ready

    engine.listener(
        SourceHealthEvent(
            source_id=DEFAULT_CAMERA_SOURCE_ID,
            status=SourceHealthStatus.STOPPED,
        )
    )
    assert controller.source_health(DEFAULT_CAMERA_SOURCE_ID) is None
    assert content_category_for_projection({"type": "future_source"}) is (
        ContentCategory.EXTERNAL_STREAM
    )


@pytest.mark.parametrize("stale", ["configuration", "revision"])
def test_camera_health_cannot_replace_current_state_with_an_old_configuration(request, stale):
    from solin.core.scenes.camera_catalog import camera_configuration_id

    engine = _Engine()
    document = _document()
    config = LocalCameraConfig(device_id="camera://one")
    document = replace(document, revision=5, sources=tuple(
        replace(source, configuration=config) if source.id == DEFAULT_CAMERA_SOURCE_ID else source
        for source in document.sources
    ))
    _documents, _runtime, controller = _runtime_controller(
        request, engine, _Projection(), request_ids=(), document=document,
    )
    controller.start_engine()
    ready = SourceHealthEvent(
        source_id=DEFAULT_CAMERA_SOURCE_ID, status=SourceHealthStatus.READY,
        configuration_id=camera_configuration_id(config), document_revision=5,
    )
    engine.listener(ready)
    assert controller.source_health(DEFAULT_CAMERA_SOURCE_ID) == ready
    delayed = replace(
        ready, status=SourceHealthStatus.FAILED, error_code="camera_no_frames",
        configuration_id=camera_configuration_id(replace(config, device_id="camera://old"))
        if stale == "configuration" else ready.configuration_id,
        document_revision=4 if stale == "revision" else 5,
    )
    engine.listener(delayed)
    assert controller.source_health(DEFAULT_CAMERA_SOURCE_ID) == ready
    current = replace(ready, status=SourceHealthStatus.FAILED, error_code="camera_no_frames")
    engine.listener(current)
    assert controller.source_health(DEFAULT_CAMERA_SOURCE_ID) == current


@pytest.mark.parametrize("window_outcome", ["applied", "rejected", "error", "dispatch_error"])
def test_scene_profile_is_published_only_after_native_hydration_ack(
    scene_workspace_factory, request, tmp_path: Path, window_outcome: str
) -> None:
    class _PendingProfileEngine(_Engine):
        def __init__(self) -> None:
            super().__init__()
            self.profile_hydration: Future[SceneEngineAck] = Future()
            self.window_future: Future[SceneEngineAck] = Future()

        def set_window_targets(self, *args, **kwargs):
            completed = super().set_window_targets(*args, **kwargs)
            if len(self.snapshots) == 1:
                return completed
            assert workspace.active_collection.id == collection.id
            self.window_ack = completed.result()
            if window_outcome == "dispatch_error":
                raise SceneEngineProcessError("output dispatch failed")
            return self.window_future

        def hydrate(self, snapshot, *, request_id, deadline_ms):
            if not self.snapshots:
                return super().hydrate(
                    snapshot,
                    request_id=request_id,
                    deadline_ms=deadline_ms,
                )
            self.snapshots.append((request_id, snapshot))
            return self.profile_hydration

    workspace, collection = _real_workspace(scene_workspace_factory, tmp_path)
    previous_id = workspace.active_collection.id
    engine = _PendingProfileEngine()
    request_ids = iter((
        "initial-hydrate", "initial-window-replay", "profile-hydrate", "profile-window-replay",
    ))
    controller = SceneRuntimeController(
        workspace,
        _Projection(),
        engine=engine,
        request_id_factory=lambda: next(request_ids),
        session_id="test-session",
    )
    request.addfinalizer(controller.close)
    controller.set_preview_scene(CONTENT_SCENE_ID)
    published_document_ids: list[str] = []
    controller.scene_profiles_changed.connect(
        lambda _change: published_document_ids.append(controller.document.document_id)
    )
    controller.start_engine()
    errors: list[str] = []
    controller.engine_error.connect(errors.append)

    controller.activate_scene_profile(collection.id)

    assert workspace.active_collection.id == previous_id
    request_id, snapshot = engine.snapshots[-1]
    engine.profile_hydration.set_result(
        SceneEngineAck(
            request_id=request_id,
            session_id=engine.session_id,
            process_generation=engine.generation,
            sequence=snapshot.sequence,
            document_revision=snapshot.document.revision,
            applied=True,
        )
    )

    assert workspace.active_collection.id == collection.id
    assert engine.snapshots[-1][1].document.document_id == "document-b"
    assert dict(engine.snapshots[-1][1].active_scenes)[BusId.EDITOR] == (
        CONTENT_SCENE_ID
    )
    assert controller.preview_scene_id == CONTENT_SCENE_ID
    assert published_document_ids[-1] == "document-b"
    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == CAMERA_SCENE_ID
    assert len(engine.window_target_updates) == 2
    assert engine.window_ack.request_id != request_id
    assert engine.window_ack.sequence > snapshot.sequence
    if window_outcome == "error":
        engine.window_future.set_exception(SceneEngineProcessError("output failed"))
    elif window_outcome != "dispatch_error":
        engine.window_future.set_result(replace(
            engine.window_ack, applied=window_outcome == "applied",
            error_code="window_targets_failed" if window_outcome == "rejected" else "",
        ))
    assert bool(errors) is (window_outcome != "applied")
    expected_error = {
        "applied": "", "rejected": "window_targets_failed",
        "error": "engine_process_failed", "dispatch_error": "engine_process_failed",
    }[window_outcome]
    assert controller.last_engine_error_code == expected_error
    assert workspace.active_collection.id == collection.id
    assert controller.document.document_id == "document-b"
    assert controller.native_window_routing_ready
    assert len(engine.snapshots) == 2


def test_rejected_scene_profile_hydration_preserves_the_previous_profile(
    scene_workspace_factory,
    request,
    tmp_path: Path,
) -> None:
    class _RejectingProfileEngine(_Engine):
        def hydrate(self, snapshot, *, request_id, deadline_ms):
            if not self.snapshots:
                return super().hydrate(
                    snapshot,
                    request_id=request_id,
                    deadline_ms=deadline_ms,
                )
            self.snapshots.append((request_id, snapshot))
            return _completed(
                SceneEngineAck(
                    request_id=request_id,
                    session_id=self.session_id,
                    process_generation=self.generation,
                    sequence=snapshot.sequence,
                    document_revision=snapshot.document.revision,
                    applied=False,
                    error_code="source_unavailable",
                )
            )

    workspace, collection = _real_workspace(scene_workspace_factory, tmp_path)
    previous_id = workspace.active_collection.id
    engine = _RejectingProfileEngine()
    request_ids = iter(("initial-hydrate", "initial-window-replay", "profile-hydrate"))
    controller = SceneRuntimeController(
        workspace,
        _Projection(),
        engine=engine,
        request_id_factory=lambda: next(request_ids),
        session_id="test-session",
    )
    request.addfinalizer(controller.close)
    controller.start_engine()

    controller.activate_scene_profile(collection.id)

    assert workspace.active_collection.id == previous_id
    assert controller.document.document_id == "default-document"
    assert controller.last_engine_error_code == "source_unavailable"
    assert len(engine.window_target_updates) == 1  # Only the initial, applied graph.


def _real_workspace(scene_workspace_factory, tmp_path: Path):
    paths = ProfilePaths.from_roots(
        data_dir=tmp_path / "data",
        cache_dir=tmp_path / "cache",
        profile_id="profile-a",
    )
    paths.ensure_dirs()
    identities = iter(("default-document", "collection-b", "document-b"))
    workspace = scene_workspace_factory(
        paths,
        seed_names=SceneSeedNames(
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
        identity_factory=lambda: next(identities),
    )
    collection = workspace.create_collection("Auditorium")
    return workspace, collection


def test_live_scene_deletion_requires_and_takes_the_chosen_replacement(request) -> None:
    documents, runtime, controller = _runtime_controller(
        request,
        _Engine(),
        _Projection(),
        request_ids=(),
    )
    runtime.set_output_enabled(BusId.VIRTUAL_CAMERA, True)

    assert controller.program_scene_is_live(CAMERA_SCENE_ID)
    with pytest.raises(SceneValidationError, match="live scene requires a replacement"):
        controller.delete_scene(CAMERA_SCENE_ID)

    controller.delete_scene(
        CAMERA_SCENE_ID,
        live_replacement_scene_id=CONTENT_CAMERA_PIP_SCENE_ID,
    )

    assert all(scene.id != CAMERA_SCENE_ID for scene in documents.document.scenes)
    assert all(output.mode.value == "auto" for output in runtime.state.outputs)
    assert {
        output.base_scene_id for output in runtime.state.outputs
    } == {CONTENT_CAMERA_PIP_SCENE_ID}


def test_runtime_refreshes_local_cameras_without_blocking_the_caller(request) -> None:
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        _Projection(),
        request_ids=("hydrate", "list-cameras"),
    )
    controller.start_engine()

    future = controller.refresh_local_cameras()

    assert engine.start_deadline_ms == DEFAULT_ENGINE_STARTUP_DEADLINE_MS
    assert future is not None
    assert controller.local_cameras.supported
    assert controller.local_cameras.devices[0].device_id == "camera://one"


@pytest.mark.parametrize("completion", ["success", "failure", "refresh", "wrong-size"])
def test_runtime_custom_camera_size_query_is_correlated_cached_and_invalidated(request, completion):
    class Engine(_Engine):
        def __init__(self):
            super().__init__()
            self.mode_future = Future()
            self.mode_calls = []

        def query_local_camera_modes(self, device_id, width, height, **kwargs):
            self.mode_calls.append((device_id, width, height))
            return self.mode_future

    engine = Engine()
    _documents, _runtime, controller = _runtime_controller(request, engine, _Projection(), request_ids=())
    controller.start_engine()
    controller.refresh_local_cameras()
    device = controller.local_cameras.devices[0]
    descriptor = LocalVideoResolutionRange(CameraMediaType.RAW, "NV12", 640, 1920, 16, 480, 1080, 8)
    controller._set_local_cameras(replace(controller.local_cameras, devices=(
        replace(device, resolution_ranges=(descriptor,)),
    )))
    first = controller.query_local_camera_modes(device.device_id, 800, 600)
    assert not first.done()
    assert controller.query_local_camera_modes(device.device_id, 800, 600) is first
    assert engine.mode_calls == [(device.device_id, 800, 600)]
    if completion == "refresh":
        controller.refresh_local_cameras()
        assert first.cancelled()
    queried = replace(device, formats=(replace(device.formats[0], width=800, height=600, fps_numerator=15),))
    if completion == "failure":
        engine.mode_future.set_exception(RuntimeError("query failed"))
    else:
        if completion == "wrong-size":
            queried = device
        engine.mode_future.set_result(LocalCameraDiscovery(True, True, 1, (queried,)))
    _deliver_controller_results(controller)
    if completion == "success":
        assert first.result().devices == (queried,)
        assert queried.formats[0] in controller.local_cameras.devices[0].formats
        assert controller.query_local_camera_modes(device.device_id, 800, 600).result() == first.result()
        assert len(engine.mode_calls) == 1
    elif completion == "refresh":
        assert controller.local_cameras.devices == (device,)
    else:
        with pytest.raises((RuntimeError, ValueError)):
            first.result()
        assert controller.local_cameras.devices[0].formats == device.formats
    rejected = controller.query_local_camera_modes(device.device_id, 801, 600)
    with pytest.raises(ValueError, match="outside"):
        rejected.result()
    assert len(engine.mode_calls) == 1


@pytest.mark.parametrize("existing_error", ["", "engine_protocol_error", "source_unavailable"])
@pytest.mark.parametrize("completion,error_code", [
    ("timeout", "discovery_timed_out"),
    ("dispatch-timeout", "discovery_timed_out"),
    ("dispatch-failure", "discovery_request_failed"),
    ("rejected", "camera_enumeration_failed"),
    ("invalid", "discovery_request_failed"),
    ("cancelled", "discovery_cancelled"),
    ("success", ""),
    ("reported-failure", "discovery_request_failed"),
])
def test_runtime_camera_discovery_outcomes_do_not_change_engine_health(
    request, existing_error, completion, error_code,
) -> None:
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request, engine, _Projection(), request_ids=(),
    )
    controller.start_engine()
    original = engine.list_local_cameras
    result = original(request_id="fixture", deadline_ms=1000).result()
    pending = Future()
    dispatch_error = (
        SceneEngineRequestTimeoutError("camera metadata deadline exceeded")
        if completion == "dispatch-timeout" else RuntimeError("camera metadata dispatch failed")
    )

    def discover(**kwargs):
        assert kwargs["deadline_ms"] == CAMERA_DISCOVERY_DEADLINE_MS
        if completion in {"dispatch-timeout", "dispatch-failure"}:
            raise dispatch_error
        return pending

    engine.list_local_cameras = discover
    controller._set_last_engine_error_code(existing_error)
    source_failure = SourceHealthEvent(
        source_id=DEFAULT_CAMERA_SOURCE_ID, status=SourceHealthStatus.FAILED,
        error_code="local_camera_stream_failed",
    )
    assert engine.listener is not None
    engine.listener(source_failure)
    errors, health_changes = [], []
    controller.engine_error.connect(errors.append)
    controller.operational_state_changed.connect(lambda: health_changes.append(True))

    if completion in {"dispatch-timeout", "dispatch-failure"}:
        with pytest.raises(RuntimeError) as failure:
            controller.refresh_local_cameras()
        assert failure.value is dispatch_error
    else:
        assert controller.refresh_local_cameras() is pending
        if completion == "timeout":
            pending.set_exception(SceneEngineRequestTimeoutError("camera metadata deadline exceeded"))
        elif completion == "rejected":
            pending.set_exception(SceneEngineCommandRejectedError("camera_enumeration_failed"))
        elif completion == "invalid":
            pending.set_result(object())
        elif completion == "cancelled":
            pending.cancel()
        elif completion == "reported-failure":
            pending.set_result(replace(result, devices=(), error_code=error_code))
        else:
            pending.set_result(result)
        _deliver_controller_results(controller)

    assert controller.last_engine_error_code == existing_error
    assert controller.source_health(DEFAULT_CAMERA_SOURCE_ID) == source_failure
    assert controller.engine_ready
    assert not engine.stopped
    assert errors == []
    assert health_changes == []
    assert controller.local_cameras.ready
    assert controller.local_cameras.supported
    assert controller.local_cameras.error_code == error_code
    if error_code:
        assert controller.local_cameras.devices == ()
    engine.list_local_cameras = original
    recovered = controller.refresh_local_cameras(force=False)
    assert recovered is not None and recovered.result() == result
    assert controller.last_engine_error_code == existing_error
    assert controller.source_health(DEFAULT_CAMERA_SOURCE_ID) == source_failure
    assert errors == []
    assert health_changes == []


@pytest.mark.parametrize("existing_error", ["", "engine_protocol_error", "source_unavailable"])
@pytest.mark.parametrize("completion", ["timeout", "dispatch-timeout", "dispatch-failure", "success"])
def test_runtime_camera_mode_outcomes_preserve_global_errors_and_inventory(
    request, existing_error, completion,
) -> None:
    class Engine(_Engine):
        def query_local_camera_modes(self, device_id, width, height, **kwargs):
            assert kwargs["deadline_ms"] == CAMERA_DISCOVERY_DEADLINE_MS
            if completion in {"dispatch-timeout", "dispatch-failure"}:
                raise error
            return pending

    error = (
        RuntimeError("camera mode metadata dispatch failed")
        if completion == "dispatch-failure"
        else SceneEngineRequestTimeoutError("camera mode metadata deadline exceeded")
    )
    pending = Future()
    engine = Engine()
    _documents, _runtime, controller = _runtime_controller(
        request, engine, _Projection(), request_ids=(),
    )
    controller.start_engine()
    controller.refresh_local_cameras()
    device = replace(controller.local_cameras.devices[0], resolution_ranges=(
        LocalVideoResolutionRange(CameraMediaType.RAW, "NV12", 640, 1920, 16, 480, 1080, 8),
    ))
    inventory = replace(controller.local_cameras, devices=(device,))
    controller._set_local_cameras(inventory)
    controller._set_last_engine_error_code(existing_error)
    source_failure = SourceHealthEvent(
        source_id=DEFAULT_CAMERA_SOURCE_ID, status=SourceHealthStatus.FAILED,
        error_code="local_camera_stream_failed",
    )
    assert engine.listener is not None
    engine.listener(source_failure)
    errors = []
    controller.engine_error.connect(errors.append)

    visible = controller.query_local_camera_modes(device.device_id, 800, 600)
    if completion == "timeout":
        pending.set_exception(error)
    elif completion == "success":
        queried = replace(device, resolution_ranges=(), formats=(
            replace(device.formats[0], width=800, height=600),
        ))
        pending.set_result(replace(inventory, devices=(queried,)))
    _deliver_controller_results(controller)

    if completion == "success":
        assert visible.result().devices == (queried,)
    else:
        with pytest.raises(RuntimeError) as failure:
            visible.result()
        assert failure.value is error
        assert controller.local_cameras == inventory
    assert controller.last_engine_error_code == existing_error
    assert controller.source_health(DEFAULT_CAMERA_SOURCE_ID) == source_failure
    assert controller.engine_ready
    assert not engine.stopped
    assert errors == []


@pytest.mark.parametrize("already_done", [False, True])
@pytest.mark.parametrize("identical_result", [False, True])
def test_runtime_camera_refresh_publishes_pending_cache_before_reentrant_completion(
    request, already_done, identical_result,
):
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request, engine, _Projection(), request_ids=(),
    )
    controller.start_engine()
    controller.refresh_local_cameras()
    cached = controller.local_cameras
    result = cached if identical_result else replace(cached, generation=cached.generation + 1)
    pending = Future()
    if already_done:
        pending.set_result(result)
    calls, states, reentrant = [], [], []

    def discover(**kwargs):
        calls.append(kwargs["request_id"])
        return pending

    def changed(discovery):
        states.append((discovery, controller.local_cameras_pending))
        if controller.local_cameras_pending:
            reentrant.append(controller.refresh_local_cameras(force=False))

    engine.list_local_cameras = discover
    controller.local_cameras_changed.connect(changed)

    assert controller.refresh_local_cameras() is pending

    assert states and states[0] == (cached, True)
    assert reentrant == [pending]
    assert len(calls) == 1
    if not already_done:
        assert controller.local_cameras == cached
        assert controller.local_cameras_pending
        pending.set_result(result)
    _deliver_controller_results(controller)
    assert controller.local_cameras == result
    assert not controller.local_cameras_pending
    assert [is_pending for _discovery, is_pending in states] == [True, False]
    cached_future = controller.refresh_local_cameras(force=False)
    assert cached_future is not None and cached_future.result() == result
    assert len(calls) == 1


def test_runtime_pending_camera_notification_cannot_restore_previous_engine_generation(request):
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request, engine, _Projection(), request_ids=(),
    )
    controller.start_engine()
    controller.refresh_local_cameras()
    old_result = controller.local_cameras
    old_future = _completed(old_result)
    engine.list_local_cameras = lambda **_kwargs: old_future
    replaced_generation = []

    def changed(discovery):
        if not controller.local_cameras_pending or replaced_generation:
            return
        replaced_generation.append(True)
        engine.generation = "replacement-during-discovery-notification"
        engine.emit_health(SceneEngineStatus.READY)

    controller.local_cameras_changed.connect(changed)

    assert controller.refresh_local_cameras() is old_future

    assert replaced_generation == [True]
    assert controller.engine_ready
    assert not controller.local_cameras.supported
    assert controller.local_cameras.devices == ()
    assert controller._local_camera_request_id == ""
    assert controller._local_camera_future is None
    assert not controller.local_cameras_pending


def test_runtime_coalesces_camera_refreshes_while_discovery_is_in_flight(request) -> None:
    class _PendingCameraEngine(_Engine):
        def __init__(self) -> None:
            super().__init__()
            self.camera_requests: list[str] = []
            self.camera_future: Future[LocalCameraDiscovery] = Future()

        def list_local_cameras(
            self,
            *,
            request_id: str,
            deadline_ms: int,
        ) -> Future[LocalCameraDiscovery]:
            assert deadline_ms > 0
            self.camera_requests.append(request_id)
            return self.camera_future

    engine = _PendingCameraEngine()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        _Projection(),
        request_ids=("hydrate", "initial-window-replay", "list-cameras"),
    )
    controller.start_engine()

    first = controller.refresh_local_cameras()
    second = controller.refresh_local_cameras()

    assert first is engine.camera_future
    assert second is first
    assert engine.camera_requests == ["list-cameras"]


def test_runtime_camera_dialog_open_reuses_successful_discovery(request) -> None:
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request, engine, _Projection(), request_ids=(),
    )
    controller.start_engine()
    first = controller.refresh_local_cameras()
    assert first is not None

    def unexpected_request(**kwargs):
        pytest.fail("Opening the camera dialog must reuse the ready discovery")

    engine.list_local_cameras = unexpected_request

    cached = controller.refresh_local_cameras(force=False)

    assert cached is not None and cached.done()
    assert cached.result() is first.result()


def test_runtime_device_event_invalidates_closed_dialog_cache_without_scanning(request):
    callbacks, closed = [], []

    def subscribe(callback):
        callbacks.append(callback)
        return SimpleNamespace(close=lambda: closed.append(True))

    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request, engine, _Projection(), request_ids=(),
        camera_device_notifications=subscribe,
    )
    controller.start_engine()
    discover = engine.list_local_cameras
    camera = discover(request_id="fixture", deadline_ms=1000).result()
    inventory = [replace(camera, devices=()), camera]
    calls = []

    def scan(**_kwargs):
        calls.append(True)
        assert callbacks  # Subscribe before the scan, so hotplug cannot fall in a gap.
        return _completed(inventory.pop(0))

    engine.list_local_cameras = scan
    first = controller.refresh_local_cameras(force=False)
    assert first.result().devices == ()
    assert len(callbacks) == 1
    thread = Thread(target=callbacks[0])
    thread.start()
    thread.join(timeout=2)
    assert not thread.is_alive()
    QCoreApplication.sendPostedEvents(controller, QEvent.Type.MetaCall)
    assert len(calls) == 1
    fresh = controller.refresh_local_cameras(force=False)
    assert fresh.result().devices == camera.devices
    assert len(calls) == 2
    assert len(callbacks) == 1
    controller.close()
    assert closed == [True]


@pytest.fixture
def camera_hotplug_runtime(request):
    notifications = SimpleNamespace(callback=None, starts=0, closes=0)

    def subscribe(callback):
        notifications.starts += 1
        notifications.callback = callback

        def close():
            notifications.closes += 1

        return SimpleNamespace(close=close)

    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request, engine, _Projection(), request_ids=(),
        camera_device_notifications=subscribe,
    )
    controller._camera_refresh_timer.setInterval(0)
    controller.start_engine()
    return engine, controller, notifications


def test_reconnect_notifications_start_without_opening_camera_dialog(camera_hotplug_runtime):
    engine, controller, notifications = camera_hotplug_runtime
    assert notifications.starts == 1
    calls = []
    controller._camera_recovery_timer.setInterval(0)
    engine.list_local_cameras = lambda **kwargs: pytest.fail("Closed dialog must not request inventory")

    def reconcile(revision, **kwargs):
        calls.append(revision)
        return _completed(engine._ack(kwargs["request_id"], 0, 0))

    engine.reconcile_local_cameras = reconcile
    for _ in range(5):
        notifications.callback()
    QCoreApplication.sendPostedEvents(controller, QEvent.Type.MetaCall)
    assert not calls
    wait_until(lambda: calls == [5], description="camera recovery with no dialog")
    controller.close()
    notifications.callback()
    QCoreApplication.sendPostedEvents(controller, QEvent.Type.MetaCall)
    assert calls == [5] and notifications.closes == 1


def test_reconnect_pending_notification_is_sent_to_restarted_engine(camera_hotplug_runtime):
    engine, controller, notifications = camera_hotplug_runtime
    calls = []
    controller._camera_recovery_timer.setInterval(0)
    engine.reconcile_local_cameras = lambda revision, **kwargs: (
        calls.append(revision) or _completed(engine._ack(kwargs["request_id"], 0, 0))
    )
    controller._set_engine_ready(False)
    notifications.callback()
    QCoreApplication.sendPostedEvents(controller, QEvent.Type.MetaCall)
    assert not calls and not controller._camera_recovery_timer.isActive()
    controller._set_engine_ready(True)
    wait_until(lambda: calls == [1], description="camera recovery after engine readiness")
    assert notifications.starts == 1


def test_reconnect_acknowledged_event_is_not_replayed_on_engine_restart(camera_hotplug_runtime):
    engine, controller, notifications = camera_hotplug_runtime
    calls = []
    controller._camera_recovery_timer.setInterval(0)
    engine.reconcile_local_cameras = lambda revision, **kwargs: (
        calls.append(revision) or _completed(engine._ack(kwargs["request_id"], 0, 0))
    )
    notifications.callback()
    QCoreApplication.sendPostedEvents(controller, QEvent.Type.MetaCall)
    wait_until(lambda: calls == [1], description="first physical camera change")
    assert controller._camera_recovery_revision is None
    controller._set_engine_ready(False)
    controller._set_engine_ready(True)
    assert not controller._camera_recovery_timer.isActive()
    assert calls == [1]


def test_older_reconnect_ack_does_not_consume_a_new_physical_change(camera_hotplug_runtime):
    engine, controller, notifications = camera_hotplug_runtime
    pending = []
    controller._camera_recovery_timer.setInterval(0)

    def reconcile(revision, **kwargs):
        future = Future()
        pending.append((revision, kwargs["request_id"], future))
        return future

    engine.reconcile_local_cameras = reconcile
    notifications.callback()
    QCoreApplication.sendPostedEvents(controller, QEvent.Type.MetaCall)
    wait_until(lambda: len(pending) == 1, description="first recovery dispatch")
    notifications.callback()
    QCoreApplication.sendPostedEvents(controller, QEvent.Type.MetaCall)
    assert controller._camera_recovery_revision == 2
    _, request_id, future = pending[0]
    future.set_result(engine._ack(request_id, 0, 0))
    assert controller._camera_recovery_revision == 2
    wait_until(lambda: len(pending) == 2, description="new recovery dispatch")
    _, request_id, future = pending[1]
    future.set_result(engine._ack(request_id, 0, 0))
    assert controller._camera_recovery_revision is None


def test_dialog_reopen_orders_topology_invalidation_before_inventory(camera_hotplug_runtime):
    engine, controller, notifications = camera_hotplug_runtime
    calls, pending = [], Future()
    inventory = engine.list_local_cameras

    def reconcile(revision, **kwargs):
        calls.append(("topology", revision))
        return pending

    def discover(**kwargs):
        calls.append(("inventory", None))
        return inventory(**kwargs)

    engine.reconcile_local_cameras = reconcile
    engine.list_local_cameras = discover
    notifications.callback()
    QCoreApplication.sendPostedEvents(controller, QEvent.Type.MetaCall)
    # Reopen immediately, before either debounce timer is delivered.
    controller.refresh_local_cameras()
    controller.refresh_local_cameras()
    assert calls == [("topology", 1), ("inventory", None), ("inventory", None)]
    assert not controller._camera_recovery_timer.isActive()
    pending.cancel()


def test_runtime_device_events_coalesce_and_keep_the_last_snapshot(camera_hotplug_runtime):
    engine, controller, notifications = camera_hotplug_runtime
    assert notifications.starts == 1
    first = controller.refresh_local_cameras().result()
    controller.set_local_camera_inventory_active(True)
    pending, calls = Future(), []

    def discover(**_kwargs):
        calls.append(True)
        return pending

    engine.list_local_cameras = discover
    for _ in range(5):
        notifications.callback()
    QCoreApplication.sendPostedEvents(controller, QEvent.Type.MetaCall)
    assert not calls  # Native callbacks only invalidate; enumeration is deferred.
    wait_until(lambda: len(calls) == 1, description="debounced camera inventory refresh")
    assert controller.local_cameras == first
    assert controller.local_cameras_pending
    assert controller.refresh_local_cameras() is pending
    pending.set_result(replace(first, generation=first.generation + 1, devices=()))
    assert controller.local_cameras.devices == ()
    assert not controller.local_cameras_pending
    assert len(calls) == 1
    assert notifications.starts == 1


def test_runtime_device_change_blocks_custom_queries_until_inventory_is_current(camera_hotplug_runtime):
    engine, controller, notifications = camera_hotplug_runtime
    initial = controller.refresh_local_cameras().result()
    device = replace(initial.devices[0], resolution_ranges=(LocalVideoResolutionRange(
        CameraMediaType.RAW, "NV12", 640, 1920, 16, 480, 1080, 8,
    ),))
    initial = replace(initial, devices=(device,))
    controller._set_local_cameras(initial)
    calls = []
    engine.query_local_camera_modes = lambda *args, **kwargs: calls.append(args) or Future()
    old_query = controller.query_local_camera_modes(device.device_id, 800, 600)
    assert len(calls) == 1
    notifications.callback()
    QCoreApplication.sendPostedEvents(controller, QEvent.Type.MetaCall)
    assert old_query.cancelled()
    assert controller.query_local_camera_modes(device.device_id, 800, 600).cancelled()
    pending = Future()
    engine.list_local_cameras = lambda **kwargs: pending
    controller.refresh_local_cameras()
    assert controller.query_local_camera_modes(device.device_id, 800, 600).cancelled()
    assert len(calls) == 1
    pending.set_result(initial)
    current_query = controller.query_local_camera_modes(device.device_id, 800, 600)
    assert not current_query.done()
    assert len(calls) == 2


@pytest.mark.parametrize("failed", [False, True])
def test_runtime_device_change_during_scan_discards_obsolete_outcome(camera_hotplug_runtime, failed):
    engine, controller, notifications = camera_hotplug_runtime
    initial = controller.refresh_local_cameras().result()
    controller.set_local_camera_inventory_active(True)
    scans = []

    def discover(**_kwargs):
        pending = Future()
        scans.append(pending)
        return pending

    engine.list_local_cameras = discover
    controller.refresh_local_cameras()
    notifications.callback()
    QCoreApplication.sendPostedEvents(controller, QEvent.Type.MetaCall)
    wait_until(lambda: not controller._camera_refresh_timer.isActive(), description="event debounce during pending scan")
    assert len(scans) == 1
    obsolete = replace(initial, generation=initial.generation + 1, devices=())
    if failed:
        scans[0].set_exception(RuntimeError("Device changed while enumerating"))
    else:
        scans[0].set_result(obsolete)
    assert controller.local_cameras == initial
    wait_until(lambda: len(scans) == 2, description="replacement scan after device change")
    assert controller.local_cameras == initial
    current = replace(initial, generation=initial.generation + 2)
    scans[1].set_result(current)
    assert controller.local_cameras == current
    QCoreApplication.processEvents()
    assert len(scans) == 2


def test_runtime_device_refresh_failure_waits_for_manual_retry(camera_hotplug_runtime):
    engine, controller, notifications = camera_hotplug_runtime
    initial = controller.refresh_local_cameras().result()
    controller.set_local_camera_inventory_active(True)
    pending = Future()
    engine.list_local_cameras = lambda **_kwargs: pending
    notifications.callback()
    wait_until(lambda: controller.local_cameras_pending, description="camera refresh after hotplug")
    pending.set_exception(SceneEngineRequestTimeoutError("Native discovery timed out"))
    assert controller.local_cameras.error_code == "discovery_timed_out"
    assert controller.engine_ready
    assert not controller._camera_refresh_timer.isActive()
    QCoreApplication.processEvents()
    assert not controller.local_cameras_pending
    engine.list_local_cameras = lambda **_kwargs: _completed(initial)
    assert controller.refresh_local_cameras().result() == initial


def test_runtime_hiding_camera_inventory_stops_scheduled_work(camera_hotplug_runtime):
    engine, controller, notifications = camera_hotplug_runtime
    initial = controller.refresh_local_cameras().result()
    controller.set_local_camera_inventory_active(True)
    calls = []
    engine.list_local_cameras = lambda **_kwargs: calls.append(True) or _completed(initial)
    notifications.callback()
    QCoreApplication.sendPostedEvents(controller, QEvent.Type.MetaCall)
    assert controller._camera_refresh_timer.isActive()
    controller.set_local_camera_inventory_active(False)
    QCoreApplication.processEvents()
    assert not calls
    assert controller.refresh_local_cameras(force=False).result() == initial
    assert calls == [True]


def test_runtime_close_stops_device_notifications_and_ignores_queued_events(camera_hotplug_runtime):
    engine, controller, notifications = camera_hotplug_runtime
    controller.refresh_local_cameras()
    controller.set_local_camera_inventory_active(True)
    calls = []
    engine.list_local_cameras = lambda **_kwargs: calls.append(True) or Future()
    notifications.callback()
    QCoreApplication.sendPostedEvents(controller, QEvent.Type.MetaCall)
    controller.close()
    notifications.callback()  # A callback already queued before native teardown.
    QCoreApplication.processEvents()
    assert controller.refresh_local_cameras() is None
    controller.close()
    assert notifications.closes == 1
    assert not calls


def test_runtime_notification_setup_failure_rescans_on_dialog_reopen(request):
    attempts = []

    def subscribe(_callback):
        attempts.append(True)
        raise OSError("Device notifications unavailable")

    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request, engine, _Projection(), request_ids=(), camera_device_notifications=subscribe,
    )
    controller.start_engine()
    scan = engine.list_local_cameras
    calls = []
    engine.list_local_cameras = lambda **kwargs: calls.append(True) or scan(**kwargs)
    assert controller.refresh_local_cameras(force=False).result().ready
    assert controller.refresh_local_cameras(force=False).result().ready
    assert attempts == [True]
    assert calls == [True, True]


def test_runtime_explicit_camera_refresh_replaces_cached_empty_inventory(request) -> None:
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request, engine, _Projection(), request_ids=(),
    )
    controller.start_engine()
    original = engine.list_local_cameras
    empty = replace(original(request_id="fixture", deadline_ms=1000).result(), devices=())
    requests = []

    def discover(**kwargs):
        requests.append(kwargs["request_id"])
        return _completed(empty)

    engine.list_local_cameras = discover
    controller.refresh_local_cameras(force=False)
    assert len(requests) == 1
    cached = controller.refresh_local_cameras(force=False)
    assert cached is not None and cached.result() is empty
    assert len(requests) == 1
    controller.refresh_local_cameras()
    assert len(requests) == 2


def test_runtime_camera_dispatch_failure_clears_cache_and_allows_retry(request) -> None:
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request, engine, _Projection(), request_ids=(),
    )
    controller.start_engine()
    original = engine.list_local_cameras
    controller.refresh_local_cameras()

    def fail(**kwargs):
        raise RuntimeError("Dispatch failed")

    engine.list_local_cameras = fail
    with pytest.raises(RuntimeError, match="Dispatch failed"):
        controller.refresh_local_cameras()
    assert controller.local_cameras.error_code == "discovery_request_failed"
    engine.list_local_cameras = original
    retry = controller.refresh_local_cameras(force=False)
    assert retry is not None and retry.result().supported


@pytest.mark.parametrize("reset", ["ready_generation", "start_generation", "failed", "stop"])
def test_runtime_camera_cache_is_invalidated_when_engine_resets(request, reset) -> None:
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request, engine, _Projection(), request_ids=(),
    )
    controller.start_engine()
    first = controller.refresh_local_cameras()
    assert first is not None
    if reset in {"ready_generation", "start_generation"}:
        engine.generation = "replacement-generation"
        if reset == "ready_generation":
            engine.emit_health(SceneEngineStatus.READY)
        else:
            controller._handle_started(engine.start(session_id=engine.session_id, deadline_ms=1000).result())
    elif reset == "failed":
        engine.emit_health(SceneEngineStatus.FAILED)
        engine.emit_health(SceneEngineStatus.READY)
    else:
        controller.stop_engine()
        controller.start_engine()

    assert not controller.local_cameras.supported
    refreshed = controller.refresh_local_cameras(force=False)
    assert refreshed is not None and refreshed is not first
    assert controller.local_cameras.supported


def test_runtime_camera_refresh_failure_does_not_cache_stale_inventory(request) -> None:
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request, engine, _Projection(), request_ids=(),
    )
    controller.start_engine()
    controller.refresh_local_cameras()
    pending: Future[LocalCameraDiscovery] = Future()
    original = engine.list_local_cameras
    engine.list_local_cameras = lambda **kwargs: pending
    assert controller.refresh_local_cameras() is pending
    assert controller.refresh_local_cameras(force=False) is pending
    pending.set_exception(RuntimeError("Discovery failed"))
    assert controller.local_cameras.error_code == "discovery_request_failed"
    engine.list_local_cameras = original

    retry = controller.refresh_local_cameras(force=False)

    assert retry is not None and retry is not pending
    assert controller.local_cameras.supported


@pytest.mark.parametrize("old_request_failed", [False, True])
def test_runtime_camera_refresh_ignores_previous_generation_completion(request, old_request_failed) -> None:
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request, engine, _Projection(), request_ids=(),
    )
    controller.start_engine()
    original = engine.list_local_cameras
    result = original(request_id="fixture", deadline_ms=1000).result()
    old: Future[LocalCameraDiscovery] = Future()
    current: Future[LocalCameraDiscovery] = Future()
    engine.list_local_cameras = lambda **kwargs: old
    assert controller.refresh_local_cameras() is old
    engine.generation = "replacement-generation"
    engine.emit_health(SceneEngineStatus.READY)
    engine.list_local_cameras = lambda **kwargs: current
    assert controller.refresh_local_cameras(force=False) is current

    if old_request_failed:
        old.set_exception(RuntimeError("Obsolete discovery failed"))
    else:
        old.set_result(result)
    assert not controller.local_cameras.supported
    assert controller.refresh_local_cameras(force=False) is current
    current.set_result(replace(result, generation=2))
    assert controller.local_cameras.generation == 2


def test_idle_fallback_updates_without_rehydrating_or_changing_foreground(request) -> None:
    projection = _Projection()
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(request, engine, projection, request_ids=())
    controller.start_engine()
    snapshots_before = len(engine.snapshots)
    desired = controller.desired_scenes
    controller.set_yeartext_image("fallback.png", 1)
    _deliver_controller_results(controller)
    assert engine.idle_updates[-1].yeartext_image_path == "fallback.png"
    assert len(engine.snapshots) == snapshots_before
    assert controller.desired_scenes == desired


def test_idle_choice_is_published_only_after_native_acceptance(request) -> None:
    class PendingEngine(_Engine):
        def set_idle_screen(self, state, *, request_id, sequence, deadline_ms):
            self.pending_state = state
            self.pending_ack = self._ack(request_id, sequence, self.snapshots[-1][1].document.revision)
            self.idle_future = Future()
            return self.idle_future
    engine = PendingEngine()
    _documents, _runtime, controller = _runtime_controller(request, engine, _Projection(), request_ids=())
    controller.start_engine()
    applied = []
    controller.idle_media_applied.connect(applied.append)
    controller.request_idle_media("idle.mp4")
    assert applied == []
    engine.idle_future.set_result(engine.pending_ack)
    _deliver_controller_results(controller)
    assert applied == ["idle.mp4"]
    assert not controller.content_is_playing


def test_idle_rejection_preserves_published_choice_and_restores_superseded_candidate(request) -> None:
    class PendingEngine(_Engine):
        def set_idle_screen(self, state, *, request_id, sequence, deadline_ms):
            self.pending_state = state
            self.pending_ack = self._ack(request_id, sequence, self.snapshots[-1][1].document.revision)
            self.idle_future = Future()
            return self.idle_future
    engine = PendingEngine()
    _documents, _runtime, controller = _runtime_controller(request, engine, _Projection(), request_ids=())
    controller.start_engine()
    applied = []
    controller.idle_media_applied.connect(applied.append)
    controller.request_idle_media("first.mp4")
    first_future, first_ack = engine.idle_future, engine.pending_ack
    controller.request_idle_media("broken.mp4")
    first_future.set_result(first_ack)
    _deliver_controller_results(controller)
    assert engine.pending_state.media_path == "broken.mp4"
    engine.idle_future.set_result(replace(engine.pending_ack, applied=False, error_code="idle_media_invalid"))
    _deliver_controller_results(controller)
    assert applied == []
    assert engine.pending_state.media_path == ""
    engine.idle_future.set_result(engine.pending_ack)
    _deliver_controller_results(controller)
    assert applied == [""]


class _PendingIdleEngine(_Engine):
    def __init__(self):
        super().__init__()
        self.idle_requests = []

    def set_idle_screen(self, state, *, request_id, sequence, deadline_ms):
        future = Future()
        ack = self._ack(request_id, sequence, self.snapshots[-1][1].document.revision)
        self.idle_requests.append((state, future, ack))
        return future

    def finish_idle(self, index, *, applied=True):
        _state, future, ack = self.idle_requests[index]
        future.set_result(ack if applied else replace(
            ack, applied=False, error_code="idle_media_invalid",
        ))


@pytest.mark.parametrize("applied", [True, False])
def test_idle_confirmation_uses_the_session_without_a_ui_listener(request, applied):
    from solin.core.projection.application import ProjectionSession

    session = ProjectionSession()
    session.set_idle_media_path("previous.png")
    session.set_state({"type": "image"})
    engine = _PendingIdleEngine()
    _, _, controller = _runtime_controller(request, engine, session, request_ids=())
    controller.start_engine()
    epoch, desired, takes = session.presentation_session_id, controller.desired_scenes, len(engine.takes)
    observations, errors = [], []
    controller.idle_media_applied.connect(lambda path: observations.append((path, session.idle_media_path)))
    controller.idle_media_failed.connect(errors.append)
    controller.request_idle_media("next.mp4")
    assert session.idle_media_path == "previous.png"
    engine.finish_idle(0, applied=applied)
    _deliver_controller_results(controller)
    if applied:
        assert session.idle_media_path == "next.mp4"
        assert observations == [("next.mp4", "next.mp4")]
        assert errors == []
    else:
        assert session.idle_media_path == "previous.png"
        assert errors == ["idle_media_invalid"]
        assert engine.idle_requests[1][0].media_path == "previous.png"
        engine.finish_idle(1)
        _deliver_controller_results(controller)
        assert observations == [("previous.png", "previous.png")]
    assert session.presentation_session_id == epoch
    assert controller.desired_scenes == desired and len(engine.takes) == takes


def test_restarted_generation_discards_an_unconfirmed_idle_choice(request):
    from solin.core.projection.application import ProjectionSession

    session = ProjectionSession()
    session.set_idle_media_path("confirmed.mp4")
    engine = _PendingIdleEngine()
    _, _, controller = _runtime_controller(request, engine, session, request_ids=())
    controller.start_engine()
    controller.request_idle_media("pending.mp4")
    engine.generation = "replacement-generation"
    engine.emit_health(SceneEngineStatus.READY)
    _deliver_controller_results(controller)
    assert engine.snapshots[-1][1].idle_screen.media_path == "confirmed.mp4"
    engine.finish_idle(0)
    _deliver_controller_results(controller)
    assert session.idle_media_path == "confirmed.mp4"
    assert controller._idle_in_flight is None


@pytest.mark.parametrize("applied", [True, False])
def test_profile_switch_waits_for_idle_and_replays_the_confirmed_session(
    scene_workspace_factory, request, tmp_path, applied,
):
    from solin.core.projection.application import ProjectionSession

    workspace, collection = _real_workspace(scene_workspace_factory, tmp_path)
    session, engine = ProjectionSession(), _PendingIdleEngine()
    session.set_idle_media_path("previous.png")
    controller = SceneRuntimeController(workspace, session, engine=engine, session_id="test-session")
    request.addfinalizer(controller.close)
    controller.start_engine()
    controller.request_idle_media("candidate.mp4")
    future = controller.activate_scene_profile(collection.id)
    assert controller.profile_activation_in_progress
    assert len(engine.snapshots) == 1 and not future.done()
    engine.finish_idle(0, applied=applied)
    _deliver_controller_results(controller)
    assert future.result().applied
    assert workspace.active_collection.id == collection.id
    expected = "candidate.mp4" if applied else "previous.png"
    assert engine.snapshots[-1][1].idle_screen.media_path == expected
    assert session.idle_media_path == expected


def test_shutdown_cancels_a_profile_staged_behind_idle(
    scene_workspace_factory, request, tmp_path,
):
    workspace, collection = _real_workspace(scene_workspace_factory, tmp_path)
    engine = _PendingIdleEngine()
    controller = SceneRuntimeController(workspace, _Projection(), engine=engine, session_id="test-session")
    request.addfinalizer(controller.close)
    controller.start_engine()
    controller.request_idle_media("pending.mp4")
    future = controller.activate_scene_profile(collection.id)
    controller.stop_engine()
    assert future.cancelled() and len(engine.snapshots) == 1
    engine.finish_idle(0)
    _deliver_controller_results(controller)
    assert len(engine.snapshots) == 1


def test_idle_recovery_health_is_reported_once_even_without_the_scenes_ui(request):

    engine = _Engine()
    document = _document()
    document = replace(document, sources=(*document.sources, SourceDefinition(
        id="idle-capable-source", kind=SourceKind.SOLIN_CONTENT,
        name="Idle screen", configuration=SolinContentConfig(),
    )))
    _, _, controller = _runtime_controller(
        request, engine, _Projection(), request_ids=(), document=document,
    )
    controller.start_engine()
    failures = []
    controller.idle_media_failed.connect(failures.append)
    event = SourceHealthEvent(
        source_id="idle-capable-source", status=SourceHealthStatus.FAILED,
        error_code="idle_media_unavailable", message="Idle media unavailable",
    )
    engine.listener(event)
    engine.listener(event)
    _deliver_controller_results(controller)
    assert failures == ["idle_media_unavailable"]



@pytest.mark.parametrize(
    ("current_has_idle", "target_is_idle", "stage_behind_idle", "expected_failures"),
    [
        (False, True, False, ["idle_media_unavailable"]),
        (False, False, False, []),
        (True, False, False, []),
        (False, True, True, []),
        (True, False, True, ["idle_media_unavailable"]),
    ],
)
def test_idle_recovery_during_profile_hydration_uses_dispatched_document(
    scene_workspace_factory, request, tmp_path,
    current_has_idle, target_is_idle, stage_behind_idle, expected_failures,
):
    from solin.core.scenes.model import ColorSourceConfig

    class PendingEngine(_PendingGeometryEngine):
        defer_idle = False

        def set_idle_screen(self, state, *, request_id, sequence, deadline_ms):
            if not self.defer_idle:
                return super().set_idle_screen(
                    state, request_id=request_id, sequence=sequence, deadline_ms=deadline_ms,
                )
            self.idle_future = Future()
            self.idle_request = (request_id, sequence)
            return self.idle_future

    workspace, collection = _real_workspace(scene_workspace_factory, tmp_path)
    previous_id = workspace.active_collection.id
    source_id = "profile-recovery-source"
    source = SourceDefinition(
        id=source_id, kind=SourceKind.SOLIN_CONTENT,
        name="Idle screen", configuration=SolinContentConfig(),
    )
    if current_has_idle:
        workspace.documents.create_source(source)
    prepared = workspace.prepare_collection_activation(collection.id)
    prepared.documents.create_source(source if target_is_idle else SourceDefinition(
        id=source_id, kind=SourceKind.COLOR,
        name="Background", configuration=ColorSourceConfig(),
    ))
    workspace.discard_collection_activation(prepared)
    engine = PendingEngine(defer_hydration=True)
    controller = SceneRuntimeController(
        workspace, _Projection(), engine=engine, session_id="test-session",
    )
    request.addfinalizer(controller.close)
    controller.start_engine()
    engine.finish_hydration(0)
    _deliver_controller_results(controller)
    failures = []
    controller.idle_media_failed.connect(failures.append)
    if stage_behind_idle:
        engine.defer_idle = True
        controller.request_idle_media("pending.mp4")
    controller.activate_scene_profile(collection.id)
    assert workspace.active_collection.id == previous_id
    event = SourceHealthEvent(
        source_id=source_id, status=SourceHealthStatus.FAILED,
        error_code="idle_media_unavailable", message="Idle media unavailable",
    )

    engine.listener(event)
    engine.listener(event)
    _deliver_controller_results(controller)

    assert failures == expected_failures
    assert controller.source_health(source_id) == event
    assert workspace.active_collection.id == previous_id
    if not stage_behind_idle:
        engine.finish_hydration(1)
        _deliver_controller_results(controller)
        assert workspace.active_collection.id == collection.id
        assert failures == expected_failures
        assert controller.source_health(source_id) == event
        # A repeated health report after commit remains deduplicated.
        engine.listener(event)
        _deliver_controller_results(controller)
        assert failures == expected_failures
    else:
        engine.idle_future.set_result(engine._ack(*engine.idle_request, 0))
        _deliver_controller_results(controller)
        engine.finish_hydration(1)
        _deliver_controller_results(controller)
        assert workspace.active_collection.id == collection.id
        assert controller.source_health(source_id) is None


@pytest.fixture
def pending_profile_health(scene_workspace_factory, request, tmp_path):
    from solin.core.scenes.model import ColorSourceConfig

    workspace, collection = _real_workspace(scene_workspace_factory, tmp_path)
    source_id = "reused-profile-health-source"
    workspace.documents.create_source(SourceDefinition(
        id=source_id, kind=SourceKind.SOLIN_CONTENT,
        name="Idle screen", configuration=SolinContentConfig(),
    ))
    prepared = workspace.prepare_collection_activation(collection.id)
    prepared.documents.create_source(SourceDefinition(
        id=source_id, kind=SourceKind.COLOR,
        name="Background", configuration=ColorSourceConfig(),
    ))
    workspace.discard_collection_activation(prepared)
    engine = _PendingGeometryEngine(defer_hydration=True)
    controller = SceneRuntimeController(
        workspace, _Projection(), engine=engine, session_id="test-session",
    )
    request.addfinalizer(controller.close)
    controller.start_engine()
    engine.finish_hydration(0)
    _deliver_controller_results(controller)
    return workspace, collection, controller, engine, source_id


@pytest.mark.parametrize("fresh_status", [None, *SourceHealthStatus])
def test_profile_commit_retains_only_fresh_target_health(pending_profile_health, fresh_status):
    workspace, collection, controller, engine, source_id = pending_profile_health
    old_event = SourceHealthEvent(
        source_id=source_id, status=SourceHealthStatus.FAILED,
        error_code="idle_media_unavailable", message="Idle media unavailable",
    )
    engine.listener(old_event)
    _deliver_controller_results(controller)
    controller.activate_scene_profile(collection.id)
    expected = None
    if fresh_status is not None:
        event = replace(
            old_event, status=fresh_status,
            error_code="" if fresh_status is SourceHealthStatus.READY else old_event.error_code,
        )
        engine.listener(event)
        if fresh_status is not SourceHealthStatus.STOPPED:
            expected = event
    # A health report for a source absent from the dispatched target must not
    # survive the commit even though it reaches the generic event cache.
    engine.listener(replace(old_event, source_id="unrelated-source"))
    _deliver_controller_results(controller)
    committed_health = []
    controller.document_changed.connect(
        lambda _document: committed_health.append(controller.source_health(source_id)),
    )

    engine.finish_hydration(1)
    _deliver_controller_results(controller)

    assert workspace.active_collection.id == collection.id
    assert workspace.documents.document.source(source_id).kind is SourceKind.COLOR
    assert controller.source_health(source_id) == expected
    assert committed_health == [expected]
    assert controller.source_health("unrelated-source") is None


@pytest.mark.parametrize("outcome", ["rejected", "error", "cancelled", "invalid_ack"])
def test_failed_profile_health_does_not_leak_into_retry(pending_profile_health, outcome):
    workspace, collection, controller, engine, source_id = pending_profile_health
    previous_id = workspace.active_collection.id
    controller.activate_scene_profile(collection.id)
    event = SourceHealthEvent(
        source_id=source_id, status=SourceHealthStatus.FAILED,
        error_code="source_unavailable", message="Source unavailable",
    )
    engine.listener(event)
    _deliver_controller_results(controller)
    future = engine.hydration_futures[1]
    if outcome == "error":
        future.set_exception(RuntimeError("Hydration failed"))
    elif outcome == "cancelled":
        future.cancel()
    else:
        request_id, snapshot = engine.snapshots[1]
        ack = engine._ack(request_id, snapshot.sequence, snapshot.document.revision)
        future.set_result(
            replace(ack, applied=False, error_code="hydrate_failed")
            if outcome == "rejected" else replace(ack, request_id="wrong-request")
        )
    _deliver_controller_results(controller)
    assert workspace.active_collection.id == previous_id
    assert not controller.profile_activation_in_progress

    # The same target ID receives no new health in the second transaction.
    controller.activate_scene_profile(collection.id)
    engine.finish_hydration(len(engine.hydration_futures) - 1)
    _deliver_controller_results(controller)
    assert workspace.active_collection.id == collection.id
    assert controller.source_health(source_id) is None


@pytest.mark.parametrize("reset", ["failed", "generation_changed", "stop"])
def test_profile_health_is_discarded_on_engine_reset(pending_profile_health, reset):
    workspace, collection, controller, engine, source_id = pending_profile_health
    controller.activate_scene_profile(collection.id)
    event = SourceHealthEvent(
        source_id=source_id, status=SourceHealthStatus.FAILED,
        error_code="source_unavailable", message="Source unavailable",
    )
    engine.listener(event)
    _deliver_controller_results(controller)
    if reset == "stop":
        controller.stop_engine()
        controller.start_engine()
        engine.finish_hydration(len(engine.hydration_futures) - 1)
    elif reset == "generation_changed":
        engine.generation = "new-process-generation"
        engine.emit_health(SceneEngineStatus.READY)
    else:
        engine.emit_health(SceneEngineStatus.FAILED)
    _deliver_controller_results(controller)
    if reset == "failed":
        # A queued source report after engine failure is not part of a live
        # profile hydration and must not repopulate its retained health.
        engine.listener(event)
        _deliver_controller_results(controller)

    # Even if the queued ACK arrives later, health from the old native graph
    # cannot be restored into the activated document.
    engine.finish_hydration(1)
    _deliver_controller_results(controller)
    if workspace.active_collection.id != collection.id:
        controller.activate_scene_profile(collection.id)
        engine.finish_hydration(len(engine.hydration_futures) - 1)
        _deliver_controller_results(controller)
    assert workspace.active_collection.id == collection.id
    assert controller.source_health(source_id) is None


def test_committing_a_layer_resize_does_not_rehydrate(request) -> None:
    # Resizing/moving a source in the canvas must NOT rebuild the scene graph
    # (which re-opens every source, e.g. the camera). It should be applied live.
    projection = _Projection()
    engine = _Engine()
    documents, _runtime, controller = _runtime_controller(
        request,
        engine, projection,
        request_ids=("hydrate",) + tuple(f"take-{i}" for i in range(20)),
    )
    controller.start_engine()
    assert controller.engine_ready
    baseline = len(engine.snapshots)

    scene = documents.document.scene(CONTENT_SCENE_ID)
    layer = scene.layers[0]
    documents.update_layer(
        CONTENT_SCENE_ID,
        layer.id,
        replace(layer, rect=NormalizedRect(x=0.3, y=0.3, width=0.4, height=0.4)),
    )

    assert len(engine.snapshots) == baseline, (
        "a layer resize must not re-hydrate the engine"
    )


def test_runtime_prepares_and_takes_without_full_snapshot_on_hot_path(request) -> None:
    projection = _Projection()
    engine = _Engine()
    cleanup = ExitStack()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        projection,
        request_ids=(
            "hydrate",
            "prepare-program",
            "take-program",
            "prepare-media",
            "take-media",
            "prepare-pip-media",
            "take-pip-media",
            "prepare-pip-vcam",
            "take-pip-vcam",
            "output",
        ),
        cleanup=cleanup,
    )

    assert controller.desired_scene(BusId.EDITOR) == CAMERA_SCENE_ID
    assert controller.applied_scene(BusId.EDITOR) is None
    readiness: list[bool] = []
    controller.engine_ready_changed.connect(readiness.append)
    controller.start_engine()
    assert controller.engine_ready
    assert controller.applied_scene(BusId.EDITOR) == CAMERA_SCENE_ID
    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == CAMERA_SCENE_ID
    assert len(engine.snapshots) == 1

    projection.set_type("image")
    assert controller.desired_scene(BusId.EDITOR) == CONTENT_SCENE_ID
    assert controller.applied_scene(BusId.EDITOR) == CONTENT_SCENE_ID
    assert len(engine.snapshots) == 1
    assert engine.preparations[-1][2] == CONTENT_SCENE_ID

    controller.select_scene(BusId.VIRTUAL_CAMERA, CONTENT_CAMERA_PIP_SCENE_ID)
    assert controller.applied_scene(BusId.EDITOR) == (
        CONTENT_CAMERA_PIP_SCENE_ID
    )
    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == (CONTENT_CAMERA_PIP_SCENE_ID)
    assert controller.applied_scene(BusId.MEDIA_WINDOWS) == CONTENT_SCENE_ID
    assert len(engine.snapshots) == 1

    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, True)
    assert [(bus, on) for _id, bus, on in engine.outputs] == [(BusId.VIRTUAL_CAMERA, True)]
    cleanup.close()
    assert engine.stopped
    assert not controller.engine_ready
    assert readiness == [True, False]


def test_selection_reconciles_when_the_saved_auto_return_scene_is_unchanged(request) -> None:
    bus_id = BusId.VIRTUAL_CAMERA
    projection = _Projection()
    engine = _Engine()
    _documents, runtime, controller = _runtime_controller(
        request,
        engine,
        projection,
        request_ids=(),
    )
    runtime.select_scene(bus_id, CAMERA_SCENE_ID)
    other_bus = BusId.VIRTUAL_CAMERA if bus_id is BusId.MEDIA_WINDOWS else BusId.MEDIA_WINDOWS
    other_before = controller.runtime.state.output(other_bus)
    projection.set_type("image")
    assert controller.desired_scene(bus_id) == CONTENT_SCENE_ID

    before = runtime.state
    after = controller.select_scene(bus_id, CAMERA_SCENE_ID)
    assert after is before

    assert controller.desired_scene(bus_id) == CAMERA_SCENE_ID
    assert not controller.return_scene_override_available(bus_id)
    assert controller.runtime.state.output(other_bus) == other_before
    assert controller.desired_scene(other_bus) == CONTENT_SCENE_ID


def test_auto_media_returns_to_the_chosen_output_base_scene(request) -> None:
    bus_id = BusId.VIRTUAL_CAMERA
    projection = _Projection()
    _documents, runtime, controller = _runtime_controller(
        request,
        _Engine(),
        projection,
        request_ids=(),
    )
    runtime.select_scene(bus_id, CONTENT_CAMERA_PIP_SCENE_ID)

    other_bus = BusId.VIRTUAL_CAMERA if bus_id is BusId.MEDIA_WINDOWS else BusId.MEDIA_WINDOWS
    other_before = controller.runtime.state.output(other_bus)
    projection.set_type("image")

    assert controller.desired_scene(bus_id) == CONTENT_SCENE_ID
    assert controller.runtime.state.output(bus_id).base_scene_id == CONTENT_CAMERA_PIP_SCENE_ID

    projection.set_type("idle")

    assert controller.desired_scene(bus_id) == (CONTENT_CAMERA_PIP_SCENE_ID)
    assert controller.runtime.state.output(other_bus) == other_before
    assert controller.desired_scene(other_bus) == CAMERA_SCENE_ID


def test_audio_only_playback_does_not_trigger_native_scene_auto_switch(request) -> None:
    projection = _Projection()
    _documents, _runtime, controller = _runtime_controller(
        request,
        _Engine(),
        projection,
        request_ids=(),
    )

    projection.set_state({"type": "video", "is_audio": True})

    assert controller.desired_scene(BusId.VIRTUAL_CAMERA) == CAMERA_SCENE_ID


@pytest.mark.parametrize("preview_visible", [False, True])
def test_audio_only_mp4_does_not_take_the_automatic_media_scene(
    request, player_preview_target, preview_visible,
) -> None:
    projection, engine = _Projection(), _Engine()
    engine.video_ready = False
    _, _, controller = _runtime_controller(request, engine, projection, request_ids=())
    controller.start_engine()
    target = player_preview_target if preview_visible else replace(player_preview_target, bus_id=BusId.MEDIA_WINDOWS)
    controller.set_window_targets((target,))

    # The container looks like video until the native decoder selects its tracks.
    projection.set_state({"type": "video", "path": "audio.mp4", "is_audio": False})
    audio_ready = MediaPresentationReadyEvent(
        engine.session_id, engine.generation, projection.session_id, has_video=False,
    )
    _deliver_controller_results(controller)
    assert not engine.takes
    controller._consume_engine_event(MediaTrackSelectedEvent(
        engine.session_id, engine.generation, projection.session_id, has_video=False,
    ))
    _deliver_controller_results(controller)
    assert not engine.takes
    assert engine.cleared_content_epochs == []
    controller._consume_engine_event(audio_ready)
    _deliver_controller_results(controller)

    assert not engine.takes
    assert all(controller.applied_scene(bus_id) == CAMERA_SCENE_ID for bus_id in DELIVERY_BUSES)
    assert engine.offscreen_video_epochs == []
    assert engine.cleared_content_epochs == [projection.session_id]
    assert projection.state["is_audio"] is False

    projection.set_state({"type": "video", "path": "video.mp4", "is_audio": False})
    controller._consume_engine_event(audio_ready)
    _deliver_controller_results(controller)
    assert not engine.takes
    controller._consume_engine_event(replace(audio_ready, content_media_epoch=projection.session_id, has_video=True))
    _deliver_controller_results(controller)
    assert all(controller.applied_scene(bus_id) == CONTENT_SCENE_ID for bus_id in DELIVERY_BUSES)


@pytest.mark.parametrize("event_type", [MediaTrackSelectedEvent, MediaPresentationReadyEvent])
@pytest.mark.parametrize("has_video", [False, True], ids=["audio", "video"])
def test_operator_selection_before_mp4_classification_keeps_the_right_base(
    request, event_type, has_video,
) -> None:
    projection, engine = _Projection(), _Engine()
    engine.video_ready = False
    _, runtime, controller = _runtime_controller(request, engine, projection, request_ids=())
    controller.start_engine()
    projection.set_state({"type": "video", "path": "opening.mp4"})
    bus_id = BusId.VIRTUAL_CAMERA
    controller.select_scene(bus_id, CONTENT_CAMERA_PIP_SCENE_ID)
    _deliver_controller_results(controller)
    assert runtime.state.output(bus_id).base_scene_id == CAMERA_SCENE_ID
    assert controller.desired_scene(bus_id) == CONTENT_CAMERA_PIP_SCENE_ID
    assert not engine.takes

    classification = event_type(engine.session_id, engine.generation, projection.session_id, has_video)
    engine.listener(classification)
    expected_base = CAMERA_SCENE_ID if has_video else CONTENT_CAMERA_PIP_SCENE_ID
    assert runtime.state.output(bus_id).base_scene_id == expected_base
    if event_type is MediaTrackSelectedEvent:
        engine.listener(MediaPresentationReadyEvent(
            engine.session_id, engine.generation, projection.session_id, has_video,
        ))
    _deliver_controller_results(controller)

    assert controller.applied_scene(bus_id) == CONTENT_CAMERA_PIP_SCENE_ID
    assert runtime.state.output(BusId.MEDIA_WINDOWS).base_scene_id == CAMERA_SCENE_ID
    projection.set_type("idle")
    assert controller.applied_scene(bus_id) == expected_base


@pytest.mark.parametrize("action", [
    "new-selection", "manual-take", "change-return", "keep-return", "resume-auto", "new-epoch",
])
def test_audio_classification_respects_routing_changes_after_operator_selection(request, action) -> None:
    projection, engine = _Projection(), _Engine()
    engine.video_ready = False
    _, runtime, controller = _runtime_controller(request, engine, projection, request_ids=())
    controller.start_engine()
    projection.set_state({"type": "video", "path": "opening.mp4"})
    bus_id = BusId.MEDIA_WINDOWS
    controller.select_scene(bus_id, CONTENT_CAMERA_PIP_SCENE_ID)
    original_epoch = projection.session_id
    expected = NO_SIGNAL_SCENE_ID
    if action == "new-selection":
        controller.select_scene(bus_id, CONTENT_SCENE_ID)
        expected = CONTENT_SCENE_ID
    elif action == "manual-take":
        controller.take_scene(bus_id, expected)
    elif action == "change-return":
        controller.set_return_scene(bus_id, expected)
    elif action == "keep-return":
        expected = CAMERA_SCENE_ID
        controller.set_return_scene(bus_id, expected)
    elif action == "resume-auto":
        controller.set_program_automatic(False)
        controller.set_program_automatic(True)
        expected = CAMERA_SCENE_ID
    else:
        projection.set_state({"type": "video", "path": "next.mp4"})
        controller.select_scene(bus_id, CONTENT_SCENE_ID)
        engine.listener(MediaTrackSelectedEvent(engine.session_id, engine.generation, original_epoch, False))
        assert runtime.state.output(bus_id).base_scene_id == CAMERA_SCENE_ID
        expected = CONTENT_SCENE_ID

    engine.listener(MediaPresentationReadyEvent(engine.session_id, engine.generation, projection.session_id, False))
    _deliver_controller_results(controller)
    assert runtime.state.output(bus_id).base_scene_id == expected
    assert controller.applied_scene(bus_id) == expected


def test_audio_selection_stays_requested_while_its_base_cannot_be_saved(request, monkeypatch) -> None:
    class FailingStore:
        def save(self, _state, *, expected_revision=None) -> None:
            raise OSError("Runtime save failed")

    projection, engine = _Projection(), _Engine()
    engine.video_ready = False
    _, runtime, controller = _runtime_controller(request, engine, projection, request_ids=())
    controller.start_engine()
    projection.set_state({"type": "video", "path": "opening.mp4"})
    bus_id = BusId.VIRTUAL_CAMERA
    controller.select_scene(bus_id, CONTENT_CAMERA_PIP_SCENE_ID)

    with monkeypatch.context() as patch:
        patch.setattr(runtime, "_store", FailingStore())
        engine.listener(MediaTrackSelectedEvent(engine.session_id, engine.generation, projection.session_id, False))
        assert controller.desired_scene(bus_id) == CONTENT_CAMERA_PIP_SCENE_ID
        assert runtime.state.output(bus_id).base_scene_id == CAMERA_SCENE_ID

    engine.listener(MediaPresentationReadyEvent(engine.session_id, engine.generation, projection.session_id, False))
    _deliver_controller_results(controller)
    assert controller.applied_scene(bus_id) == CONTENT_CAMERA_PIP_SCENE_ID
    assert runtime.state.output(bus_id).base_scene_id == CONTENT_CAMERA_PIP_SCENE_ID


def test_initial_hydration_keeps_base_scenes_while_native_readiness_is_absent(request) -> None:
    projection, engine = _Projection(), _Engine()
    projection.set_type("video")
    engine.video_ready = False
    _, _, controller = _runtime_controller(request, engine, projection, request_ids=())

    controller.start_engine()
    _deliver_controller_results(controller)

    assert all(controller.applied_scene(bus_id) == CAMERA_SCENE_ID for bus_id in DELIVERY_BUSES)
    assert not engine.takes


@pytest.mark.parametrize("has_video", [False, True])
@pytest.mark.parametrize("legacy_preview", [False, True], ids=["preview-closed", "flag-off"])
def test_automatic_take_without_content_waits_for_tracks_but_never_requests_a_frame(
    request, player_preview_target, has_video, legacy_preview,
):
    projection, engine = _Projection(), _Engine()
    engine.video_ready = False
    documents, _, controller = _runtime_controller(request, engine, projection, request_ids=())
    documents.set_program_media_scene(NO_SIGNAL_SCENE_ID)
    controller.start_engine()
    if legacy_preview:
        controller.set_window_targets((replace(player_preview_target, bus_id=BusId.MEDIA_WINDOWS),))
    projection.set_type("video")
    _deliver_controller_results(controller)
    assert not engine.takes
    assert not engine.preparations

    selection = MediaTrackSelectedEvent(
        engine.session_id, engine.generation, projection.session_id, has_video=has_video,
    )
    controller._consume_engine_event(replace(selection, content_media_epoch=projection.session_id - 1))
    _deliver_controller_results(controller)
    assert not engine.takes
    controller._consume_engine_event(selection)
    _deliver_controller_results(controller)
    expected = NO_SIGNAL_SCENE_ID if has_video else CAMERA_SCENE_ID
    assert all(controller.applied_scene(bus_id) == expected for bus_id in DELIVERY_BUSES)
    assert bool(engine.takes) is has_video
    assert all(epoch is None for epoch in engine.preparation_content_media_epochs)
    assert engine.offscreen_frame_epochs == engine.offscreen_video_epochs == []


def test_automatic_take_without_content_discards_preparation_after_media_changes(request, monkeypatch):
    projection, engine = _Projection(), _Engine()
    documents, _, controller = _runtime_controller(request, engine, projection, request_ids=())
    documents.set_program_media_scene(NO_SIGNAL_SCENE_ID)
    controller.start_engine()
    prepare_scene = engine.prepare_scene
    pending = Future()
    prepared = []

    def defer_first_preparation(*args, **kwargs):
        result = prepare_scene(*args, **kwargs)
        if prepared:
            return result
        prepared.append(result.result())
        return pending

    monkeypatch.setattr(engine, "prepare_scene", defer_first_preparation)
    projection.set_type("video")
    controller._consume_engine_event(MediaTrackSelectedEvent(
        engine.session_id, engine.generation, projection.session_id, has_video=True,
    ))
    _deliver_controller_results(controller)
    assert len(prepared) == 1

    projection.set_state({"type": "video", "path": "audio.mp4", "is_audio": False})
    pending.set_result(prepared[0])
    _deliver_controller_results(controller)
    assert not engine.takes
    assert engine.cancelled == [prepared[0].request_id]

    controller._consume_engine_event(MediaTrackSelectedEvent(
        engine.session_id, engine.generation, projection.session_id, has_video=False,
    ))
    _deliver_controller_results(controller)
    assert all(controller.applied_scene(bus_id) == CAMERA_SCENE_ID for bus_id in DELIVERY_BUSES)

    projection.set_state({"type": "video", "path": "next.mp4", "is_audio": False})
    controller._consume_engine_event(MediaTrackSelectedEvent(
        engine.session_id, engine.generation, projection.session_id, has_video=True,
    ))
    _deliver_controller_results(controller)
    assert all(controller.applied_scene(bus_id) == NO_SIGNAL_SCENE_ID for bus_id in DELIVERY_BUSES)
    assert all(epoch is None for epoch in engine.preparation_content_media_epochs)


def test_video_track_selection_does_not_release_content_take_or_preview(request, player_preview_target):
    projection, engine = _Projection(), _Engine()
    engine.video_ready = False
    _, _, controller = _runtime_controller(request, engine, projection, request_ids=())
    controller.set_window_targets((player_preview_target,))
    controller.start_engine()
    projection.set_type("video")
    _deliver_controller_results(controller)
    assert projection.session_id in engine.preparation_content_media_epochs

    controller._consume_engine_event(MediaTrackSelectedEvent(
        engine.session_id, engine.generation, projection.session_id, has_video=True,
    ))
    _deliver_controller_results(controller)
    assert not engine.takes
    assert engine.offscreen_video_epochs == []

    controller._consume_engine_event(MediaPresentationReadyEvent(
        engine.session_id, engine.generation, projection.session_id, has_video=True,
    ))
    _deliver_controller_results(controller)
    assert all(controller.applied_scene(bus_id) == CONTENT_SCENE_ID for bus_id in DELIVERY_BUSES)


@pytest.mark.parametrize("base_scene", [CAMERA_SCENE_ID, CONTENT_CAMERA_PIP_SCENE_ID])
@pytest.mark.parametrize("internal_preview", [False, True])
def test_audio_only_mp4_returns_to_base_before_publishing_offscreen(
    request, monkeypatch, player_preview_target, base_scene, internal_preview,
) -> None:
    projection, engine = _Projection(), _Engine()
    _, runtime, controller = _runtime_controller(request, engine, projection, request_ids=())
    runtime.select_base_scenes(dict.fromkeys(DELIVERY_BUSES, base_scene))
    target = player_preview_target if internal_preview else replace(player_preview_target, bus_id=BusId.MEDIA_WINDOWS)
    controller.set_window_targets((target,))
    controller.start_engine()
    projection.set_type("video")
    _deliver_controller_results(controller)
    assert all(controller.applied_scene(bus_id) == CONTENT_SCENE_ID for bus_id in DELIVERY_BUSES)
    baseline = len(engine.takes)

    take = engine.take_prepared
    acknowledgements = []

    def defer_take(preparation, **kwargs):
        ack = take(preparation, **kwargs).result()
        future = Future()
        acknowledgements.append((future, ack))
        return future

    monkeypatch.setattr(engine, "take_prepared", defer_take)
    engine.video_ready = False
    projection.set_state({"type": "video", "path": "audio.mp4", "is_audio": False})
    controller._consume_engine_event(MediaPresentationReadyEvent(
        engine.session_id, engine.generation, projection.session_id, has_video=False,
    ))
    _deliver_controller_results(controller)

    for index, bus_id in enumerate((BusId.VIRTUAL_CAMERA, BusId.MEDIA_WINDOWS, BusId.EDITOR)):
        assert engine.cleared_content_epochs == []
        assert len(acknowledgements) == index + 1
        preparation = engine.takes[baseline + index][1]
        assert (preparation.bus_id, preparation.scene_id) == (bus_id, base_scene)
        future, ack = acknowledgements[index]
        future.set_result(ack)
        _deliver_controller_results(controller)

    assert all(controller.applied_scene(bus_id) == base_scene for bus_id in DELIVERY_BUSES)
    if base_scene == CONTENT_CAMERA_PIP_SCENE_ID:
        assert engine.preparation_content_source_kinds[-3:] == [ContentSourceKind.IDLE] * 3
        assert engine.cleared_content_epochs == []
    else:
        assert engine.cleared_content_epochs == [projection.session_id]


def test_manual_content_take_uses_idle_during_confirmed_audio_only_mp4(request) -> None:
    projection, engine = _Projection(), _Engine()
    engine.video_ready = False
    _, _, controller = _runtime_controller(request, engine, projection, request_ids=())
    controller.start_engine()
    projection.set_state({"type": "video", "path": "audio.mp4", "is_audio": False})
    controller.take_scene(BusId.VIRTUAL_CAMERA, CONTENT_CAMERA_PIP_SCENE_ID)
    _deliver_controller_results(controller)
    assert not engine.takes

    controller._consume_engine_event(MediaPresentationReadyEvent(
        engine.session_id, engine.generation, projection.session_id, has_video=False,
    ))
    _deliver_controller_results(controller)
    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == CONTENT_CAMERA_PIP_SCENE_ID
    assert controller.applied_scene(BusId.MEDIA_WINDOWS) == CAMERA_SCENE_ID
    assert engine.preparation_content_source_kinds[-1] is ContentSourceKind.IDLE


def test_return_scene_override_changes_only_the_chosen_output_after_media_ends(request) -> None:
    bus_id = BusId.VIRTUAL_CAMERA
    projection = _Projection()
    _documents, _runtime, controller = _runtime_controller(
        request,
        _Engine(),
        projection,
        request_ids=(),
    )
    other_bus = BusId.VIRTUAL_CAMERA if bus_id is BusId.MEDIA_WINDOWS else BusId.MEDIA_WINDOWS
    other_before = controller.runtime.state.output(other_bus)
    projection.set_type("video")
    controller._set_applied_scenes(((bus_id, CONTENT_SCENE_ID),))
    assert controller.return_scene_override_available(bus_id)

    before_desired, before_applied = controller.desired_scenes, controller.applied_scenes
    controller.set_return_scene(bus_id, CONTENT_CAMERA_PIP_SCENE_ID)
    assert controller.desired_scenes == before_desired
    assert controller.applied_scenes == before_applied

    assert controller.desired_scene(bus_id) == CONTENT_SCENE_ID
    assert controller.runtime.state.output(bus_id).base_scene_id == CONTENT_CAMERA_PIP_SCENE_ID

    projection.set_type("idle")

    assert controller.desired_scene(bus_id) == (CONTENT_CAMERA_PIP_SCENE_ID)
    assert controller.runtime.state.output(other_bus) == other_before
    assert controller.desired_scene(other_bus) == CAMERA_SCENE_ID


@pytest.mark.parametrize("bus_id", [BusId.MEDIA_WINDOWS, BusId.VIRTUAL_CAMERA])
@pytest.mark.parametrize("scene_id", [CAMERA_SCENE_ID, NO_SIGNAL_SCENE_ID, CONTENT_CAMERA_PIP_SCENE_ID])
def test_select_scene_during_media_returns_only_from_content_scenes(
    request,
    bus_id: BusId, scene_id: str,
) -> None:
    projection = _Projection()
    _documents, runtime, controller = _runtime_controller(request, _Engine(), projection, request_ids=())
    controller.select_scene(bus_id, CONTENT_CAMERA_PIP_SCENE_ID)
    projection.set_type("image")
    assert controller.desired_scene(bus_id) == CONTENT_SCENE_ID
    state_before = runtime.state

    controller.select_scene(bus_id, scene_id)

    assert controller.desired_scene(bus_id) == scene_id
    other_bus = BusId.VIRTUAL_CAMERA if bus_id is BusId.MEDIA_WINDOWS else BusId.MEDIA_WINDOWS
    assert controller.desired_scene(other_bus) == CONTENT_SCENE_ID
    has_content = scene_id == CONTENT_CAMERA_PIP_SCENE_ID
    if has_content:
        assert runtime.state is state_before
    else:
        assert runtime.state.output(bus_id).base_scene_id == scene_id
    projection.set_type("idle")
    assert controller.desired_scene(bus_id) == (
        CONTENT_CAMERA_PIP_SCENE_ID if has_content else scene_id
    )
    projection.set_type("image")
    assert controller.desired_scene(bus_id) == CONTENT_SCENE_ID


@pytest.mark.parametrize("bus_id", [BusId.MEDIA_WINDOWS, BusId.VIRTUAL_CAMERA])
def test_session_routing_reaches_engine_and_right_override_preserves_live_scene(request, bus_id: BusId) -> None:
    projection = _Projection()
    engine = _Engine()
    _documents, runtime, controller = _runtime_controller(request, engine, projection, request_ids=())
    controller.start_engine()
    projection.set_type("video")
    _deliver_controller_results(controller)
    other_bus = BusId.VIRTUAL_CAMERA if bus_id is BusId.MEDIA_WINDOWS else BusId.MEDIA_WINDOWS
    other_before = runtime.state.output(other_bus)

    controller.select_scene(bus_id, NO_SIGNAL_SCENE_ID)
    _deliver_controller_results(controller)
    assert controller.applied_scene(bus_id) == NO_SIGNAL_SCENE_ID
    assert controller.applied_scene(other_bus) == CONTENT_SCENE_ID
    assert not controller.return_scene_override_available(bus_id)
    with pytest.raises(SceneValidationError):
        controller.set_return_scene(bus_id, CONTENT_CAMERA_PIP_SCENE_ID)
    controller.select_scene(bus_id, CONTENT_CAMERA_PIP_SCENE_ID)
    controller.set_return_scene(bus_id, CONTENT_CAMERA_PIP_SCENE_ID)
    _deliver_controller_results(controller)
    assert controller.applied_scene(bus_id) == CONTENT_CAMERA_PIP_SCENE_ID
    assert runtime.state.output(other_bus) == other_before
    controller.select_scene(bus_id, CAMERA_SCENE_ID)
    _deliver_controller_results(controller)
    assert controller.applied_scene(bus_id) == CAMERA_SCENE_ID
    controller.select_scene(bus_id, CONTENT_SCENE_ID)
    _deliver_controller_results(controller)
    projection.set_type("idle")
    assert controller.applied_scene(bus_id) == CONTENT_CAMERA_PIP_SCENE_ID
    projection.set_type("video")
    _deliver_controller_results(controller)
    assert controller.applied_scene(bus_id) == CONTENT_SCENE_ID


def test_session_selection_survives_playback_updates_but_expires_with_presentation(request) -> None:
    from solin.core.projection.application import ProjectionSession

    projection = ProjectionSession()
    _documents, _runtime, controller = _runtime_controller(request, _Engine(), projection, request_ids=())
    projection.set_state({"type": "video", "path": "first.mp4"})
    controller.select_scene(BusId.MEDIA_WINDOWS, NO_SIGNAL_SCENE_ID)
    session = projection.presentation_session_id
    projection.update_state(position=20, paused=True)
    assert projection.presentation_session_id == session
    assert controller.desired_scene(BusId.MEDIA_WINDOWS) == NO_SIGNAL_SCENE_ID
    projection.set_state({"type": "video", "path": "second.mp4"})
    assert controller.desired_scene(BusId.MEDIA_WINDOWS) == CONTENT_SCENE_ID


@pytest.mark.parametrize("bus_id", [BusId.MEDIA_WINDOWS, BusId.VIRTUAL_CAMERA])
@pytest.mark.parametrize("operation", ["select", "return", "disable", "resume"])
def test_failed_session_runtime_write_preserves_live_selection_and_return(
    request,
    monkeypatch: pytest.MonkeyPatch, bus_id: BusId, operation: str,
) -> None:
    class _FailingStore:
        def save(self, _state, *, expected_revision=None) -> None:
            raise OSError("Runtime save failed")

    projection = _Projection()
    _documents, runtime, controller = _runtime_controller(request, _Engine(), projection, request_ids=())
    controller.select_scene(bus_id, CONTENT_CAMERA_PIP_SCENE_ID)
    projection.set_type("video")
    controller.select_scene(
        bus_id, CONTENT_CAMERA_PIP_SCENE_ID if operation == "return" else NO_SIGNAL_SCENE_ID,
    )
    before_state, before_desired = runtime.state, controller.desired_scenes
    monkeypatch.setattr(runtime, "_store", _FailingStore())
    with pytest.raises(OSError, match="Runtime save failed"):
        if operation == "select":
            controller.select_scene(bus_id, CAMERA_SCENE_ID)
        elif operation == "return":
            controller.set_return_scene(bus_id, CAMERA_SCENE_ID)
        elif operation == "disable":
            controller.set_program_automatic(False)
        else:
            controller.set_program_automatic(True)
    assert runtime.state is before_state
    assert controller.desired_scenes == before_desired
    monkeypatch.setattr(runtime, "_store", None)
    # A later selection exercises the restored transient return target.
    controller.select_scene(bus_id, CONTENT_SCENE_ID)
    projection.set_type("idle")
    assert controller.desired_scene(bus_id) == CONTENT_CAMERA_PIP_SCENE_ID


@pytest.mark.parametrize("bus_id", [BusId.MEDIA_WINDOWS, BusId.VIRTUAL_CAMERA])
def test_disabling_automation_pins_each_output_to_its_current_session_scene(request, bus_id: BusId) -> None:
    projection = _Projection()
    _documents, runtime, controller = _runtime_controller(request, _Engine(), projection, request_ids=())
    projection.set_type("video")
    controller.select_scene(bus_id, NO_SIGNAL_SCENE_ID)
    before_desired = controller.desired_scenes
    controller.set_program_automatic(False)
    assert controller.desired_scenes == before_desired
    assert all(output.mode is OutputMode.MANUAL for output in runtime.state.outputs)
    projection.set_type("idle")
    assert controller.desired_scenes == before_desired


@pytest.mark.parametrize("bus_id", [BusId.MEDIA_WINDOWS, BusId.VIRTUAL_CAMERA])
@pytest.mark.parametrize(("visible", "opacity", "has_content"), [
    (True, 1.0, True), (False, 1.0, False), (True, 0.0, False),
])
def test_conditional_return_follows_visible_nested_media(
    request,
    bus_id: BusId, visible: bool, opacity: float, has_content: bool,
) -> None:
    projection = _Projection()
    documents, _runtime, controller = _runtime_controller(request, _Engine(), projection, request_ids=())
    documents.create_source(SourceDefinition(
        id="nested-source", name="Nested media", kind=SourceKind.SCENE_REFERENCE,
        configuration=SceneReferenceConfig(target_scene_id=CONTENT_CAMERA_PIP_SCENE_ID),
    ))
    documents.create_scene("Nested media", scene_id="nested-media")
    documents.add_layer("nested-media", SceneLayer(
        id="nested-layer", name="Nested media", source_id="nested-source",
        visible=visible, opacity=opacity,
    ))
    projection.set_type("video")
    controller.select_scene(bus_id, "nested-media")
    assert controller.desired_scene(bus_id) == "nested-media"
    assert controller.return_scene_override_available(bus_id) is has_content
    projection.set_type("idle")
    assert controller.desired_scene(bus_id) == (CAMERA_SCENE_ID if has_content else "nested-media")


@pytest.mark.parametrize("bus_id", [BusId.MEDIA_WINDOWS, BusId.VIRTUAL_CAMERA])
def test_selection_restores_auto_during_media_and_preserves_previously_pinned_return(request, bus_id: BusId) -> None:
    projection = _Projection()
    _documents, runtime, controller = _runtime_controller(request, _Engine(), projection, request_ids=())
    controller.take_scene(bus_id, CONTENT_CAMERA_PIP_SCENE_ID)
    projection.set_type("video")
    assert controller.desired_scene(bus_id) == CONTENT_CAMERA_PIP_SCENE_ID
    assert not controller.return_scene_override_available(bus_id)
    controller.select_scene(bus_id, NO_SIGNAL_SCENE_ID)
    assert runtime.state.output(bus_id).mode is OutputMode.AUTO
    assert controller.desired_scene(bus_id) == NO_SIGNAL_SCENE_ID
    assert not controller.return_scene_override_available(bus_id)
    controller.select_scene(bus_id, CONTENT_SCENE_ID)
    assert runtime.state.output(bus_id).base_scene_id == CONTENT_CAMERA_PIP_SCENE_ID
    controller.set_return_scene(bus_id, CAMERA_SCENE_ID)
    projection.set_type("idle")
    assert controller.desired_scene(bus_id) == CAMERA_SCENE_ID
    projection.set_type("video")
    assert controller.desired_scene(bus_id) == CONTENT_SCENE_ID


def test_removed_session_scene_and_return_fall_back_without_invalid_references(request) -> None:
    projection = _Projection()
    documents, _runtime, controller = _runtime_controller(request, _Engine(), projection, request_ids=())
    documents.create_scene("Return", scene_id="return")
    documents.create_scene("Temporary", scene_id="temporary")
    controller.select_scene(BusId.MEDIA_WINDOWS, "return")
    projection.set_type("video")
    controller.select_scene(BusId.MEDIA_WINDOWS, "temporary")
    documents.delete_scene("temporary")
    assert controller.desired_scene(BusId.MEDIA_WINDOWS) == CONTENT_SCENE_ID
    documents.delete_scene("return")
    controller.select_scene(BusId.MEDIA_WINDOWS, NO_SIGNAL_SCENE_ID)
    controller.set_program_automatic(True)
    projection.set_type("idle")
    assert controller.desired_scene(BusId.MEDIA_WINDOWS) == documents.document.scenes[0].id


@pytest.mark.parametrize("stop_before_resuming", [False, True])
def test_automation_off_on_preserves_independent_return_bases(request, stop_before_resuming: bool) -> None:
    projection = _Projection()
    _documents, _runtime, controller = _runtime_controller(request, _Engine(), projection, request_ids=())
    controller.select_scene(BusId.MEDIA_WINDOWS, CONTENT_CAMERA_PIP_SCENE_ID)
    controller.select_scene(BusId.VIRTUAL_CAMERA, NO_SIGNAL_SCENE_ID)
    projection.set_type("video")
    controller.set_program_automatic(False)
    if stop_before_resuming:
        projection.set_type("idle")
    controller.set_program_automatic(True)
    projection.set_type("idle")
    assert controller.desired_scene(BusId.MEDIA_WINDOWS) == CONTENT_CAMERA_PIP_SCENE_ID
    assert controller.desired_scene(BusId.VIRTUAL_CAMERA) == NO_SIGNAL_SCENE_ID


def test_auto_media_does_not_return_after_operator_selects_a_scene_without_content(request) -> None:
    bus_id = BusId.VIRTUAL_CAMERA
    projection = _Projection()
    _documents, _runtime, controller = _runtime_controller(
        request,
        _Engine(),
        projection,
        request_ids=(),
    )
    other_bus = BusId.VIRTUAL_CAMERA if bus_id is BusId.MEDIA_WINDOWS else BusId.MEDIA_WINDOWS
    other_before = controller.runtime.state.output(other_bus)
    projection.set_type("image")

    controller.select_scene(bus_id, NO_SIGNAL_SCENE_ID)

    assert not controller.return_scene_override_available(bus_id)
    with pytest.raises(SceneValidationError, match="only change during automatic media"):
        controller.set_return_scene(bus_id, CAMERA_SCENE_ID)

    projection.set_type("idle")

    assert controller.desired_scene(bus_id) == NO_SIGNAL_SCENE_ID
    assert controller.runtime.state.output(other_bus) == other_before
    assert controller.desired_scene(other_bus) == CAMERA_SCENE_ID


def test_auto_media_returns_after_operator_selects_another_content_scene(request) -> None:
    bus_id = BusId.VIRTUAL_CAMERA
    projection = _Projection()
    _documents, runtime, controller = _runtime_controller(
        request,
        _Engine(),
        projection,
        request_ids=(),
    )
    other_bus = BusId.VIRTUAL_CAMERA if bus_id is BusId.MEDIA_WINDOWS else BusId.MEDIA_WINDOWS
    other_before = controller.runtime.state.output(other_bus)
    projection.set_type("image")
    return_base_before = runtime.state.output(bus_id).base_scene_id

    controller.select_scene(bus_id, CONTENT_CAMERA_PIP_SCENE_ID)

    assert controller.desired_scene(bus_id) == CONTENT_CAMERA_PIP_SCENE_ID
    assert controller.runtime.state.output(bus_id).mode is OutputMode.AUTO
    assert runtime.state.output(bus_id).base_scene_id == return_base_before
    controller._set_applied_scenes(((bus_id, CONTENT_CAMERA_PIP_SCENE_ID),))
    assert controller.return_scene_override_available(bus_id)
    controller.set_return_scene(bus_id, NO_SIGNAL_SCENE_ID)
    assert controller.desired_scene(bus_id) == CONTENT_CAMERA_PIP_SCENE_ID
    assert controller.runtime.state.output(bus_id).base_scene_id == NO_SIGNAL_SCENE_ID

    controller.select_scene(bus_id, CAMERA_SCENE_ID)
    assert not controller.return_scene_override_available(bus_id)
    controller.select_scene(bus_id, CONTENT_CAMERA_PIP_SCENE_ID)
    assert controller.runtime.state.output(bus_id).mode is OutputMode.AUTO
    assert controller.runtime.state.output(bus_id).base_scene_id == NO_SIGNAL_SCENE_ID

    projection.set_type("idle")

    assert controller.desired_scene(bus_id) == NO_SIGNAL_SCENE_ID
    assert controller.runtime.state.output(other_bus) == other_before
    assert controller.desired_scene(other_bus) == CAMERA_SCENE_ID


def test_selecting_a_content_scene_resumes_a_suspended_media_session(request) -> None:
    bus_id = BusId.VIRTUAL_CAMERA
    projection = _Projection()
    _documents, runtime, controller = _runtime_controller(
        request,
        _Engine(),
        projection,
        request_ids=(),
    )
    other_bus = BusId.VIRTUAL_CAMERA if bus_id is BusId.MEDIA_WINDOWS else BusId.MEDIA_WINDOWS
    other_before = controller.runtime.state.output(other_bus)
    projection.set_type("image")
    return_base_before = runtime.state.output(bus_id).base_scene_id
    controller.select_scene(bus_id, NO_SIGNAL_SCENE_ID)
    assert not controller.return_scene_override_available(bus_id)
    assert controller.desired_scene(bus_id) == NO_SIGNAL_SCENE_ID
    assert runtime.state.output(bus_id).base_scene_id == NO_SIGNAL_SCENE_ID

    controller.select_scene(bus_id, CONTENT_CAMERA_PIP_SCENE_ID)

    assert controller.desired_scene(bus_id) == CONTENT_CAMERA_PIP_SCENE_ID
    assert controller.runtime.state.output(bus_id).mode is OutputMode.AUTO
    assert runtime.state.output(bus_id).base_scene_id == return_base_before

    projection.set_type("idle")

    assert controller.desired_scene(bus_id) == CAMERA_SCENE_ID
    assert controller.runtime.state.output(other_bus) == other_before
    assert controller.desired_scene(other_bus) == CAMERA_SCENE_ID


def test_selecting_the_live_automatic_media_scene_is_a_noop(request) -> None:
    bus_id = BusId.VIRTUAL_CAMERA
    projection = _Projection()
    _documents, runtime, controller = _runtime_controller(
        request,
        _Engine(),
        projection,
        request_ids=(),
    )
    other_bus = BusId.VIRTUAL_CAMERA if bus_id is BusId.MEDIA_WINDOWS else BusId.MEDIA_WINDOWS
    other_before = controller.runtime.state.output(other_bus)
    projection.set_type("image")
    controller._set_applied_scenes(((bus_id, CONTENT_SCENE_ID),))
    before = runtime.state

    after = controller.select_scene(bus_id, CONTENT_SCENE_ID)

    assert after is before
    assert controller.runtime.state.output(bus_id).mode is OutputMode.AUTO
    assert controller.return_scene_override_available(bus_id)
    assert controller.runtime.state.output(other_bus) == other_before
    assert controller.desired_scene(other_bus) == CONTENT_SCENE_ID


def test_selecting_media_again_resumes_a_suspended_automatic_media_session(request) -> None:
    bus_id = BusId.VIRTUAL_CAMERA
    projection = _Projection()
    _documents, _runtime, controller = _runtime_controller(
        request,
        _Engine(),
        projection,
        request_ids=(),
    )
    other_bus = BusId.VIRTUAL_CAMERA if bus_id is BusId.MEDIA_WINDOWS else BusId.MEDIA_WINDOWS
    other_before = controller.runtime.state.output(other_bus)
    projection.set_type("video")
    controller.select_scene(bus_id, CAMERA_SCENE_ID)
    assert not controller.return_scene_override_available(bus_id)
    assert controller.desired_scene(bus_id) == CAMERA_SCENE_ID

    controller.select_scene(bus_id, CONTENT_SCENE_ID)

    assert controller.runtime.state.output(bus_id).mode is OutputMode.AUTO
    assert controller.desired_scene(bus_id) == CONTENT_SCENE_ID
    assert controller.runtime.state.output(other_bus) == other_before
    assert controller.desired_scene(other_bus) == CONTENT_SCENE_ID


def test_enabling_automation_reconciles_when_runtime_state_is_unchanged(request) -> None:
    projection = _Projection()
    _documents, _runtime, controller = _runtime_controller(
        request,
        _Engine(),
        projection,
        request_ids=(),
    )
    projection.set_type("image")
    controller.select_scene(BusId.VIRTUAL_CAMERA, CAMERA_SCENE_ID)
    assert not controller.return_scene_override_available(BusId.VIRTUAL_CAMERA)

    before = controller.runtime.state
    after = controller.set_program_automatic(True)
    assert after is before

    assert controller.runtime.state.output(BusId.VIRTUAL_CAMERA).mode is OutputMode.AUTO
    assert controller.desired_scene(BusId.VIRTUAL_CAMERA) == CONTENT_SCENE_ID

    projection.set_type("idle")

    assert controller.desired_scene(BusId.VIRTUAL_CAMERA) == CAMERA_SCENE_ID


def test_reenabling_program_automation_restores_the_session_return_base(request) -> None:
    projection = _Projection()
    _documents, _runtime, controller = _runtime_controller(
        request,
        _Engine(),
        projection,
        request_ids=(),
    )
    projection.set_type("image")
    controller.select_scene(BusId.VIRTUAL_CAMERA, NO_SIGNAL_SCENE_ID)
    assert not controller.return_scene_override_available(BusId.VIRTUAL_CAMERA)

    controller.set_program_automatic(True)

    assert controller.runtime.state.output(BusId.VIRTUAL_CAMERA).mode is OutputMode.AUTO
    assert controller.desired_scene(BusId.VIRTUAL_CAMERA) == CONTENT_SCENE_ID

    projection.set_type("idle")

    assert controller.desired_scene(BusId.VIRTUAL_CAMERA) == CAMERA_SCENE_ID


def test_disabling_automation_preserves_the_latest_desired_scene_during_take(request) -> None:
    projection = _Projection()
    _documents, runtime, controller = _runtime_controller(
        request,
        _Engine(),
        projection,
        request_ids=(),
    )
    projection.set_type("image")
    controller._set_applied_scenes(((BusId.VIRTUAL_CAMERA, CONTENT_SCENE_ID),))
    controller.select_scene(BusId.VIRTUAL_CAMERA, CAMERA_SCENE_ID)
    assert controller.desired_scene(BusId.VIRTUAL_CAMERA) == CAMERA_SCENE_ID
    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == CONTENT_SCENE_ID

    controller.set_program_automatic(False)

    program = runtime.state.output(BusId.VIRTUAL_CAMERA)
    assert program.mode is OutputMode.MANUAL
    assert program.base_scene_id == CAMERA_SCENE_ID
    assert controller.desired_scene(BusId.VIRTUAL_CAMERA) == CAMERA_SCENE_ID


@pytest.mark.parametrize("bus_id", DELIVERY_BUSES)
def test_media_base_is_preserved_when_resuming_automation(request, bus_id) -> None:
    projection = _Projection()
    _documents, runtime, controller = _runtime_controller(
        request, _Engine(), projection, request_ids=(),
    )
    controller.select_scene(bus_id, CONTENT_SCENE_ID)
    projection.set_type("image")
    controller.set_program_automatic(False)
    controller.set_program_automatic(True)
    projection.set_type("idle")
    assert runtime.state.output(bus_id).base_scene_id == CONTENT_SCENE_ID
    assert controller.desired_scene(bus_id) == CONTENT_SCENE_ID


def test_transition_policy_changes_do_not_rehydrate_and_preview_always_cuts(request) -> None:
    engine = _Engine()
    documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        _Projection(),
        request_ids=(
            "hydrate",
            "prepare-media",
            "take-media",
            "prepare-program",
            "take-program",
        ),
    )
    controller.start_engine()
    hydrated_revision = engine.snapshots[0][1].document.revision

    documents.set_program_transition(
        TransitionSpec(TransitionKind.FADE_TO_BLACK, 600)
    )
    documents.set_scene_transition_override(
        CONTENT_SCENE_ID,
        TransitionSpec(TransitionKind.DISSOLVE, 450),
    )

    assert len(engine.snapshots) == 1
    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == CAMERA_SCENE_ID

    controller.select_scene(BusId.VIRTUAL_CAMERA, CONTENT_SCENE_ID)

    prepared = {
        bus_id: transition
        for _, bus_id, scene_id, _sequence, transition in engine.preparations
        if scene_id == CONTENT_SCENE_ID
    }
    assert prepared[BusId.EDITOR] == TransitionSpec(TransitionKind.CUT, 0)
    assert prepared[BusId.VIRTUAL_CAMERA] == TransitionSpec(
        TransitionKind.DISSOLVE,
        450,
    )
    assert engine.takes[-1][1].document_revision == hydrated_revision
    assert len(engine.snapshots) == 1


def test_policy_only_revision_uses_hydrated_revision_for_auxiliary_commands(request) -> None:
    engine = _Engine()
    documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        _Projection(),
        request_ids=("hydrate", "output", "render", "preview-geometry"),
    )
    errors: list[str] = []
    controller.engine_error.connect(errors.append)
    controller.start_engine()
    hydrated_revision = engine.snapshots[0][1].document.revision

    documents.set_program_transition(
        TransitionSpec(TransitionKind.FADE_TO_BLACK, 600)
    )
    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, True)
    scene = documents.document.scene(CAMERA_SCENE_ID)
    controller.preview_layer_geometry(scene.id, scene.layers[0])

    assert len(engine.snapshots) == 1
    assert engine.preview_geometries[-1][4] == hydrated_revision
    assert errors == []


def test_transition_fallback_is_reported_without_marking_engine_failed(request) -> None:
    class _FallbackEngine(_Engine):
        def prepare_scene(
            self,
            bus_id: BusId,
            scene_id: str,
            *,
            transition: TransitionSpec,
            document_revision: int,
            request_id: str,
            sequence: int,
            deadline_ms: int,
            content_media_epoch: int | None = None,
            content_source_kind: ContentSourceKind = ContentSourceKind.FRAMES,
        ) -> Future[ScenePreparation]:
            prepared = super().prepare_scene(
                bus_id,
                scene_id,
                transition=transition,
                document_revision=document_revision,
                request_id=request_id,
                sequence=sequence,
                deadline_ms=deadline_ms,
                content_media_epoch=content_media_epoch,
                content_source_kind=content_source_kind,
            ).result()
            if bus_id is BusId.VIRTUAL_CAMERA:
                prepared = replace(
                    prepared,
                    transition=TransitionSpec(TransitionKind.CUT, 0),
                    fallback_applied=True,
                    fallback_reason="transition_pipeline_unavailable",
                )
            return _completed(prepared)

    engine = _FallbackEngine()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        _Projection(),
        request_ids=(
            "hydrate",
            "prepare-media",
            "take-media",
            "prepare-program",
            "take-program",
        ),
    )
    fallbacks: list[str] = []
    controller.transition_fallback.connect(fallbacks.append)
    controller.start_engine()

    controller.select_scene(BusId.VIRTUAL_CAMERA, CONTENT_SCENE_ID)

    assert fallbacks == [
        "The selected transition is unavailable. The scene was cut instead."
    ]
    assert controller.last_engine_error_code == ""
    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == CONTENT_SCENE_ID


def test_auto_switch_resolves_transition_for_each_destination_scene(request) -> None:
    projection = _Projection()
    engine = _Engine()
    documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        projection,
        request_ids=(
            "hydrate", "initial-window-replay",
            "prepare-content-preview",
            "take-content-preview",
            "prepare-content-program",
            "take-content-program",
            "attach-window",
            "prepare-default-preview",
            "take-default-preview",
            "prepare-default-program",
            "take-default-program",
        ),
    )
    documents.set_scene_transition_override(
        CONTENT_SCENE_ID,
        TransitionSpec(TransitionKind.FADE_TO_BLACK, 700),
    )
    controller.start_engine()

    projection.set_type("image")
    target = OutputWindowTarget(
        bus_id=BusId.MEDIA_WINDOWS,
        target_id="automatic-media-window",
        screen_id="primary",
        native_handle=123,
        x=0,
        y=0,
        width=1280,
        height=720,
        device_pixel_ratio=1.0,
    )
    controller.set_window_targets((target,))
    projection.set_type("idle")

    program_transitions = [
        (scene_id, transition)
        for _, bus_id, scene_id, _sequence, transition in engine.preparations
        if bus_id is BusId.VIRTUAL_CAMERA
    ]
    preview_transitions = [
        transition
        for _, bus_id, _scene_id, _sequence, transition in engine.preparations
        if bus_id is BusId.EDITOR
    ]
    assert program_transitions == [
        (CONTENT_SCENE_ID, TransitionSpec(TransitionKind.FADE_TO_BLACK, 700)),
        (CAMERA_SCENE_ID, TransitionSpec(TransitionKind.DISSOLVE, 350)),
    ]
    # Window targets preserve the editor's scene route and instant-cut policy.
    assert preview_transitions == [
        TransitionSpec(TransitionKind.CUT, 0),
        TransitionSpec(TransitionKind.CUT, 0),
    ]
    # program, projection and editor each prepare per reconcile
    assert engine.preparation_content_media_epochs == [1, 1, 1, None, None, None]
    assert len(engine.snapshots) == 1
    assert [targets for _request_id, targets in engine.window_target_updates] == [(), (target,)]


@pytest.mark.parametrize("completion", ["already_completed", "gui_thread", "worker_thread"])
@pytest.mark.parametrize("paused", [False, True])
def test_native_preparation_delivery_does_not_take_before_open_media(
    request, monkeypatch, completion: str, paused: bool,
) -> None:
    from solin.core.projection.application import ProjectionSession

    projection = ProjectionSession()
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request, engine, projection, request_ids=(),
    )
    controller.start_engine()
    events = []
    take = engine.take_prepared
    prepare = engine.prepare_scene
    completions = []

    def prepare_native(*args, **kwargs):
        result = prepare(*args, **kwargs)
        if completion == "already_completed" or completions:
            return result
        pending = Future()
        completions.append((pending, result.result()))
        return pending

    def take_after_open(preparation, **kwargs):
        assert QThread.isMainThread()
        events.append(("take", preparation.bus_id))
        return take(preparation, **kwargs)

    monkeypatch.setattr(engine, "take_prepared", take_after_open)
    monkeypatch.setattr(engine, "prepare_scene", prepare_native)

    # The production caller commits the identity before enqueueing open_media.
    projection.set_state({"type": "video", "is_audio": False, "paused": paused})
    assert len(engine.preparations) == 1
    assert events == []
    if completion != "already_completed":
        future, result = completions[0]
        if completion == "gui_thread":
            future.set_result(result)
        else:
            worker = Thread(target=future.set_result, args=(result,))
            worker.start()
            worker.join(timeout=5)
            assert not worker.is_alive()
        assert events == []
    events.append(("open_media", projection.presentation_session_id))

    _deliver_controller_results(controller)

    assert events == [
        ("open_media", projection.presentation_session_id),
        ("take", BusId.VIRTUAL_CAMERA),
        ("take", BusId.MEDIA_WINDOWS),
        ("take", BusId.EDITOR),
    ]
    assert controller._pending == {}


@pytest.mark.parametrize("next_type", ["video", "image", "idle"])
def test_queued_native_preparation_cannot_take_a_replacement_presentation(
    request, next_type: str,
) -> None:
    from solin.core.projection.application import ProjectionSession

    projection = ProjectionSession()
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request, engine, projection, request_ids=(),
    )
    controller.start_engine()
    errors = []
    controller.engine_error.connect(errors.append)
    projection.set_state({"type": "video", "is_audio": False})
    obsolete_request_id = engine.preparations[0][0]

    # Both callers enqueue their media before returning control to Qt. Delivery
    # of the first completed Prepare must still check the newest visual identity.
    projection.set_state({"type": next_type})
    assert engine.takes == []
    assert len(engine.preparations) == 1
    _deliver_controller_results(controller)

    assert engine.cancelled == [obsolete_request_id]
    assert all(prepared.request_id != obsolete_request_id for _, prepared in engine.takes)
    if next_type == "idle":
        assert engine.takes == []
        assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == CAMERA_SCENE_ID
    else:
        expected_kind = (
            ContentSourceKind.NATIVE_MEDIA if next_type == "video" else ContentSourceKind.FRAMES
        )
        assert len(engine.takes) == 3
        assert engine.preparation_content_media_epochs[1:] == [
            projection.presentation_session_id,
        ] * 3
        assert engine.preparation_content_source_kinds[1:] == [expected_kind] * 3
    assert controller._pending == {}
    assert errors == []


@pytest.mark.parametrize("restart", [False, True])
def test_queued_native_preparation_is_retired_when_the_engine_stops(
    request, restart: bool,
) -> None:
    from solin.core.projection.application import ProjectionSession

    projection = ProjectionSession()
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request, engine, projection, request_ids=(),
    )
    controller.start_engine()
    projection.set_state({"type": "video", "is_audio": False})
    obsolete_request_id = engine.preparations[0][0]
    controller.stop_engine()
    if restart:
        engine.generation = "engine-generation-2"
        controller.start_engine()

    _deliver_controller_results(controller)

    assert obsolete_request_id in engine.cancelled
    assert all(prepared.request_id != obsolete_request_id for _, prepared in engine.takes)
    if restart:
        assert len(engine.takes) == 3
        assert all(
            prepared.process_generation == engine.generation for _, prepared in engine.takes
        )
    else:
        assert engine.takes == []
        assert controller.applied_scenes == ()
    assert controller._pending == {}


@pytest.mark.parametrize("state_type", ["video", "image", "timer", "browser", "ndi"])
def test_auto_switch_identifies_the_content_producer_and_presentation(
    request,
    state_type: str,
) -> None:
    projection = _Projection()
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        projection,
        request_ids=(),
    )
    controller.start_engine()

    # Projection publishes its identity before starting the video decoder or
    # submitting the first app-owned frame. The video decoder is in the sidecar;
    # it cannot produce a frame in the app's ingress channel.
    projection.set_type(state_type)
    _deliver_controller_results(controller)

    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == CONTENT_SCENE_ID
    assert controller.applied_scene(BusId.MEDIA_WINDOWS) == CONTENT_SCENE_ID
    assert len(engine.preparations) == 3
    assert engine.preparation_content_media_epochs == [projection.session_id] * 3
    expected_kind = (
        ContentSourceKind.NATIVE_MEDIA if state_type == "video" else ContentSourceKind.FRAMES
    )
    assert engine.preparation_content_source_kinds == [expected_kind] * 3


@pytest.mark.parametrize("previous_type", ["video", "image", "timer", "browser", "ndi"])
@pytest.mark.parametrize("next_type", ["video", "image", "timer", "browser", "ndi"])
def test_new_content_takes_the_current_presentation_when_the_scene_is_unchanged(
    request, previous_type: str, next_type: str,
) -> None:
    projection = _Projection()
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request, engine, projection, request_ids=(),
    )
    controller.start_engine()
    projection.set_type(previous_type)
    _deliver_controller_results(controller)
    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == CONTENT_SCENE_ID
    engine.preparations.clear()
    engine.preparation_content_media_epochs.clear()
    engine.preparation_content_source_kinds.clear()
    engine.takes.clear()

    projection.set_type(next_type)
    _deliver_controller_results(controller)

    assert len(engine.preparations) == 3
    assert all(scene_id == CONTENT_SCENE_ID for _, _, scene_id, _, _ in engine.preparations)
    assert engine.preparation_content_media_epochs == [projection.session_id] * 3
    expected_kind = (
        ContentSourceKind.NATIVE_MEDIA if next_type == "video" else ContentSourceKind.FRAMES
    )
    assert engine.preparation_content_source_kinds == [expected_kind] * 3
    assert [prepared.bus_id for _, prepared in engine.takes] == [
        BusId.VIRTUAL_CAMERA, BusId.MEDIA_WINDOWS, BusId.EDITOR,
    ]
    assert controller._take_reconciliation_required == set()
    assert len(engine.snapshots) == 1


@pytest.mark.parametrize("previous_type", ["video", "image", "timer"])
@pytest.mark.parametrize("next_type", ["image", "video"])
def test_new_content_during_hydration_commits_the_presentation_after_the_snapshot(
    request, previous_type: str, next_type: str,
) -> None:
    projection = _Projection()
    projection.set_type(previous_type)
    engine = _PendingGeometryEngine(defer_hydration=True)
    _documents, _runtime, controller = _runtime_controller(
        request, engine, projection, request_ids=(),
    )
    controller.start_engine()
    assert controller.applied_scenes == ()
    projection.set_type(next_type)  # same Content scene, but a new presentation
    assert engine.preparations == []
    engine.finish_hydration(0)
    _deliver_controller_results(controller)

    assert engine.preparation_content_media_epochs == [projection.session_id] * 3
    expected_kind = (
        ContentSourceKind.NATIVE_MEDIA if next_type == "video" else ContentSourceKind.FRAMES
    )
    assert engine.preparation_content_source_kinds == [expected_kind] * 3
    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == CONTENT_SCENE_ID
    assert controller._take_reconciliation_required == set()
    assert controller._pending_content_presentation_epoch is None


@pytest.mark.parametrize("state_type", ["image", "timer", "video", "browser"])
def test_closing_content_clears_canonical_presentation_when_outputs_are_already_elsewhere(
    request, state_type,
) -> None:
    projection = _Projection()
    engine = _Engine()
    _documents, runtime, controller = _runtime_controller(request, engine, projection, request_ids=())
    controller.start_engine()
    projection.set_type(state_type)
    _deliver_controller_results(controller)
    for bus in DELIVERY_BUSES:
        runtime.take_scene(bus, CAMERA_SCENE_ID)
    _deliver_controller_results(controller)
    assert all(scene == CAMERA_SCENE_ID for _, scene in controller.applied_scenes)
    prepared_before = len(engine.preparations)

    projection.set_type("idle")
    _deliver_controller_results(controller)

    assert len(engine.preparations) == prepared_before
    assert engine.cleared_content_epochs == [projection.session_id]
    controller._reconcile_desired(prepare=True)
    assert engine.cleared_content_epochs == [projection.session_id]


@pytest.mark.parametrize("failure", ["rejected", "exception"])
def test_failed_content_clear_is_not_remembered_as_accepted(request, monkeypatch, failure) -> None:
    projection = _Projection()
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(request, engine, projection, request_ids=())
    controller.start_engine()
    projection.set_type("image")
    _deliver_controller_results(controller)
    pending: Future[SceneEngineAck] = Future()
    calls = []

    def clear(epoch, **arguments):
        calls.append((epoch, arguments))
        return pending

    monkeypatch.setattr(engine, "set_content_presentation", clear)
    projection.set_type("idle")
    controller._reconcile_desired(prepare=True)
    assert len(calls) == 1  # an in-flight publication is never duplicated
    _, arguments = calls[0]
    if failure == "exception":
        pending.set_exception(RuntimeError("publication failed"))
    else:
        pending.set_result(replace(engine._ack(
            arguments["request_id"], arguments["sequence"], arguments["document_revision"],
        ), applied=False, error_code="source_unavailable"))
    _deliver_controller_results(controller)
    monkeypatch.setattr(engine, "set_content_presentation", _Engine.set_content_presentation.__get__(engine))
    controller._reconcile_desired(prepare=True)
    _deliver_controller_results(controller)
    assert engine.cleared_content_epochs == [projection.session_id]


def test_engine_recovery_republishes_empty_content_and_ignores_previous_generation_ack(
    request, monkeypatch,
) -> None:
    projection = _Projection()
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(request, engine, projection, request_ids=())
    controller.start_engine()
    projection.set_type("image")
    _deliver_controller_results(controller)
    requests = []

    def clear(epoch, **arguments):
        future: Future[SceneEngineAck] = Future()
        ack = engine._ack(arguments["request_id"], arguments["sequence"], arguments["document_revision"])
        requests.append((epoch, future, ack))
        return future

    monkeypatch.setattr(engine, "set_content_presentation", clear)
    projection.set_type("idle")
    assert len(requests) == 1
    engine.emit_health(SceneEngineStatus.DEGRADED)
    _deliver_controller_results(controller)
    engine.generation = "engine-generation-2"
    engine.emit_health(SceneEngineStatus.READY)
    _deliver_controller_results(controller)
    assert len(requests) == 2
    last_publication = controller._canonical_content_sent
    requests[0][1].set_result(requests[0][2])
    _deliver_controller_results(controller)
    assert controller._canonical_content_sent == last_publication
    requests[1][1].set_result(requests[1][2])
    _deliver_controller_results(controller)
    controller._reconcile_desired(prepare=True)
    assert len(requests) == 2  # the current process accepted the publication


def test_superseded_clear_ack_cannot_mark_a_new_presentation_empty(request, monkeypatch) -> None:
    projection = _Projection()
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(request, engine, projection, request_ids=())
    controller.start_engine()
    projection.set_type("image")
    _deliver_controller_results(controller)
    pending: Future[SceneEngineAck] = Future()
    arguments = {}

    def clear(_epoch, **options):
        arguments.update(options)
        return pending

    monkeypatch.setattr(engine, "set_content_presentation", clear)
    projection.set_type("idle")
    projection.set_type("image")
    pending.set_result(engine._ack(
        arguments["request_id"], arguments["sequence"], arguments["document_revision"],
    ))
    _deliver_controller_results(controller)
    publication = controller._canonical_content_sent
    assert publication is not None
    assert publication.epoch == projection.session_id and publication.source_kind is ContentSourceKind.FRAMES
    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == CONTENT_SCENE_ID


@pytest.mark.parametrize("state_type", ["image", "timer", "video"])
@pytest.mark.parametrize("idle_media_path", ["", "idle.png"])
def test_return_to_idle_commits_current_epoch_on_pinned_content_routes(
    request, state_type: str, idle_media_path: str,
) -> None:
    projection = _Projection()
    projection.idle_media_path = idle_media_path
    engine = _Engine()
    _documents, runtime, controller = _runtime_controller(
        request, engine, projection, request_ids=(),
    )
    controller.start_engine()
    projection.set_type(state_type)
    _deliver_controller_results(controller)
    runtime.take_scene(BusId.VIRTUAL_CAMERA, CONTENT_SCENE_ID)
    runtime.take_scene(BusId.MEDIA_WINDOWS, CONTENT_SCENE_ID)
    engine.preparations.clear()
    engine.preparation_content_media_epochs.clear()

    projection.set_type("idle")

    assert [bus for _, bus, _, _, _ in engine.preparations] == [
        BusId.VIRTUAL_CAMERA, BusId.MEDIA_WINDOWS, BusId.EDITOR,
    ]
    assert engine.preparation_content_media_epochs == [projection.session_id] * 3
    assert controller._pending_content_presentation_epoch is None
    assert controller._take_reconciliation_required == set()


def test_timer_return_to_custom_content_base_prepares_idle_pixels(request) -> None:
    document = _document()
    content = next(scene for scene in document.scenes if scene.id == CONTENT_SCENE_ID)
    custom_idle = replace(content, id="custom-idle", name="Custom idle")
    document = replace(
        document,
        scenes=document.scenes + (custom_idle,),
    )
    projection = _Projection()
    projection.idle_media_path = "idle.png"
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request, engine, projection, request_ids=(), document=document,
    )
    controller.select_scene(BusId.VIRTUAL_CAMERA, custom_idle.id)
    controller.select_scene(BusId.MEDIA_WINDOWS, custom_idle.id)
    controller.start_engine()
    projection.set_type("timer")
    engine.preparations.clear()
    engine.preparation_content_media_epochs.clear()

    projection.set_type("idle")

    assert len(engine.preparations) == 3
    assert all(scene == custom_idle.id for _, _, scene, _, _ in engine.preparations)
    assert engine.preparation_content_media_epochs == [projection.session_id] * 3


@pytest.mark.parametrize("state", [
    {"type": "image", "path": "image.png"},
    {"type": "timer", "remaining": 60},
    {"type": "video", "is_audio": False, "title": "Clip"},
])
def test_content_updates_within_an_epoch_do_not_take_again(request, state) -> None:
    from solin.core.projection.application import ProjectionSession

    projection = ProjectionSession()
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request, engine, projection, request_ids=(),
    )
    controller.start_engine()
    projection.set_state(state)
    _deliver_controller_results(controller)
    epoch = projection.presentation_session_id
    preparations = tuple(engine.preparations)
    takes = tuple(engine.takes)

    if state["type"] == "image":
        projection.update_image_transform((1.5, 0.1, 0.2), animate=True)
    elif state["type"] == "video":
        projection.update_state(title="Metadata title", position=10, paused=True)
    else:
        projection.update_state(remaining=59)

    assert projection.presentation_session_id == epoch
    assert tuple(engine.preparations) == preparations
    assert tuple(engine.takes) == takes


def test_representing_the_same_video_commits_a_new_visual_epoch(request) -> None:
    from solin.core.projection.application import ProjectionSession

    projection = ProjectionSession()
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request, engine, projection, request_ids=(),
    )
    controller.start_engine()
    video = {"type": "video", "is_audio": False, "title": "Clip", "paused": True}

    for _ in range(2):
        preparation_count = len(engine.preparations)
        take_count = len(engine.takes)
        projection.set_state(video)
        _deliver_controller_results(controller)

        assert len(engine.preparations) == preparation_count + 3
        assert len(engine.takes) == take_count + 3
        assert engine.preparation_content_media_epochs[preparation_count:] == [
            projection.presentation_session_id,
        ] * 3
        assert engine.preparation_content_source_kinds[preparation_count:] == [
            ContentSourceKind.NATIVE_MEDIA,
        ] * 3
        assert controller._pending_content_presentation_epoch is None


def test_audio_over_idle_preserves_content_epoch_without_extra_takes(request) -> None:
    from solin.core.projection.application import ProjectionSession

    projection = ProjectionSession()
    projection.set_idle_media_path("idle.png")
    engine = _Engine()
    _documents, runtime, controller = _runtime_controller(
        request, engine, projection, request_ids=(),
    )
    runtime.take_scene(BusId.VIRTUAL_CAMERA, CONTENT_SCENE_ID)
    runtime.take_scene(BusId.MEDIA_WINDOWS, CONTENT_SCENE_ID)
    controller.start_engine()
    epoch = projection.presentation_session_id
    preparations = tuple(engine.preparations)
    takes = tuple(engine.takes)

    projection.set_state({"type": "video", "path": "audio.mp3", "is_audio": True})
    projection.update_state(position=10, paused=True)
    projection.reset_state()

    assert projection.presentation_session_id == epoch
    assert tuple(engine.preparations) == preparations
    assert tuple(engine.takes) == takes


@pytest.mark.parametrize("state_type", ["image", "video"])
def test_same_scene_epoch_remains_pending_until_each_content_bus_accepts_take(
    request, monkeypatch, state_type,
) -> None:
    projection = _Projection()
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request, engine, projection, request_ids=(),
    )
    controller.start_engine()
    projection.set_type(state_type)
    _deliver_controller_results(controller)
    take = engine.take_prepared
    acknowledgements = []

    def defer_take(*args, **kwargs):
        ack = take(*args, **kwargs).result()
        future = Future()
        acknowledgements.append((future, ack))
        return future

    monkeypatch.setattr(engine, "take_prepared", defer_take)
    projection.set_type(state_type)
    _deliver_controller_results(controller)
    epoch = projection.session_id

    for index, bus in enumerate((BusId.VIRTUAL_CAMERA, BusId.MEDIA_WINDOWS, BusId.EDITOR)):
        assert len(acknowledgements) == index + 1
        assert controller._pending_content_presentation_epoch == epoch
        assert bus in controller._take_reconciliation_required
        future, ack = acknowledgements[index]
        future.set_result(ack)
        _deliver_controller_results(controller)
        assert bus not in controller._take_reconciliation_required

    assert controller._pending_content_presentation_epoch is None
    assert controller._pending == {}


@pytest.mark.parametrize("completion", ["accepted", "rejected", "failed", "cancelled"])
@pytest.mark.parametrize("state_type", ["image", "video"])
def test_new_content_during_profile_hydration_waits_until_activation_finishes(
    scene_workspace_factory, request, tmp_path: Path, completion: str, state_type: str,
) -> None:
    workspace, collection = _real_workspace(scene_workspace_factory, tmp_path)
    projection = _Projection()
    engine = _PendingGeometryEngine(defer_hydration=True)
    controller = SceneRuntimeController(
        workspace, projection, engine=engine, session_id="test-session",
    )
    request.addfinalizer(controller.close)
    controller.start_engine()
    engine.finish_hydration(0)
    projection.set_type("image")
    baseline = len(engine.preparations)
    controller.activate_scene_profile(collection.id)

    projection.set_type(state_type)

    assert len(engine.preparations) == baseline
    assert controller._pending_content_presentation_epoch == projection.session_id
    if completion == "accepted":
        engine.finish_hydration(1)
    elif completion == "rejected":
        request_id, snapshot = engine.snapshots[1]
        engine.hydration_futures[1].set_result(replace(
            engine._ack(request_id, snapshot.sequence, snapshot.document.revision),
            applied=False, error_code="source_unavailable",
        ))
    elif completion == "failed":
        engine.hydration_futures[1].set_exception(
            SceneEngineCommandRejectedError("source_unavailable"),
        )
    else:
        engine.hydration_futures[1].cancel()

    _deliver_controller_results(controller)
    expected_snapshot = engine.snapshots[1 if completion == "accepted" else 0][1]
    assert controller.document.document_id == expected_snapshot.document.document_id
    assert len(engine.preparations) == baseline + 3
    assert engine.preparation_content_media_epochs[baseline:] == [projection.session_id] * 3
    expected_kind = (
        ContentSourceKind.NATIVE_MEDIA if state_type == "video" else ContentSourceKind.FRAMES
    )
    assert engine.preparation_content_source_kinds[baseline:] == [expected_kind] * 3
    assert all(
        prepared.document_revision == expected_snapshot.document.revision
        for _, prepared in engine.takes[baseline:]
    )
    assert controller._pending_content_presentation_epoch is None


def test_frame_egress_readiness_is_forwarded_without_marking_the_engine_failed(request) -> None:
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        _Projection(),
        request_ids=(),
    )
    observed = []
    errors = []
    controller.engine_event.connect(observed.append)
    controller.engine_error.connect(errors.append)
    controller.start_engine()
    observed.clear()
    event = FrameEgressReadyEvent("solin-program", 1, "frame-channel")
    assert engine.listener is not None

    engine.listener(event)

    assert observed == [event]
    assert errors == []
    assert controller.engine_ready
    assert controller.last_engine_error_code == ""


@pytest.mark.parametrize("completion", ["prepared", "rejected", "timed_out"])
@pytest.mark.parametrize("previous_type", ["video", "image"])
@pytest.mark.parametrize("next_type", ["image", "video"])
@pytest.mark.parametrize("stage", ["prepare", "take"])
def test_replaced_content_preparation_is_reconciled_for_the_latest_presentation(
    request,
    monkeypatch,
    completion: str,
    previous_type: str,
    next_type: str,
    stage: str,
) -> None:
    engine = _Engine()
    projection = _Projection()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        projection,
        request_ids=(),
    )
    controller.start_engine()
    method_name = "prepare_scene" if stage == "prepare" else "take_prepared"
    dispatch = getattr(engine, method_name)
    pending: Future = Future()
    obsolete: list[ScenePreparation] = []
    obsolete_results = []

    def defer_first_preparation(*args, **kwargs):
        result = dispatch(*args, **kwargs)
        if not obsolete:
            obsolete.append(result.result() if stage == "prepare" else args[0])
            obsolete_results.append(result.result())
            return pending
        return result

    monkeypatch.setattr(engine, method_name, defer_first_preparation)
    errors: list[str] = []
    controller.engine_error.connect(errors.append)
    projection.set_type(previous_type)
    _deliver_controller_results(controller)
    previous_epoch = projection.session_id
    projection.set_type(next_type)
    assert len(engine.preparations) == 1
    assert controller.desired_scene(BusId.VIRTUAL_CAMERA) == CONTENT_SCENE_ID

    if completion == "prepared":
        pending.set_result(obsolete_results[0])
    elif completion == "rejected":
        pending.set_exception(SceneEngineCommandRejectedError("source_unavailable"))
    else:
        pending.set_exception(SceneEngineRequestTimeoutError("obsolete preparation"))

    _deliver_controller_results(controller)
    # A new presentation can use the same scene. The previous preparation must
    # neither take that scene nor block its replacement with a stale failure.
    assert len(engine.preparations) == 4
    expected_cancelled = (
        [] if stage == "take" and completion == "prepared" else [obsolete[0].request_id]
    )
    assert engine.cancelled == expected_cancelled
    completed_takes = engine.takes if stage == "prepare" else engine.takes[1:]
    assert len(completed_takes) == 3
    assert all(prepared.request_id != obsolete[0].request_id for _, prepared in completed_takes)
    current_epoch = projection.session_id
    assert engine.preparation_content_media_epochs == [previous_epoch, *([current_epoch] * 3)]
    previous_kind = (
        ContentSourceKind.NATIVE_MEDIA if previous_type == "video" else ContentSourceKind.FRAMES
    )
    current_kind = (
        ContentSourceKind.NATIVE_MEDIA if next_type == "video" else ContentSourceKind.FRAMES
    )
    assert engine.preparation_content_source_kinds == [previous_kind, *([current_kind] * 3)]
    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == CONTENT_SCENE_ID
    assert errors == []


@pytest.mark.parametrize("ready_before_preparation", [False, True])
def test_native_take_waits_for_frame_readiness_without_starting_an_ipc_deadline(
    request, ready_before_preparation: bool,
) -> None:
    engine = _Engine()
    engine.video_ready = False
    projection = _Projection()
    _documents, _runtime, controller = _runtime_controller(request, engine, projection, request_ids=())
    controller.start_engine()
    projection.set_type("image")
    original_takes = len(engine.takes)
    projection.set_type("video")
    event = MediaPresentationReadyEvent(engine.session_id, engine.generation, projection.session_id, has_video=True)
    if ready_before_preparation:
        controller._consume_engine_event(event)
    _deliver_controller_results(controller)
    if not ready_before_preparation:
        assert len(engine.takes) == original_takes
        assert controller._waiting_native_take is not None
        assert controller._failed_takes == set()
        controller._consume_engine_event(event)
        _deliver_controller_results(controller)
    assert [prepared.bus_id for _, prepared in engine.takes[original_takes:]] == [
        BusId.VIRTUAL_CAMERA, BusId.MEDIA_WINDOWS, BusId.EDITOR,
    ]
    assert controller._pending == {} and controller._waiting_native_take is None
    # Repeated notification cannot re-run Take or its entry actions.
    controller._consume_engine_event(event)
    assert len(engine.takes) == original_takes + 3


@pytest.mark.parametrize("obsolete", ["session", "generation", "epoch"])
def test_native_readiness_ignores_an_unrelated_presentation(request, obsolete: str) -> None:
    engine = _Engine()
    engine.video_ready = False
    projection = _Projection()
    _documents, _runtime, controller = _runtime_controller(request, engine, projection, request_ids=())
    controller.start_engine()
    projection.set_type("video")
    _deliver_controller_results(controller)
    event = MediaPresentationReadyEvent(engine.session_id, engine.generation, projection.session_id, has_video=True)
    stale = replace(event, **{
        "session": {"session_id": "another-session"},
        "generation": {"process_generation": "another-generation"},
        "epoch": {"content_media_epoch": projection.session_id + 1},
    }[obsolete])
    controller._consume_engine_event(stale)
    assert engine.takes == [] and controller._waiting_native_take is not None
    controller._consume_engine_event(event)
    _deliver_controller_results(controller)
    assert len(engine.takes) == 3


@pytest.mark.parametrize("replacement", ["image", "idle", "video"])
def test_cancel_loading_video_does_not_take_its_late_ready_frame(request, replacement: str) -> None:
    engine = _Engine()
    engine.video_ready = False
    projection = _Projection()
    _documents, _runtime, controller = _runtime_controller(request, engine, projection, request_ids=())
    controller.start_engine()
    projection.set_type("video")
    _deliver_controller_results(controller)
    obsolete = engine.preparations[-1][0]
    event = MediaPresentationReadyEvent(engine.session_id, engine.generation, projection.session_id, has_video=True)
    projection.set_type(replacement)
    _deliver_controller_results(controller)
    controller._consume_engine_event(event)
    assert obsolete in engine.cancelled
    assert all(prepared.request_id != obsolete for _, prepared in engine.takes)
    if replacement == "video":
        assert controller._waiting_native_take is not None
        controller._consume_engine_event(replace(event, content_media_epoch=projection.session_id))
        _deliver_controller_results(controller)
    assert controller._pending == {} and controller._waiting_native_take is None


def test_loading_video_retires_pending_preparation_when_the_engine_restarts(request) -> None:
    engine = _Engine()
    engine.video_ready = False
    projection = _Projection()
    _documents, _runtime, controller = _runtime_controller(request, engine, projection, request_ids=())
    controller.start_engine()
    projection.set_type("video")
    _deliver_controller_results(controller)
    old_event = MediaPresentationReadyEvent(engine.session_id, engine.generation, projection.session_id, has_video=True)
    engine.emit_health(SceneEngineStatus.FAILED)
    assert controller._pending == {} and controller._waiting_native_take is None
    controller._consume_engine_event(old_event)
    assert engine.takes == []
    engine.generation = "generation-2"
    engine.emit_health(SceneEngineStatus.READY)
    _deliver_controller_results(controller)
    controller._consume_engine_event(old_event)
    assert engine.takes == []
    controller._consume_engine_event(replace(old_event, process_generation=engine.generation))
    _deliver_controller_results(controller)
    assert len(engine.takes) == 3
    assert all(prepared.process_generation == engine.generation for _, prepared in engine.takes)


def test_a_new_video_retries_a_failed_content_take_without_changing_the_scene(
    request,
    monkeypatch,
) -> None:
    engine = _Engine()
    projection = _Projection()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        projection,
        request_ids=(),
    )
    controller.start_engine()
    prepare = engine.prepare_scene
    failed = False

    def fail_first_content_prepare(*args, **kwargs):
        nonlocal failed
        result = prepare(*args, **kwargs)
        if not failed:
            failed = True
            return _failed(SceneEngineCommandRejectedError("source_unavailable"))
        return result

    monkeypatch.setattr(engine, "prepare_scene", fail_first_content_prepare)
    projection.set_type("video")
    _deliver_controller_results(controller)
    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == CAMERA_SCENE_ID
    assert controller.desired_scene(BusId.VIRTUAL_CAMERA) == CONTENT_SCENE_ID
    first_presentation_epoch = projection.session_id
    assert len(engine.preparations) == 3

    # Advancing a playlist can open another video without visiting idle or
    # changing the scene. A failure belongs to the old presentation only.
    projection.set_type("video")
    _deliver_controller_results(controller)

    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == CONTENT_SCENE_ID
    # The other buses accepted the first video; they must also commit its replacement.
    assert len(engine.preparations) == 6
    assert engine.preparation_content_media_epochs == [
        *([first_presentation_epoch] * 3), *([projection.session_id] * 3),
    ]
    assert engine.preparation_content_source_kinds == [ContentSourceKind.NATIVE_MEDIA] * 6


@pytest.mark.parametrize("completion", ["applied", "timed_out"])
def test_obsolete_video_take_is_reconciled_after_returning_to_idle(
    request,
    monkeypatch,
    completion: str,
) -> None:
    engine = _Engine()
    projection = _Projection()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        projection,
        request_ids=(),
    )
    controller.start_engine()
    take = engine.take_prepared
    pending: Future = Future()
    acknowledgements = []

    def defer_first_take(*args, **kwargs):
        result = take(*args, **kwargs)
        if not acknowledgements:
            acknowledgements.append(result.result())
            return pending
        return result

    monkeypatch.setattr(engine, "take_prepared", defer_first_take)
    projection.set_type("video")
    _deliver_controller_results(controller)
    projection.set_type("idle")
    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == CAMERA_SCENE_ID
    assert len(engine.takes) == 1

    if completion == "applied":
        pending.set_result(acknowledgements[0])
    else:
        pending.set_exception(SceneEngineRequestTimeoutError("obsolete take"))

    # The original command may already have changed the physical output. The
    # previously applied scene is not evidence that it is still on that scene.
    assert [prepared.scene_id for _, prepared in engine.takes] == [
        CONTENT_SCENE_ID,
        CAMERA_SCENE_ID,
    ]
    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == CAMERA_SCENE_ID
    assert controller._pending == {}


def test_applied_obsolete_video_take_remains_known_when_replacement_preparation_fails(
    request,
    monkeypatch,
) -> None:
    engine = _Engine()
    projection = _Projection()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        projection,
        request_ids=(),
    )
    controller.start_engine()
    take = engine.take_prepared
    prepare = engine.prepare_scene
    pending: Future = Future()
    acknowledgements = []

    def defer_first_take(*args, **kwargs):
        result = take(*args, **kwargs)
        if not acknowledgements:
            acknowledgements.append(result.result())
            return pending
        return result

    def fail_replacement_preparation(bus_id, *args, **kwargs):
        result = prepare(bus_id, *args, **kwargs)
        if bus_id is BusId.VIRTUAL_CAMERA and projection.state["type"] == "image":
            return _failed(SceneEngineCommandRejectedError("source_unavailable"))
        return result

    monkeypatch.setattr(engine, "take_prepared", defer_first_take)
    monkeypatch.setattr(engine, "prepare_scene", fail_replacement_preparation)
    projection.set_type("video")
    _deliver_controller_results(controller)
    projection.set_type("image")
    pending.set_result(acknowledgements[0])

    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == CONTENT_SCENE_ID
    assert (BusId.VIRTUAL_CAMERA, CONTENT_SCENE_ID) in controller._failed_takes
    assert controller._pending == {}
    attempts = len(engine.preparations)
    controller._reconcile_desired(prepare=True)
    assert len(engine.preparations) == attempts


def test_graph_hydration_preserves_readiness_for_a_replaced_video_take(
    request,
    monkeypatch,
) -> None:
    engine = _Engine()
    projection = _Projection()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        projection,
        request_ids=(),
    )
    controller.start_engine()
    take = engine.take_prepared
    pending: Future = Future()
    acknowledgements = []

    def defer_first_take(*args, **kwargs):
        result = take(*args, **kwargs)
        if not acknowledgements:
            acknowledgements.append(result.result())
            return pending
        return result

    monkeypatch.setattr(engine, "take_prepared", defer_first_take)
    projection.set_type("video")
    _deliver_controller_results(controller)
    projection.set_type("image")
    controller.set_program_egress(
        replace(
            _content_ingress_descriptor(generation=1),
            channel_id="program-egress",
            producer_kind=FrameProducerKind.NATIVE_COMPOSITOR,
        )
    )
    assert len(engine.snapshots) == 1

    pending.set_result(acknowledgements[0])

    # Hydration records the physical scene, but cannot establish that the new
    # image's app-owned frame is ready. Program still needs its current epoch.
    assert len(engine.snapshots) == 2
    assert dict(engine.snapshots[-1][1].active_scenes)[BusId.VIRTUAL_CAMERA] == CONTENT_SCENE_ID
    program_epochs = [
        epoch
        for preparation, epoch in zip(
            engine.preparations, engine.preparation_content_media_epochs, strict=True
        )
        if preparation[1] is BusId.VIRTUAL_CAMERA
    ]
    assert program_epochs == [1, projection.session_id]
    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == CONTENT_SCENE_ID
    assert controller._take_reconciliation_required == set()
    assert controller._pending == {}


@pytest.mark.parametrize(("fallback_scene", "video_ready", "expected_scene"), [
    pytest.param(NO_SIGNAL_SCENE_ID, False, NO_SIGNAL_SCENE_ID, id="without-content"),
    pytest.param(CONTENT_SCENE_ID, False, CAMERA_SCENE_ID, id="content-waiting"),
    pytest.param(CONTENT_SCENE_ID, True, CONTENT_SCENE_ID, id="content-ready"),
])
def test_hydration_preserves_live_program_when_closed_projection_scene_is_deleted(
    request, monkeypatch, fallback_scene, video_ready, expected_scene,
) -> None:
    document = _document()
    document = replace(
        document,
        scenes=(
            document.scene(CAMERA_SCENE_ID),
            *(scene for scene in document.scenes if scene.id != CAMERA_SCENE_ID),
        ),
    )
    engine, projection = _Engine(), _Projection()
    engine.video_ready = False
    documents, _, controller = _runtime_controller(request, engine, projection, request_ids=(), document=document)
    documents.set_program_media_scene(NO_SIGNAL_SCENE_ID)
    documents.create_scene("Closed projection", scene_id="closed-projection")
    controller.select_scene(BusId.MEDIA_WINDOWS, "closed-projection")
    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, True)
    controller.start_engine()

    prepare = engine.prepare_scene
    pending_projection = Future()

    def hold_closed_projection(bus_id, *args, **kwargs):
        if bus_id is BusId.MEDIA_WINDOWS:
            return pending_projection
        return prepare(bus_id, *args, **kwargs)

    monkeypatch.setattr(engine, "prepare_scene", hold_closed_projection)
    projection.set_type("video")
    engine.listener(MediaTrackSelectedEvent(engine.session_id, engine.generation, projection.session_id, True))
    _deliver_controller_results(controller)
    if fallback_scene != NO_SIGNAL_SCENE_ID:
        controller.select_scene(BusId.MEDIA_WINDOWS, fallback_scene)
    if video_ready:
        engine.listener(MediaPresentationReadyEvent(
            engine.session_id, engine.generation, projection.session_id, has_video=True,
        ))
    before = dict(controller.applied_scenes)
    assert before[BusId.MEDIA_WINDOWS] == "closed-projection"
    assert before[BusId.VIRTUAL_CAMERA] == NO_SIGNAL_SCENE_ID
    snapshot_count = len(engine.snapshots)
    take_count = len(engine.takes)

    controller.delete_scene("closed-projection")
    _deliver_controller_results(controller)

    assert len(engine.snapshots) == snapshot_count + 1
    snapshot = engine.snapshots[-1][1]
    assert dict(snapshot.output_enabled)[BusId.VIRTUAL_CAMERA]
    assert not dict(snapshot.render_enabled)[BusId.MEDIA_WINDOWS]
    assert dict(snapshot.active_scenes) == {**before, BusId.MEDIA_WINDOWS: expected_scene}
    assert all(take.bus_id is not BusId.VIRTUAL_CAMERA for _, take in engine.takes[take_count:])
    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == NO_SIGNAL_SCENE_ID


def test_hydration_replaces_a_deleted_editor_scene_with_program(request) -> None:
    engine = _Engine()
    documents, _, controller = _runtime_controller(request, engine, _Projection(), request_ids=())
    documents.create_scene("Editor selection", scene_id="editor-selection")
    controller.set_preview_scene("editor-selection")
    controller.start_engine()
    assert controller.applied_scene(BusId.EDITOR) == "editor-selection"

    controller.delete_scene("editor-selection")

    assert len(engine.snapshots) == 2
    assert dict(engine.snapshots[-1][1].active_scenes)[BusId.EDITOR] == CAMERA_SCENE_ID
    assert controller.applied_scene(BusId.EDITOR) == CAMERA_SCENE_ID


def test_runtime_coalesces_rapid_scene_selection_while_prepare_is_in_flight(request) -> None:
    class _PendingPrepareEngine(_Engine):
        def __init__(self) -> None:
            super().__init__()
            self.pending_preparations: list[Future[ScenePreparation]] = []

        def prepare_scene(
            self,
            bus_id: BusId,
            scene_id: str,
            *,
            transition: TransitionSpec,
            document_revision: int,
            request_id: str,
            sequence: int,
            deadline_ms: int,
            content_media_epoch: int | None = None,
            content_source_kind: ContentSourceKind = ContentSourceKind.FRAMES,
        ) -> Future[ScenePreparation]:
            assert deadline_ms > 0
            self.preparations.append((request_id, bus_id, scene_id, sequence, transition))
            self.preparation_content_media_epochs.append(content_media_epoch)
            self.preparation_content_source_kinds.append(content_source_kind)
            future: Future[ScenePreparation] = Future()
            self.pending_preparations.append(future)
            return future

        def complete_preparation(self, index: int) -> None:
            request_id, bus_id, scene_id, sequence, transition = self.preparations[index]
            self.pending_preparations[index].set_result(
                ScenePreparation(
                    request_id=request_id,
                    session_id=self.session_id,
                    process_generation=self.generation,
                    sequence=sequence,
                    document_revision=self.snapshots[-1][1].document.revision,
                    bus_id=bus_id,
                    scene_id=scene_id,
                    preparation_token=f"prepared-{sequence}",
                    transition=transition,
                )
            )

    engine = _PendingPrepareEngine()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        _Projection(),
        request_ids=tuple(f"request-{index}" for index in range(8)),
    )
    controller.start_engine()

    controller.set_preview_scene(CONTENT_SCENE_ID)
    controller.set_preview_scene(CONTENT_CAMERA_PIP_SCENE_ID)

    assert [item[2] for item in engine.preparations] == [CONTENT_SCENE_ID]
    engine.complete_preparation(0)

    assert engine.cancelled == [engine.preparations[0][0]]
    assert [item[2] for item in engine.preparations] == [
        CONTENT_SCENE_ID,
        CONTENT_CAMERA_PIP_SCENE_ID,
    ]
    assert engine.takes == []

    engine.complete_preparation(1)

    assert len(engine.takes) == 1
    assert engine.takes[0][1].scene_id == CONTENT_CAMERA_PIP_SCENE_ID
    assert controller.applied_scene(BusId.EDITOR) == CONTENT_CAMERA_PIP_SCENE_ID


def test_editor_preview_uses_its_own_channel_without_changing_program(request) -> None:
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        _Projection(),
        request_ids=("hydrate-preview",),
    )

    controller.set_preview_scene(CONTENT_SCENE_ID)
    controller.start_engine()

    assert controller.desired_scene(BusId.EDITOR) == CONTENT_SCENE_ID
    assert controller.desired_scene(BusId.VIRTUAL_CAMERA) == CAMERA_SCENE_ID
    snapshot = engine.snapshots[0][1]
    assert dict(snapshot.render_enabled)[BusId.EDITOR]
    assert not dict(snapshot.output_enabled)[BusId.MEDIA_WINDOWS]
    assert not controller.runtime.state.output(BusId.MEDIA_WINDOWS).enabled


def test_editor_preview_transport_is_idle_until_the_editor_requests_frames(request) -> None:
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        _Projection(),
        request_ids=(
            "hydrate", "initial-window-replay",
            "enable-preview-render",
            "preview-prepare",
            "preview-take",
            "disable-preview-render",
            "restore-media-prepare",
            "restore-media-take",
        ),
    )
    descriptor = _preview_egress_descriptor()
    controller.set_preview_egress(descriptor)
    controller.start_engine()

    assert engine.snapshots[0][1].preview_egress == descriptor
    assert not dict(engine.snapshots[0][1].render_enabled)[BusId.MEDIA_WINDOWS]

    controller.set_preview_scene(CONTENT_SCENE_ID)

    assert len(engine.snapshots) == 1
    assert engine.renders[-1] == (
        "enable-preview-render",
        BusId.EDITOR,
        True,
    )

    controller.set_preview_scene(None)

    assert len(engine.snapshots) == 1
    assert engine.renders[-1] == (
        "disable-preview-render",
        BusId.EDITOR,
        False,
    )


def test_preview_demand_is_published_when_the_media_scene_is_already_selected(request) -> None:
    projection = _Projection()
    projection.set_type("image")
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        projection,
        request_ids=(),
    )
    assert controller.desired_scene(BusId.EDITOR) == CONTENT_SCENE_ID
    changes: list[object] = []
    desired_changes: list[object] = []
    controller.preview_scene_changed.connect(changes.append)
    controller.desired_scenes_changed.connect(desired_changes.append)

    controller.set_preview_scene(CONTENT_SCENE_ID)

    assert changes == [CONTENT_SCENE_ID]
    assert desired_changes == []
    controller.set_preview_scene(None)
    assert changes == [CONTENT_SCENE_ID, None]
    assert desired_changes == []


def test_editor_preview_and_program_remain_independent_of_media_output_activation(request) -> None:
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        _Projection(),
        request_ids=(
            "initial-hydrate",
            "attach-media-window",
            "enable-preview-render",
            "preview-prepare",
            "preview-take",
        ),
    )
    controller.start_engine()
    controller.set_window_targets((OutputWindowTarget(
        bus_id=BusId.MEDIA_WINDOWS, target_id="media-window", screen_id="primary",
        native_handle=123, x=0, y=0, width=640, height=360, device_pixel_ratio=1.0,
    ),))

    assert any(bus is BusId.MEDIA_WINDOWS and enabled for _, bus, enabled in engine.renders)
    assert not controller.runtime.state.output(BusId.VIRTUAL_CAMERA).enabled
    assert not any(bus is BusId.VIRTUAL_CAMERA and enabled for _, bus, enabled in engine.renders)
    controller.set_preview_scene(CONTENT_SCENE_ID)

    assert controller.desired_scene(BusId.VIRTUAL_CAMERA) == CAMERA_SCENE_ID
    assert controller.desired_scene(BusId.EDITOR) == CONTENT_SCENE_ID
    assert controller.applied_scene(BusId.EDITOR) == CONTENT_SCENE_ID


@pytest.mark.parametrize("rejected", [False, True])
def test_applied_hydration_replays_window_targets_with_an_independent_ack(request, rejected):
    class PendingWindowEngine(_PendingGeometryEngine):
        def set_window_targets(self, *args, **kwargs):
            self.window_ack = super().set_window_targets(*args, **kwargs).result()
            self.window_future = Future()
            return self.window_future

    engine = PendingWindowEngine(defer_hydration=True)
    _, _, controller = _runtime_controller(request, engine, _Projection(), request_ids=())
    target = OutputWindowTarget(
        bus_id=BusId.MEDIA_WINDOWS, target_id="projection", screen_id="primary",
        native_handle=123, x=0, y=0, width=1280, height=720, device_pixel_ratio=1.0,
    )
    controller.set_window_targets((target,))
    controller.start_engine()
    errors = []
    controller.engine_error.connect(errors.append)
    assert engine.snapshots[0][1].window_targets == (target,)
    assert engine.window_target_updates == []

    engine.finish_hydration(0)

    assert not controller.hydration_in_progress
    assert controller.native_window_routing_ready
    assert controller.applied_scenes == engine.snapshots[0][1].active_scenes
    assert [targets for _, targets in engine.window_target_updates] == [(target,)]
    assert engine.window_ack.request_id != engine.snapshots[0][0]
    assert engine.window_ack.sequence > engine.snapshots[0][1].sequence
    assert errors == []
    engine.window_future.set_result(replace(
        engine.window_ack, applied=not rejected,
        error_code="window_targets_failed" if rejected else "",
    ))
    assert bool(errors) is rejected
    assert controller.last_engine_error_code == ("window_targets_failed" if rejected else "")
    assert controller.native_window_routing_ready
    assert controller.applied_scenes == engine.snapshots[0][1].active_scenes
    assert len(engine.snapshots) == len(engine.window_target_updates) == 1


@pytest.mark.parametrize("outcome", ["rejected", "error", "cancelled", "invalid_ack"])
def test_unapplied_hydration_does_not_replay_window_targets(request, outcome):
    engine = _PendingGeometryEngine(defer_hydration=True)
    _, _, controller = _runtime_controller(request, engine, _Projection(), request_ids=())
    controller.start_engine()
    request_id, snapshot = engine.snapshots[0]
    future = engine.hydration_futures[0]
    ack = engine._ack(request_id, snapshot.sequence, snapshot.document.revision)
    if outcome == "error":
        future.set_exception(SceneEngineRequestTimeoutError("timeout"))
    elif outcome == "cancelled":
        future.cancel()
    elif outcome == "invalid_ack":
        future.set_result(replace(ack, request_id="unrelated-request"))
    else:
        future.set_result(replace(ack, applied=False, error_code="hydrate_failed"))
    assert not controller.hydration_in_progress
    assert engine.window_target_updates == []


@pytest.mark.parametrize("outcome", [
    "retry_succeeds", "retry_fails", "superseded", "retry_superseded", "resize_rejected", "resize_recovers",
])
@pytest.mark.parametrize("bus_id", [WindowOutputBus.PREVIEW, BusId.MEDIA_WINDOWS])
def test_failed_window_binding_retries_once_and_reports_only_its_target(
    request, player_preview_target, outcome, bus_id,
) -> None:
    target = replace(player_preview_target, bus_id=bus_id)

    class PendingWindowEngine(_Engine):
        def __init__(self):
            super().__init__()
            self.replies = []

        def set_window_targets(self, targets, **kwargs):
            reply = super().set_window_targets(targets, **kwargs)
            if not any(item.target_id == target.target_id for item in targets):
                return reply
            pending = Future()
            self.replies.append((pending, reply.result()))
            return pending

    engine = PendingWindowEngine()
    _, _, controller = _runtime_controller(request, engine, _Projection(), request_ids=())
    failures = []
    controller.window_target_failed.connect(failures.append)
    controller.start_engine()
    projection = replace(player_preview_target, bus_id=BusId.MEDIA_WINDOWS, target_id="projection", native_handle=456)
    controller.set_window_targets((projection, target))
    attached_targets = engine.window_target_updates[-1][1]
    bound_target = next(item for item in attached_targets if item.target_id == target.target_id)

    resize = outcome.startswith("resize_")

    def reject(ack):
        return replace(ack, applied=False, error_code="window_targets_failed", failed_target_ids=(target.target_id,),
                       unbound_target_ids=() if resize else (target.target_id,))

    first, ack = engine.replies[0]
    if outcome == "superseded":
        controller.set_window_targets((projection,))
        update_count = len(engine.window_target_updates)
        first.set_result(reject(ack))
        assert len(engine.replies) == 1
        assert len(engine.window_target_updates) == update_count
        assert engine.window_target_updates[-1][1] == (projection,)
        assert failures == []
        return
    first.set_result(reject(ack))
    assert failures == []
    assert [targets for _, targets in engine.window_target_updates[-2:]] == [attached_targets] * 2
    retry, ack = engine.replies[1]
    if outcome == "retry_superseded":
        replacement = replace(target, native_handle=789)
        controller.set_window_targets((projection, replacement))
        update_count = len(engine.window_target_updates)
        assert [item.native_handle for item in engine.window_target_updates[-1][1]] == [
            projection.native_handle, replacement.native_handle,
        ]
        retry.set_result(reject(ack))
        assert len(engine.window_target_updates) == update_count
        assert failures == [] and controller.last_engine_error_code == ""
        return
    retry_succeeds = outcome in {"retry_succeeds", "resize_recovers"}
    retry.set_result(ack if retry_succeeds else reject(ack))
    assert len(engine.replies) == 2
    assert failures == ([] if retry_succeeds or resize else [bound_target])


@pytest.mark.parametrize("bus_id", [WindowOutputBus.PREVIEW, BusId.MEDIA_WINDOWS])
def test_window_disconnect_reports_only_the_active_surface(request, player_preview_target, bus_id):
    engine = _Engine()
    _, _, controller = _runtime_controller(request, engine, _Projection(), request_ids=())
    losses = []
    controller.window_target_failed.connect(losses.append)
    controller.start_engine()
    target = replace(player_preview_target, bus_id=bus_id, native_handle=0,
                     surface_endpoint="org.pylibobs.surfaces.current")
    controller.set_window_targets((target,))
    bound = engine.window_target_updates[-1][1][0]
    event = WindowTargetLostEvent(engine.session_id, engine.generation, bound.target_id,
                                  bound.surface_endpoint, bound.surface_binding_id)

    assert engine.listener is not None
    engine.listener(replace(event, surface_endpoint="org.pylibobs.surfaces.retired"))
    engine.listener(replace(event, process_generation="retired-generation"))
    engine.listener(event)
    _deliver_controller_results(controller)

    assert losses == [bound]


def test_delayed_loss_cannot_disconnect_a_rebound_surface(request, player_preview_target):
    engine = _Engine()
    _, _, controller = _runtime_controller(request, engine, _Projection(), request_ids=())
    losses = []
    controller.window_target_failed.connect(losses.append)
    controller.start_engine()
    target = replace(player_preview_target, native_handle=0, surface_endpoint="org.pylibobs.surfaces.reused")
    controller.set_window_targets((target,))
    first = engine.window_target_updates[-1][1][0]
    stale = WindowTargetLostEvent(engine.session_id, engine.generation, first.target_id,
                                  first.surface_endpoint, first.surface_binding_id)
    controller.set_window_targets(())
    controller.set_window_targets((target,))
    rebound = engine.window_target_updates[-1][1][0]
    assert rebound.surface_binding_id > first.surface_binding_id
    controller.set_window_targets((replace(target, width=800),))
    resized = engine.window_target_updates[-1][1][0]
    assert resized.surface_binding_id == rebound.surface_binding_id

    assert engine.listener is not None
    engine.listener(stale)
    _deliver_controller_results(controller)

    assert losses == []
    engine.listener(replace(stale, surface_binding_id=rebound.surface_binding_id))
    _deliver_controller_results(controller)
    assert losses == [resized]


def test_editor_window_disconnect_respects_the_current_registration(request, player_preview_target):
    engine = _Engine()
    _, _, controller = _runtime_controller(request, engine, _Projection(), request_ids=())
    failures = []
    controller.window_target_failed.connect(failures.append)
    controller.start_engine()
    editor = replace(player_preview_target, bus_id=BusId.MEDIA_WINDOWS, target_id="editor-preview",
                     scene_id=CAMERA_SCENE_ID, native_handle=0,
                     surface_endpoint="org.pylibobs.surfaces.editor")
    controller.set_window_targets((player_preview_target,))
    controller.set_editor_preview_target(editor)
    first = engine.window_target_updates[-1][1][-1]
    controller.set_editor_preview_target(None)
    controller.set_editor_preview_target(editor)
    controller.set_editor_preview_target(replace(editor, width=980))
    current = engine.window_target_updates[-1][1][-1]

    assert engine.listener is not None
    event = WindowTargetLostEvent(engine.session_id, engine.generation, editor.target_id,
                                  editor.surface_endpoint, first.surface_binding_id)
    engine.listener(event)
    _deliver_controller_results(controller)
    assert failures == []
    engine.listener(replace(event, surface_binding_id=current.surface_binding_id))
    _deliver_controller_results(controller)
    assert failures == [current]
    assert current.surface_binding_id > first.surface_binding_id


def test_hydration_replays_latest_targets_once_after_coalesced_snapshot_and_restart(request):
    engine = _PendingGeometryEngine(defer_hydration=True)
    _, _, controller = _runtime_controller(request, engine, _Projection(), request_ids=())
    target = OutputWindowTarget(
        bus_id=BusId.MEDIA_WINDOWS, target_id="projection", screen_id="primary",
        native_handle=123, x=0, y=0, width=1280, height=720, device_pixel_ratio=1.0,
    )
    controller.set_window_targets((target,))
    controller.start_engine()
    latest = replace(target, width=1920)
    controller.set_window_targets((latest,))
    engine.finish_hydration(0)
    assert len(engine.snapshots) == 2
    assert engine.window_target_updates == []
    engine.finish_hydration(1)
    assert [targets for _, targets in engine.window_target_updates] == [(latest,)]
    engine.emit_health(SceneEngineStatus.FAILED)
    engine.generation = "restarted-generation"
    engine.emit_health(SceneEngineStatus.READY)
    assert len(engine.snapshots) == 3
    engine.finish_hydration(2)
    assert [targets for _, targets in engine.window_target_updates] == [(latest,), (latest,)]
    assert controller.native_window_routing_ready


def test_native_window_target_updates_without_rehydrating_the_scene_graph(request) -> None:
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        _Projection(),
        request_ids=(
            "initial-hydrate",
            "attach-window",
            "clear-window",
        ),
    )
    target = OutputWindowTarget(
        bus_id=BusId.MEDIA_WINDOWS,
        target_id="projection-preview",
        screen_id="primary",
        native_handle=123,
        x=0,
        y=0,
        width=1280,
        height=720,
        device_pixel_ratio=1.0,
    )
    controller.start_engine()

    controller.set_window_targets((target,))

    assert len(engine.snapshots) == 1
    assert engine.window_target_updates[-1][1] == (target,)
    assert controller.desired_scene(BusId.EDITOR) == CAMERA_SCENE_ID
    # a projection window means the projection output now has to render
    assert engine.renders[-1][1:] == (BusId.MEDIA_WINDOWS, True)

    controller.set_window_targets(())

    assert len(engine.snapshots) == 1
    assert engine.window_target_updates[-1][1] == ()
    assert controller.desired_scene(BusId.EDITOR) == CAMERA_SCENE_ID
    assert engine.renders[-1][1:] == (BusId.MEDIA_WINDOWS, False)


def test_editor_preview_target_merges_with_projection_window_targets(request) -> None:
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        _Projection(),
        request_ids=("initial-hydrate", "attach-window", "attach-editor", "clear-editor"),
    )
    projection = OutputWindowTarget(
        bus_id=BusId.MEDIA_WINDOWS, target_id="projection-preview", screen_id="primary",
        native_handle=123, x=0, y=0, width=1280, height=720, device_pixel_ratio=1.0)
    editor = OutputWindowTarget(
        bus_id=BusId.MEDIA_WINDOWS, target_id="editor-preview", screen_id="primary",
        native_handle=456, x=0, y=0, width=640, height=360, device_pixel_ratio=1.0,
        scene_id=CAMERA_SCENE_ID)
    controller.start_engine()
    controller.set_window_targets((projection,))
    assert engine.window_target_updates[-1][1] == (projection,)

    controller.set_editor_preview_target(editor)
    # dispatched together — the editor preview target does not replace projection's
    assert engine.window_target_updates[-1][1] == (projection, editor)

    controller.set_editor_preview_target(None)
    assert engine.window_target_updates[-1][1] == (projection,)


def test_content_ingress_demand_follows_visible_routes_and_scene_sources(request) -> None:
    projection = _Projection()
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        projection,
        request_ids=(),
    )
    changes: list[bool] = []
    controller.content_ingress_demand_changed.connect(changes.append)
    assert not controller.content_ingress_required

    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, True)
    assert not controller.content_ingress_required

    projection.set_type("video")
    assert controller.content_ingress_required

    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, False)
    assert not controller.content_ingress_required

    target = OutputWindowTarget(
        bus_id=BusId.MEDIA_WINDOWS,
        target_id="raw-media-window",
        screen_id="primary",
        native_handle=123,
        x=0,
        y=0,
        width=1280,
        height=720,
        device_pixel_ratio=1.0,
    )
    controller.set_window_targets((target,))
    assert controller.content_ingress_required
    controller.set_window_targets(())
    assert not controller.content_ingress_required
    assert changes == [True, False, True, False]


@pytest.fixture
def player_preview_target() -> OutputWindowTarget:
    return OutputWindowTarget(
        bus_id=WindowOutputBus.PREVIEW, target_id="operator-preview", screen_id="primary",
        native_handle=123, x=0, y=0, width=640, height=360, device_pixel_ratio=1.0,
    )


@pytest.mark.parametrize("cocoa", [False, True], ids=["direct", "cocoa"])
def test_preview_failure_follows_the_current_opening_across_media_changes(request, player_preview_target, cocoa):
    projection, engine = _Projection(), _Engine()
    _, _, controller = _runtime_controller(request, engine, projection, request_ids=())
    notices = []
    controller.media_preview_unavailable.connect(lambda: notices.append(True))
    controller.start_engine()
    if cocoa:
        player_preview_target = replace(
            player_preview_target, native_handle=0, surface_endpoint="org.pylibobs.surfaces.player",
        )
    controller.set_window_targets((player_preview_target,))
    opening = engine.window_target_updates[-1][1][0]
    projection.set_type("video")
    event = MediaPreviewUnavailableEvent(engine.session_id, engine.generation, opening.surface_binding_id)

    assert engine.listener is not None
    projection.set_type("video")
    resized = replace(player_preview_target, width=800)
    controller.set_window_targets((resized,))
    engine.listener(event)
    _deliver_controller_results(controller)
    assert notices == [True]

    notices.clear()
    controller.set_window_targets(())
    controller.set_window_targets((resized,))
    reopened = engine.window_target_updates[-1][1][0]
    assert reopened.surface_binding_id != opening.surface_binding_id
    engine.listener(event)
    _deliver_controller_results(controller)
    assert notices == []
    engine.listener(replace(event, surface_binding_id=reopened.surface_binding_id))
    _deliver_controller_results(controller)
    assert notices == [True]


@pytest.mark.parametrize("content_type", ["browser", "timer"])
def test_player_preview_publishes_frames_with_delivery_scenes_pinned_to_camera(
    request, player_preview_target, content_type,
) -> None:
    projection, engine = _Projection(), _Engine()
    _, runtime, controller = _runtime_controller(request, engine, projection, request_ids=())
    runtime.set_program_automatic(False, scene_ids=dict.fromkeys(DELIVERY_BUSES, CAMERA_SCENE_ID))
    controller.set_content_ingress(_content_ingress_descriptor(generation=1))
    controller.start_engine()
    changes: list[bool] = []
    controller.content_ingress_demand_changed.connect(changes.append)
    projection.set_type(content_type)
    assert not controller.content_ingress_required
    assert engine.offscreen_frame_epochs == []

    controller.set_window_targets((player_preview_target,))
    _deliver_controller_results(controller)
    assert controller.content_ingress_required
    (bound_preview,) = engine.window_target_updates[-1][1]
    assert bound_preview.surface_binding_id > 0
    assert replace(bound_preview, surface_binding_id=0) == player_preview_target
    assert engine.offscreen_frame_epochs == [projection.session_id]
    assert all(controller.applied_scene(bus_id) == CAMERA_SCENE_ID for bus_id in DELIVERY_BUSES)
    assert not engine.preparations and not engine.renders and not engine.outputs

    controller.set_window_targets((replace(player_preview_target, visible=False),))
    projection.set_type(content_type)
    _deliver_controller_results(controller)
    assert changes == [True, False]
    assert engine.offscreen_frame_epochs == [projection.session_id - 1]


@pytest.mark.parametrize("preview_already_visible", [False, True])
def test_player_preview_publishes_timer_while_camera_only_take_waits_for_ptz(
    request, monkeypatch, player_preview_target, preview_already_visible,
) -> None:
    projection, engine, ptz = _Projection(), _Engine(), _PtzExecutor()
    _, runtime, controller = _runtime_controller(
        request, engine, projection, request_ids=(), ptz=ptz,
        document=_document_with_ptz_action(PtzTimeoutPolicy.KEEP_CURRENT, scene_id=CAMERA_SCENE_ID),
    )
    runtime.set_program_automatic(False, scene_ids=dict.fromkeys(DELIVERY_BUSES, NO_SIGNAL_SCENE_ID))
    controller.set_content_ingress(_content_ingress_descriptor(generation=1))
    controller.start_engine()
    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, True)

    prepare_result: Future[ScenePreparation] = Future()
    prepared: list[ScenePreparation] = []
    if preview_already_visible:
        controller.set_window_targets((player_preview_target,))
        projection.set_type("timer")
        _deliver_controller_results(controller)
        prepare = engine.prepare_scene

        def hold_prepare(*args, **kwargs):
            prepared.append(prepare(*args, **kwargs).result())
            return prepare_result

        monkeypatch.setattr(engine, "prepare_scene", hold_prepare)
    controller.take_scene(BusId.VIRTUAL_CAMERA, CAMERA_SCENE_ID)
    projection.set_type("timer")
    if preview_already_visible:
        assert not ptz.futures
        assert engine.offscreen_frame_epochs == [projection.session_id - 1]
        prepare_result.set_result(prepared[0])
        monkeypatch.setattr(engine, "prepare_scene", prepare)
    else:
        controller.set_window_targets((player_preview_target,))
    _deliver_controller_results(controller)

    assert len(ptz.futures) == 1 and not ptz.futures[0].done()
    assert controller.content_ingress_required
    assert engine.offscreen_frame_epochs[-1:] == [projection.session_id]
    assert engine.takes == []
    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == NO_SIGNAL_SCENE_ID

    ptz.futures[0].set_result(_ptz_result(PtzRecallStatus.SUCCEEDED))
    _deliver_controller_results(controller)
    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == CAMERA_SCENE_ID
    assert engine.offscreen_frame_epochs.count(projection.session_id) == 1


@pytest.mark.parametrize("content_in", ["origin", "destination"])
def test_player_preview_leaves_content_publication_order_to_a_take_waiting_for_ptz(
    request, player_preview_target, content_in,
) -> None:
    origin, destination = (CONTENT_SCENE_ID, CAMERA_SCENE_ID) if content_in == "origin" else (
        CAMERA_SCENE_ID, CONTENT_SCENE_ID,
    )
    projection, engine, ptz = _Projection(), _Engine(), _PtzExecutor()
    _, runtime, controller = _runtime_controller(
        request, engine, projection, request_ids=(), ptz=ptz,
        document=_document_with_ptz_action(PtzTimeoutPolicy.KEEP_CURRENT, scene_id=destination),
    )
    runtime.set_program_automatic(False, scene_ids={
        BusId.VIRTUAL_CAMERA: origin, BusId.MEDIA_WINDOWS: CAMERA_SCENE_ID,
    })
    controller.set_content_ingress(_content_ingress_descriptor(generation=1))
    controller.start_engine()
    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, True)
    projection.set_type("browser")
    controller.take_scene(BusId.VIRTUAL_CAMERA, destination)
    assert len(ptz.futures) == 1 and not ptz.futures[0].done()
    if content_in == "origin":
        projection.set_type("browser")
    controller.set_window_targets((player_preview_target,))
    _deliver_controller_results(controller)

    assert engine.offscreen_frame_epochs == []
    assert not any(take.scene_id == destination for _, take in engine.takes)
    ptz.futures[0].set_result(_ptz_result(PtzRecallStatus.SUCCEEDED))
    _deliver_controller_results(controller)
    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == destination
    assert engine.offscreen_frame_epochs == ([projection.session_id] if content_in == "origin" else [])


def test_player_preview_preserves_live_projection_origin_during_an_unrelated_ptz_wait(
    request, player_preview_target,
) -> None:
    projection, engine, ptz = _Projection(), _Engine(), _PtzExecutor()
    _, runtime, controller = _runtime_controller(
        request, engine, projection, request_ids=(), ptz=ptz,
        document=_document_with_ptz_action(PtzTimeoutPolicy.KEEP_CURRENT, scene_id=CAMERA_SCENE_ID),
    )
    runtime.set_program_automatic(False, scene_ids={
        BusId.VIRTUAL_CAMERA: NO_SIGNAL_SCENE_ID, BusId.MEDIA_WINDOWS: CONTENT_SCENE_ID,
    })
    media_window = replace(
        player_preview_target, bus_id=BusId.MEDIA_WINDOWS, target_id="projection", native_handle=456,
    )
    controller.set_window_targets((media_window,))
    controller.set_content_ingress(_content_ingress_descriptor(generation=1))
    controller.start_engine()
    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, True)
    projection.set_type("browser")
    take_count = len(engine.takes)

    controller.take_scene(BusId.VIRTUAL_CAMERA, CAMERA_SCENE_ID)
    assert len(ptz.futures) == 1 and not ptz.futures[0].done()
    projection.set_type("timer")
    controller.set_window_targets((media_window, player_preview_target))
    _deliver_controller_results(controller)

    assert engine.offscreen_frame_epochs == []
    assert len(engine.takes) == take_count
    ptz.futures[0].set_result(_ptz_result(PtzRecallStatus.SUCCEEDED))
    _deliver_controller_results(controller)
    assert any(take.bus_id is BusId.MEDIA_WINDOWS for _, take in engine.takes[take_count:])
    assert engine.offscreen_frame_epochs == []


def test_player_preview_publishes_only_the_current_ready_video_when_visible(
    request, player_preview_target,
) -> None:
    projection, engine = _Projection(), _Engine()
    _, runtime, controller = _runtime_controller(request, engine, projection, request_ids=())
    runtime.set_program_automatic(False, scene_ids=dict.fromkeys(DELIVERY_BUSES, CAMERA_SCENE_ID))
    controller.start_engine()
    controller.set_window_targets((player_preview_target,))
    projection.set_type("video")
    previous = MediaPresentationReadyEvent(engine.session_id, engine.generation, projection.session_id, has_video=True)
    projection.set_type("video")
    current = replace(previous, content_media_epoch=projection.session_id)
    assert engine.listener is not None
    engine.listener(previous)
    _deliver_controller_results(controller)
    assert engine.offscreen_video_epochs == []
    assert not controller.content_ingress_required

    controller.set_window_targets(())
    engine.listener(current)
    _deliver_controller_results(controller)
    assert engine.offscreen_video_epochs == []

    controller.set_window_targets((player_preview_target,))
    _deliver_controller_results(controller)
    assert engine.offscreen_video_epochs == [current.content_media_epoch]

    projection.set_type("video")
    newest = replace(current, content_media_epoch=projection.session_id)
    assert engine.offscreen_video_epochs == [current.content_media_epoch]
    engine.listener(newest)
    _deliver_controller_results(controller)
    engine.listener(newest)
    _deliver_controller_results(controller)
    assert engine.offscreen_video_epochs == [current.content_media_epoch, newest.content_media_epoch]
    assert not engine.preparations and not engine.renders and not engine.outputs


@pytest.mark.parametrize("ready_before_rejection", [False, True])
def test_player_preview_retries_terminal_video_on_ready_for_the_same_epoch(
    request, monkeypatch, player_preview_target, ready_before_rejection,
) -> None:
    projection, engine = _Projection(), _Engine()
    _, runtime, controller = _runtime_controller(request, engine, projection, request_ids=())
    runtime.set_program_automatic(False, scene_ids=dict.fromkeys(DELIVERY_BUSES, CAMERA_SCENE_ID))
    controller.start_engine()
    projection.set_type("video")
    epoch = projection.session_id
    ready = MediaPresentationReadyEvent(engine.session_id, engine.generation, epoch, has_video=True)
    playback = MediaPlaybackNativeState(
        MediaPlaybackState.ENDED, 5000, 5000, path="clip.mp4",
        source_request_id="open-clip", source_id="clip-source",
    )
    assert engine.listener is not None
    engine.listener(ready)
    engine.listener(MediaPlaybackEvent(playback))

    publish = engine.set_content_presentation
    terminal_result: Future[SceneEngineAck] = Future()
    rejection = None

    def publish_video(content_media_epoch, **kwargs):
        nonlocal rejection
        ack = publish(content_media_epoch, **kwargs)
        if rejection is None:
            rejection = replace(ack.result(), applied=False, error_code="source_unavailable")
            return terminal_result
        return ack

    monkeypatch.setattr(engine, "set_content_presentation", publish_video)
    controller.set_window_targets((player_preview_target,))
    assert engine.offscreen_video_epochs == [epoch]
    assert rejection is not None

    def replay() -> None:
        assert engine.listener is not None
        engine.listener(MediaPlaybackEvent(replace(playback, state=MediaPlaybackState.PLAYING, position_ms=0)))
        _deliver_controller_results(controller)
        assert engine.offscreen_video_epochs == [epoch]
        engine.listener(replace(ready))

    if ready_before_rejection:
        replay()
        _deliver_controller_results(controller)
        assert engine.offscreen_video_epochs == [epoch]
    terminal_result.set_result(rejection)
    _deliver_controller_results(controller)
    if not ready_before_rejection:
        controller.set_window_targets(())
        controller.set_window_targets((player_preview_target,))
        assert engine.offscreen_video_epochs == [epoch]
        replay()

    _deliver_controller_results(controller)
    assert engine.offscreen_video_epochs == [epoch, epoch]
    engine.listener(replace(ready))
    _deliver_controller_results(controller)
    assert engine.offscreen_video_epochs == [epoch, epoch]
    assert engine.preparations == engine.takes == []


def test_player_preview_timeout_dispatches_newer_native_readiness(
    request, monkeypatch, player_preview_target,
) -> None:
    projection, engine = _Projection(), _Engine()
    _, runtime, controller = _runtime_controller(request, engine, projection, request_ids=())
    runtime.set_program_automatic(False, scene_ids=dict.fromkeys(DELIVERY_BUSES, CAMERA_SCENE_ID))
    controller.start_engine()
    controller.set_window_targets((player_preview_target,))
    projection.set_type("video")
    epoch = projection.session_id
    ready = MediaPresentationReadyEvent(engine.session_id, engine.generation, epoch, has_video=True)
    assert engine.listener is not None

    pending: list[Future[SceneEngineAck]] = []
    attempts: list[tuple[int, ContentSourceKind, int]] = []
    publish = engine.set_content_presentation

    def hold_publication(content_media_epoch, **options):
        attempts.append((content_media_epoch, options["source_kind"], options["sequence"]))
        response: Future[SceneEngineAck] = Future()
        pending.append(response)
        return response

    monkeypatch.setattr(engine, "set_content_presentation", hold_publication)
    engine.listener(ready)
    _deliver_controller_results(controller)
    ((first_epoch, first_kind, first_sequence),) = attempts
    assert (first_epoch, first_kind) == (epoch, ContentSourceKind.NATIVE_MEDIA)

    engine.listener(replace(ready))
    _deliver_controller_results(controller)
    assert len(attempts) == 1

    pending[0].set_exception(SceneEngineRequestTimeoutError("native publication timed out"))
    _deliver_controller_results(controller)

    assert len(attempts) == 2
    next_epoch, next_kind, next_sequence = attempts[1]
    assert (next_epoch, next_kind) == (epoch, ContentSourceKind.NATIVE_MEDIA)
    assert next_sequence > first_sequence

    pending[1].set_exception(SceneEngineRequestTimeoutError("native publication timed out"))
    _deliver_controller_results(controller)
    assert len(attempts) == 2
    assert not controller._canonical_content_retry_timer.isActive()

    monkeypatch.setattr(engine, "set_content_presentation", publish)
    engine.listener(replace(ready))
    _deliver_controller_results(controller)
    assert engine.offscreen_video_epochs == [epoch]
    assert controller.last_engine_error_code == ""


@pytest.mark.parametrize("content_type", ["browser", "video"])
def test_player_preview_reuses_the_presentation_committed_by_a_take(
    request, player_preview_target, content_type,
) -> None:
    projection, engine = _Projection(), _Engine()
    _, _, controller = _runtime_controller(request, engine, projection, request_ids=())
    controller.set_content_ingress(_content_ingress_descriptor(generation=1))
    controller.start_engine()
    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, True)
    controller.set_window_targets((player_preview_target,))
    projection.set_type(content_type)
    _deliver_controller_results(controller)

    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == CONTENT_SCENE_ID
    assert any(take.bus_id is BusId.VIRTUAL_CAMERA for _, take in engine.takes)
    controller.set_window_targets(())
    controller.set_window_targets((player_preview_target,))
    _deliver_controller_results(controller)
    assert engine.offscreen_frame_epochs == engine.offscreen_video_epochs == []


@pytest.mark.parametrize("program_output", ["virtual_camera", "recording"])
def test_operator_preview_does_not_run_ptz_for_an_inactive_program_bus(request, program_output) -> None:
    projection = _Projection()
    engine = _Engine()
    ptz = _PtzExecutor()
    _documents, _runtime, controller = _runtime_controller(
        request, engine, projection, request_ids=(), ptz=ptz,
        document=_document_with_ptz_action(PtzTimeoutPolicy.KEEP_CURRENT),
    )
    controller.set_content_ingress(_content_ingress_descriptor(generation=1))
    controller.start_engine()
    projection.set_type("browser")
    target = OutputWindowTarget(
        bus_id=BusId.MEDIA_WINDOWS, target_id="operator-preview", screen_id="primary",
        native_handle=123, x=0, y=0, width=640, height=360, device_pixel_ratio=1.0,
    )

    controller.set_window_targets((target,))

    assert not ptz.calls
    assert controller.applied_scene(BusId.MEDIA_WINDOWS) == CONTENT_SCENE_ID
    if program_output == "recording":
        controller.set_program_recording_required(True)
    else:
        controller.set_output_enabled(BusId.VIRTUAL_CAMERA, True)
    assert len(ptz.calls) == 1
    ptz.futures[0].set_result(_ptz_result(PtzRecallStatus.SUCCEEDED))
    _deliver_controller_results(controller)
    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == CONTENT_SCENE_ID


def test_closing_a_frame_route_before_prepare_ack_skips_ptz(request, monkeypatch) -> None:
    projection = _Projection()
    engine = _Engine()
    ptz = _PtzExecutor()
    _documents, _runtime, controller = _runtime_controller(
        request, engine, projection, request_ids=(), ptz=ptz,
        document=_document_with_ptz_action(PtzTimeoutPolicy.KEEP_CURRENT),
    )
    controller.set_content_ingress(_content_ingress_descriptor(generation=1))
    controller.start_engine()
    projection.set_type("image")
    native_prepare = engine.prepare_scene
    pending: Future[ScenePreparation] = Future()
    prepared = []

    def prepare(*args, **kwargs):
        prepared.append(native_prepare(*args, **kwargs).result())
        return pending

    monkeypatch.setattr(engine, "prepare_scene", prepare)
    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, True)
    assert len(prepared) == 1
    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, False)
    pending.set_result(prepared[0])
    _deliver_controller_results(controller)

    assert not ptz.calls
    assert not engine.takes


@pytest.mark.parametrize("outcome", ["rejected", "superseded", "superseded_timeout"])
def test_unaccepted_thumbnail_subscription_leaves_ingress_disabled(request, monkeypatch, outcome) -> None:
    projection = _Projection()
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(request, engine, projection, request_ids=())
    controller.set_content_ingress(_content_ingress_descriptor(generation=1))
    controller.start_engine()
    projection.set_type("image")
    response: Future[SceneEngineAck] = Future()
    requests = []

    def configure(*_args, **kwargs):
        requests.append(kwargs)
        return response

    monkeypatch.setattr(engine, "set_thumbnail_egress", configure)

    assert controller.set_thumbnail_egress(_preview_egress_descriptor(), (CONTENT_SCENE_ID,), 320, 180)
    assert not controller.content_ingress_required
    options = requests[0]
    ack = engine._ack(options["request_id"], options["sequence"], 0)
    if outcome == "rejected":
        response.set_result(replace(ack, applied=False, error_code="thumbnail_egress_failed"))
    else:
        monkeypatch.setattr(engine, "set_thumbnail_egress", _Engine.set_thumbnail_egress.__get__(engine))
        controller.set_thumbnail_egress(None, (), 0, 0)
        controller.set_thumbnail_egress(_preview_egress_descriptor(), (CAMERA_SCENE_ID,), 320, 180)
        if outcome == "superseded_timeout":
            response.set_exception(SceneEngineRequestTimeoutError("thumbnail subscription timed out"))
        else:
            response.set_result(ack)
    _deliver_controller_results(controller)

    assert len(requests) == 1
    assert not controller.content_ingress_required
    assert not engine.offscreen_frame_epochs


@pytest.mark.parametrize("close_during_retry", [False, True])
def test_thumbnail_subscription_recovers_after_ack_timeout(request, monkeypatch, close_during_retry) -> None:
    projection = _Projection()
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(request, engine, projection, request_ids=())
    controller.set_content_ingress(_content_ingress_descriptor(generation=1))
    controller.start_engine()
    projection.set_type("image")
    attempts = []
    original = engine.set_thumbnail_egress

    def configure(descriptor, *args, **options):
        if descriptor is None:
            return original(descriptor, *args, **options)
        response: Future[SceneEngineAck] = Future()
        ack = engine._ack(options["request_id"], options["sequence"], 0)
        attempts.append((response, ack))
        return response

    monkeypatch.setattr(engine, "set_thumbnail_egress", configure)
    assert controller.set_thumbnail_egress(_preview_egress_descriptor(), (CONTENT_SCENE_ID,), 320, 180)

    for index in range(2):
        response, _ack = attempts[index]
        response.set_exception(SceneEngineRequestTimeoutError("thumbnail subscription timed out"))
        _deliver_controller_results(controller)
        assert not controller.content_ingress_required
        assert len(attempts) == index + 2

    if close_during_retry:
        controller.set_thumbnail_egress(None, (), 0, 0)
    retry, ack = attempts[-1]
    retry.set_result(ack)
    _deliver_controller_results(controller)

    assert controller.content_ingress_required is not close_during_retry
    assert engine.offscreen_frame_epochs == ([] if close_during_retry else [projection.session_id])
    assert not engine.takes


@pytest.mark.parametrize("change", ["none", "close", "replace", "stop"])
def test_thumbnail_subscription_retries_while_previous_feed_is_closing(request, monkeypatch, change) -> None:
    projection = _Projection()
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(request, engine, projection, request_ids=())
    controller.set_content_ingress(_content_ingress_descriptor(generation=1))
    controller.start_engine()
    projection.set_type("image")
    descriptor = _preview_egress_descriptor()
    channel = scene_window_channel(CONTENT_SCENE_ID)
    original = engine.set_thumbnail_egress
    scheduled = []
    attempts = []

    def configure(egress, scenes, width, height, **options):
        if egress is None:
            return original(egress, scenes, width, height, **options)
        attempts.append((egress, scenes, width, height, options))
        if len(attempts) != 1:
            return original(egress, scenes, width, height, **options)
        response: Future[SceneEngineAck] = Future()
        response.set_result(replace(
            engine._ack(options["request_id"], options["sequence"], 0),
            applied=False, error_code="thumbnail_feed_closing",
        ))
        return response

    monkeypatch.setattr(engine, "set_thumbnail_egress", configure)
    monkeypatch.setattr(QTimer, "singleShot", lambda delay, owner, callback: scheduled.append(callback))
    assert controller.set_thumbnail_egress(descriptor, (CONTENT_SCENE_ID,), 320, 180, channel_id=channel)
    assert not controller.content_ingress_required
    assert len(scheduled) == 1
    assert len(attempts) == 1

    if change == "close":
        controller.set_thumbnail_egress(None, (), 0, 0, channel_id=channel)
    elif change == "replace":
        controller.set_thumbnail_egress(descriptor, (CAMERA_SCENE_ID,), 640, 360, channel_id=channel)
    elif change == "stop":
        controller.stop_engine()
    scheduled.pop()()
    _deliver_controller_results(controller)

    assert controller.content_ingress_required is (change == "none")
    assert engine.offscreen_frame_epochs == ([projection.session_id] if change == "none" else [])
    assert len(attempts) == (2 if change in {"none", "replace"} else 1)
    if change == "none":
        assert attempts[0][:4] == attempts[1][:4]
        assert attempts[0][4]["request_id"] != attempts[1][4]["request_id"]
    assert not engine.takes


@pytest.mark.parametrize("failure", ["allocation", "rejection", "persistent rejection"])
def test_remote_preview_recovers_same_demand_after_transient_failure(request, monkeypatch, failure):
    from solin.controllers import remote_scene_previews
    from solin.core.remote_control.media.scene_previews import ScenePreviewDemand

    engine = _Engine()
    _documents, _runtime, runtime = _runtime_controller(request, engine, _Projection(), request_ids=())
    runtime.start_engine()
    preview = remote_scene_previews.RemoteScenePreviewController(runtime, runtime)
    desired = ScenePreviewDemand(1, (CAMERA_SCENE_ID,))

    def cleanup():
        nonlocal desired
        desired = ScenePreviewDemand(2)
        preview.stop()

    request.addfinalizer(cleanup)
    monkeypatch.setattr(preview.hub, "take_demand", lambda: desired)
    original = engine.set_thumbnail_egress
    native = []
    detached = []

    def configure(descriptor, *args, **options):
        result = original(descriptor, *args, **options)
        if descriptor is not None:
            native.append(descriptor)
            if failure == "persistent rejection" or failure == "rejection" and len(native) == 1:
                rejected: Future[SceneEngineAck] = Future()
                rejected.set_result(replace(result.result(), applied=False, error_code="thumbnail_egress_failed"))
                return rejected
        else:
            detached.append(True)
        return result

    reader_factory = remote_scene_previews.SharedFrameChannelReader
    allocations = []

    def allocate(*args, **kwargs):
        allocations.append(args)
        if failure == "allocation" and len(allocations) == 1:
            raise OSError("injected pressure on shared memory")
        return reader_factory(*args, **kwargs)

    monkeypatch.setattr(engine, "set_thumbnail_egress", configure)
    monkeypatch.setattr(remote_scene_previews, "SharedFrameChannelReader", allocate)
    monkeypatch.setattr(remote_scene_previews, "_RETRY_DELAYS_MS", (5, 10))
    preview.set_context("preview-context", desired.scene_ids, True)
    if failure == "persistent rejection":
        wait_until(lambda: bool(detached), description="detach after exhausting preview retries")
        for _ in range(5):
            preview._demand_changed.emit()
            QCoreApplication.processEvents()
        assert len(native) == 3
    else:
        wait_until(lambda: len(native) == (1 if failure == "allocation" else 2),
                   description="retry the same remote preview demand")


@pytest.mark.parametrize("outcome", ["accepted", "timed out", "engine stopped"])
def test_remote_preview_keeps_the_in_flight_mapping_and_coalesces_latest_selection(
    request, monkeypatch, outcome,
):
    from multiprocessing.shared_memory import SharedMemory

    from solin.controllers.remote_scene_previews import RemoteScenePreviewController
    from solin.core.remote_control.media.scene_previews import ScenePreviewDemand

    engine = _Engine()
    _documents, _runtime, runtime = _runtime_controller(request, engine, _Projection(), request_ids=())
    runtime.start_engine()
    preview = RemoteScenePreviewController(runtime, runtime)
    desired = ScenePreviewDemand(1, (CAMERA_SCENE_ID,))

    def cleanup():
        nonlocal desired
        desired = ScenePreviewDemand(23)
        preview.stop()

    request.addfinalizer(cleanup)
    monkeypatch.setattr(preview.hub, "take_demand", lambda: desired)
    native = []

    def configure(descriptor, scenes, *_args, **options):
        response: Future[SceneEngineAck] = Future()
        native.append((descriptor, scenes, response, engine._ack(options["request_id"], options["sequence"], 0)))
        return response

    monkeypatch.setattr(engine, "set_thumbnail_egress", configure)
    preview.set_context("preview-context", (CAMERA_SCENE_ID, CONTENT_SCENE_ID), True)
    old, _, first, accepted = native[0]
    for generation in range(2, 22):
        desired = ScenePreviewDemand(generation, (CONTENT_SCENE_ID,) if generation % 2 else (CAMERA_SCENE_ID,))
        preview._demand_changed.emit()
        QCoreApplication.processEvents()

    probe = SharedMemory(name=old.handle_token, track=False)
    probe.close()
    assert len(native) == 1
    if outcome == "engine stopped":
        runtime.stop_engine()
        first.set_result(accepted)
        QCoreApplication.processEvents()
        assert len(native) == 1
        with pytest.raises(FileNotFoundError):
            SharedMemory(name=old.handle_token, track=False)
        return

    request_count = 2
    if outcome == "timed out":
        first.set_exception(SceneEngineRequestTimeoutError("preview timed out"))
        wait_until(lambda: len(native) == 2, description="detach after uncertain attach")
        assert native[-1][0] is None
        probe = SharedMemory(name=old.handle_token, track=False)
        probe.close()
        native[-1][2].set_result(native[-1][3])
        request_count += 1
    else:
        first.set_result(accepted)
    wait_until(lambda: len(native) == request_count, description="attach latest remote preview demand")
    assert native[-1][1] == desired.scene_ids
    with pytest.raises(FileNotFoundError):
        SharedMemory(name=old.handle_token, track=False)
    native[-1][2].set_result(native[-1][3])
    desired = ScenePreviewDemand(22)
    preview.stop()
    wait_until(lambda: len(native) == request_count + 1, description="detach after pending attach settles")
    assert native[-1][0] is None
    native[-1][2].set_result(native[-1][3])


@pytest.mark.parametrize("subscribe_during_detach", [True, False])
def test_remote_preview_can_attach_after_unacknowledged_detach(
    request, monkeypatch, subscribe_during_detach,
):
    from multiprocessing.shared_memory import SharedMemory

    from solin.controllers import remote_scene_previews
    from solin.core.remote_control.media.scene_previews import ScenePreviewDemand

    engine = _Engine()
    _documents, _runtime, runtime = _runtime_controller(request, engine, _Projection(), request_ids=())
    runtime.start_engine()
    preview = remote_scene_previews.RemoteScenePreviewController(runtime, runtime)
    request.addfinalizer(runtime.stop_engine)
    desired = ScenePreviewDemand(1, (CAMERA_SCENE_ID,))
    monkeypatch.setattr(preview.hub, "take_demand", lambda: desired)
    monkeypatch.setattr(remote_scene_previews, "_RETRY_DELAYS_MS", (5, 10))
    native = []

    def configure(descriptor, scenes, *_args, **options):
        response: Future[SceneEngineAck] = Future()
        native.append((descriptor, scenes, response, engine._ack(options["request_id"], options["sequence"], 0)))
        return response

    monkeypatch.setattr(engine, "set_thumbnail_egress", configure)
    preview.set_context("preview-context", (CAMERA_SCENE_ID, CONTENT_SCENE_ID), True)
    old, _, initial, _ = native[0]
    desired = ScenePreviewDemand(2)
    preview._demand_changed.emit()
    initial.set_exception(SceneEngineRequestTimeoutError("preview attach timed out"))
    wait_until(lambda: len(native) == 2, description="detach an unconfirmed preview")

    if subscribe_during_detach:
        desired = ScenePreviewDemand(3, (CONTENT_SCENE_ID,))
        preview._demand_changed.emit()
    detach_count = 1 if subscribe_during_detach else 3
    for index in range(1, detach_count + 1):
        wait_until(lambda index=index: len(native) > index, description="send preview detach")
        descriptor, _, result, _ = native[index]
        assert descriptor is None
        result.set_exception(SceneEngineRequestTimeoutError("preview detach timed out"))
        QCoreApplication.processEvents()

    if not subscribe_during_detach:
        # The process may finish the detach; the expired future cannot carry its ACK.
        desired = ScenePreviewDemand(3, (CONTENT_SCENE_ID,))
        preview._demand_changed.emit()
    wait_until(lambda: len(native) >= detach_count + 2, description="attach the new scene demand")
    new, scenes, attached, ack = native[detach_count + 1]
    assert new is not None and scenes == (CONTENT_SCENE_ID,)
    assert new.handle_token != old.handle_token
    probe = SharedMemory(name=old.handle_token, track=False)
    probe.close()

    attached.set_result(ack)
    _deliver_controller_results(runtime)
    with pytest.raises(FileNotFoundError):
        SharedMemory(name=old.handle_token, track=False)
    assert runtime.content_ingress_required


def test_closed_frame_route_reuses_published_content_for_thumbnail_feed(request) -> None:
    projection = _Projection()
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(request, engine, projection, request_ids=())
    controller.set_content_ingress(_content_ingress_descriptor(generation=1))
    controller.start_engine()
    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, True)
    projection.set_type("image")
    _deliver_controller_results(controller)
    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == CONTENT_SCENE_ID
    controller.set_thumbnail_egress(_preview_egress_descriptor(), (CONTENT_SCENE_ID,), 320, 180)

    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, False)
    _deliver_controller_results(controller)
    assert controller.content_ingress_required
    assert not engine.offscreen_frame_epochs

    controller.set_content_ingress(_content_ingress_descriptor(generation=2))
    _deliver_controller_results(controller)
    assert engine.offscreen_frame_epochs == [projection.session_id]


def test_thumbnail_feeds_request_content_even_without_delivery_outputs(request) -> None:
    projection = _Projection()
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(request, engine, projection, request_ids=())
    changes = []
    controller.content_ingress_demand_changed.connect(changes.append)
    controller.set_content_ingress(_content_ingress_descriptor(generation=1))
    controller.start_engine()
    projection.set_type("image")
    descriptor = _preview_egress_descriptor()

    assert controller.set_thumbnail_egress(descriptor, (CAMERA_SCENE_ID,), 320, 180)
    assert not controller.content_ingress_required
    assert not engine.preparations
    assert controller.set_thumbnail_egress(descriptor, (CAMERA_SCENE_ID, CONTENT_SCENE_ID), 320, 180)
    assert controller.content_ingress_required
    _deliver_controller_results(controller)
    assert not engine.preparations
    assert engine.offscreen_frame_epochs == [projection.session_id]

    target = OutputWindowTarget(
        bus_id=BusId.MEDIA_WINDOWS, target_id="operator-preview", screen_id="primary",
        native_handle=123, x=0, y=0, width=640, height=360, device_pixel_ratio=1.0,
    )
    controller.set_window_targets((target,))
    assert controller.applied_scene(BusId.MEDIA_WINDOWS) == CONTENT_SCENE_ID
    controller.set_window_targets(())
    engine.preparations.clear()

    assert controller.set_thumbnail_egress(
        descriptor, (CONTENT_SCENE_ID,), 320, 180, channel_id=scene_window_channel(CONTENT_SCENE_ID),
    )
    controller.set_thumbnail_egress(None, (), 320, 180)
    assert controller.content_ingress_required
    engine.emit_health(SceneEngineStatus.STOPPED)
    _deliver_controller_results(controller)
    assert not controller.content_ingress_required
    engine.generation = "engine-generation-2"
    engine.emit_health(SceneEngineStatus.READY)
    _deliver_controller_results(controller)
    assert not controller.content_ingress_required
    assert controller.set_thumbnail_egress(
        descriptor, (CONTENT_SCENE_ID,), 320, 180, channel_id=scene_window_channel(CONTENT_SCENE_ID),
    )
    _deliver_controller_results(controller)
    assert not engine.preparations
    assert engine.offscreen_frame_epochs == [projection.session_id] * 2
    engine.emit_health(SceneEngineStatus.STOPPED)
    _deliver_controller_results(controller)
    assert not controller.set_thumbnail_egress(
        None, (), 0, 0, channel_id=scene_window_channel(CONTENT_SCENE_ID),
    )
    assert not controller.content_ingress_required
    assert changes == [True, False, True, False]


@pytest.mark.parametrize("unrelated_error", [False, True])
def test_successful_thumbnail_publication_clears_only_its_own_error(request, monkeypatch, unrelated_error) -> None:
    projection = _Projection()
    engine = _PendingGeometryEngine()
    documents, _runtime, controller = _runtime_controller(request, engine, projection, request_ids=())
    controller.set_content_ingress(_content_ingress_descriptor(generation=1))
    controller.start_engine()
    projection.set_type("image")
    descriptor = _preview_egress_descriptor()
    original = engine.set_content_presentation
    first: Future[SceneEngineAck] = Future()

    monkeypatch.setattr(engine, "set_content_presentation", lambda *args, **options: first)
    controller.set_thumbnail_egress(descriptor, (CONTENT_SCENE_ID,), 320, 180)
    timeout = SceneEngineRequestTimeoutError("frame publication timed out")
    first.set_exception(timeout)
    _deliver_controller_results(controller)
    assert controller.last_engine_error_code == "engine_request_timed_out"
    if unrelated_error:
        scene = documents.document.scene(CONTENT_CAMERA_PIP_SCENE_ID)
        layer = scene.layers[0]
        documents.update_layer(scene.id, layer.id, replace(layer, crop=Crop(left=0.1)))
        engine.geometry_futures[0].set_exception(SceneEngineRequestTimeoutError("geometry update timed out"))
        engine.geometry_futures[1].set_exception(SceneEngineRequestTimeoutError("geometry retry timed out"))

    monkeypatch.setattr(engine, "set_content_presentation", original)
    controller.set_thumbnail_egress(None, (), 0, 0)
    controller.set_thumbnail_egress(descriptor, (CONTENT_SCENE_ID,), 320, 180)
    _deliver_controller_results(controller)

    assert engine.offscreen_frame_epochs == [projection.session_id]
    assert controller.last_engine_error_code == ("engine_request_timed_out" if unrelated_error else "")
    assert not engine.takes


@pytest.mark.parametrize("failure", ["source_unavailable", "timeout"])
def test_reopening_thumbnail_feed_retries_a_publication_interrupted_by_hide(
    request, monkeypatch, failure,
) -> None:
    projection = _Projection()
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(request, engine, projection, request_ids=())
    controller.set_content_ingress(_content_ingress_descriptor(generation=1))
    controller.start_engine()
    projection.set_type("image")
    descriptor = _preview_egress_descriptor()
    original = engine.set_content_presentation
    pending: Future[SceneEngineAck] = Future()
    rejection = None

    def publish(epoch, **options):
        nonlocal rejection
        if rejection is not None:
            return original(epoch, **options)
        rejection = replace(engine._ack(
            options["request_id"], options["sequence"], options["document_revision"],
        ), applied=False, error_code="source_unavailable")
        return pending

    monkeypatch.setattr(engine, "set_content_presentation", publish)
    controller.set_thumbnail_egress(descriptor, (CONTENT_SCENE_ID,), 320, 180)
    controller.set_thumbnail_egress(None, (), 0, 0)
    controller.set_thumbnail_egress(descriptor, (CONTENT_SCENE_ID,), 320, 180)
    assert rejection is not None
    if failure == "timeout":
        pending.set_exception(SceneEngineRequestTimeoutError("frame publication timed out"))
    else:
        pending.set_result(rejection)
    _deliver_controller_results(controller)

    assert engine.offscreen_frame_epochs == [projection.session_id]
    assert controller.last_engine_error_code == ""
    assert not engine.takes


@pytest.mark.parametrize("failure", ["source_unavailable", "timeout"])
def test_visible_thumbnail_feed_retries_transient_frame_publication(request, monkeypatch, failure) -> None:
    projection = _Projection()
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(request, engine, projection, request_ids=())
    controller.set_content_ingress(_content_ingress_descriptor(generation=1))
    controller.start_engine()
    projection.set_type("image")
    original = engine.set_content_presentation
    attempts = []

    def publish(epoch, **options):
        attempts.append(epoch)
        if len(attempts) > 2:
            return original(epoch, **options)
        response: Future[SceneEngineAck] = Future()
        if failure == "timeout":
            response.set_exception(SceneEngineRequestTimeoutError("frame publication timed out"))
        else:
            response.set_result(replace(engine._ack(
                options["request_id"], options["sequence"], options["document_revision"],
            ), applied=False, error_code="source_unavailable"))
        return response

    monkeypatch.setattr(engine, "set_content_presentation", publish)
    controller.set_thumbnail_egress(_preview_egress_descriptor(), (CONTENT_SCENE_ID,), 320, 180)
    _deliver_controller_results(controller)
    assert attempts == [projection.session_id]
    assert controller.content_ingress_required
    assert controller.last_engine_error_code

    wait_until(lambda: bool(engine.offscreen_frame_epochs), description="thumbnail content publication")
    _deliver_controller_results(controller)

    assert attempts == [projection.session_id] * 3
    assert engine.offscreen_frame_epochs == [projection.session_id]
    assert controller.last_engine_error_code == ""
    assert not engine.takes


@pytest.mark.parametrize("change", ["close", "replace", "stop"])
def test_thumbnail_publication_retry_drops_superseded_work(request, monkeypatch, change) -> None:
    retry_delay_ms = 20
    monkeypatch.setattr(scene_runtime_controller, "_CANONICAL_CONTENT_RETRY_INITIAL_MS", retry_delay_ms)
    projection = _Projection()
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(request, engine, projection, request_ids=())
    controller.set_content_ingress(_content_ingress_descriptor(generation=1))
    controller.start_engine()
    projection.set_type("image")
    first_epoch = projection.session_id
    original = engine.set_content_presentation
    attempts = []

    def publish(epoch, **options):
        attempts.append(epoch)
        if len(attempts) != 1:
            return original(epoch, **options)
        response: Future[SceneEngineAck] = Future()
        response.set_exception(SceneEngineRequestTimeoutError("frame publication timed out"))
        return response

    monkeypatch.setattr(engine, "set_content_presentation", publish)
    controller.set_thumbnail_egress(_preview_egress_descriptor(), (CONTENT_SCENE_ID,), 320, 180)
    _deliver_controller_results(controller)
    assert controller.last_engine_error_code == "engine_request_timed_out"

    if change == "close":
        controller.set_thumbnail_egress(None, (), 0, 0)
    elif change == "replace":
        projection.set_type("image")
        _deliver_controller_results(controller)
        assert engine.offscreen_frame_epochs == [projection.session_id]
    else:
        controller.stop_engine()

    elapsed: Future[None] = Future()
    QTimer.singleShot(retry_delay_ms * 3, controller, lambda: elapsed.set_result(None))
    wait_until(elapsed.done, description="original publication retry interval")

    assert attempts == ([first_epoch, projection.session_id] if change == "replace" else [first_epoch])
    assert controller.last_engine_error_code == ""
    assert not engine.takes


def test_thumbnail_publication_failure_after_successful_take_is_obsolete(request, monkeypatch) -> None:
    projection = _Projection()
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(request, engine, projection, request_ids=())
    controller.set_content_ingress(_content_ingress_descriptor(generation=1))
    controller.start_engine()
    projection.set_type("image")
    pending: Future[SceneEngineAck] = Future()
    monkeypatch.setattr(engine, "set_content_presentation", lambda *args, **options: pending)
    controller.set_thumbnail_egress(_preview_egress_descriptor(), (CONTENT_SCENE_ID,), 320, 180)

    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, True)
    _deliver_controller_results(controller)
    assert engine.takes
    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == CONTENT_SCENE_ID

    pending.set_exception(SceneEngineRequestTimeoutError("frame publication timed out"))
    _deliver_controller_results(controller)

    assert controller.last_engine_error_code == ""


def test_raw_native_window_target_is_independent_from_authored_scenes(request) -> None:
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        _Projection(),
        request_ids=("initial-hydrate", "initial-window-replay", "attach-window"),
    )
    target = OutputWindowTarget(
        bus_id=BusId.MEDIA_WINDOWS,
        target_id="projection-preview",
        screen_id="primary",
        native_handle=123,
        x=0,
        y=0,
        width=1280,
        height=720,
        device_pixel_ratio=1.0,
    )

    controller.start_engine()
    controller.set_window_targets((target,))

    assert [targets for _id, targets in engine.window_target_updates] == [(), (target,)]
    assert controller.desired_scene(BusId.EDITOR) == CAMERA_SCENE_ID


def test_program_window_target_uses_program_without_an_editor_scene(request) -> None:
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        _Projection(),
        request_ids=("initial-hydrate", "initial-window-replay", "program-render", "program-window"),
    )
    target = OutputWindowTarget(
        bus_id=BusId.VIRTUAL_CAMERA,
        target_id="program-window",
        screen_id="primary",
        native_handle=123,
        x=0,
        y=0,
        width=1280,
        height=720,
        device_pixel_ratio=1.0,
    )
    controller.start_engine()

    controller.set_window_targets((target,))

    assert len(engine.snapshots) == 1
    assert [targets for _id, targets in engine.window_target_updates] == [(), (target,)]
    assert engine.renders[-1] == ("program-render", BusId.VIRTUAL_CAMERA, True)
    assert controller.desired_scene(BusId.VIRTUAL_CAMERA) == CAMERA_SCENE_ID


def test_duplicate_native_window_target_update_is_a_noop(request) -> None:
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        _Projection(),
        request_ids=(
            "initial-hydrate",
            "attach-window",
        ),
    )
    target = OutputWindowTarget(
        bus_id=BusId.MEDIA_WINDOWS,
        target_id="projection-preview",
        screen_id="primary",
        native_handle=123,
        x=0,
        y=0,
        width=1280,
        height=720,
        device_pixel_ratio=1.0,
    )
    controller.start_engine()
    controller.set_window_targets((target,))
    snapshot_count = len(engine.snapshots)
    update_count = len(engine.window_target_updates)

    controller.set_window_targets((target,))

    assert len(engine.snapshots) == snapshot_count
    assert len(engine.window_target_updates) == update_count


def test_runtime_clears_stale_applied_state_and_rehydrates_a_restarted_engine(request) -> None:
    projection = _Projection()
    engine = _Engine()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        projection,
        request_ids=("initial-hydrate", "restart-hydrate"),
    )
    controller.start_engine()
    assert len(engine.snapshots) == 1
    assert controller.engine_ready
    assert controller.applied_scenes

    engine.emit_health(SceneEngineStatus.FAILED)
    assert not controller.engine_ready
    assert controller.applied_scenes == ()

    engine.generation = "engine-generation-2"
    engine.emit_health(SceneEngineStatus.READY)
    assert controller.engine_ready
    assert len(engine.snapshots) == 2
    assert controller.applied_scenes == controller.desired_scenes


def test_runtime_coalesces_hydration_changes_while_one_request_is_in_flight(request) -> None:
    class _PendingHydrateEngine(_Engine):
        def __init__(self) -> None:
            super().__init__()
            self.hydrations: list[Future[SceneEngineAck]] = []

        def hydrate(
            self,
            snapshot: SceneEngineSnapshot,
            *,
            request_id: str,
            deadline_ms: int,
        ) -> Future[SceneEngineAck]:
            assert deadline_ms > 0
            self.snapshots.append((request_id, snapshot))
            future: Future[SceneEngineAck] = Future()
            self.hydrations.append(future)
            return future

    engine = _PendingHydrateEngine()
    documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        _Projection(),
        request_ids=("hydrate-1", "hydrate-2"),
    )
    controller.start_engine()
    assert controller.hydration_in_progress
    assert not controller.native_window_routing_ready

    documents.rename_scene(CAMERA_SCENE_ID, "Camera wide")
    documents.rename_scene(CAMERA_SCENE_ID, "Camera overview")

    assert len(engine.snapshots) == 1
    first_request, first_snapshot = engine.snapshots[0]
    engine.hydrations[0].set_result(
        engine._ack(first_request, first_snapshot.sequence, first_snapshot.document.revision)
    )

    assert len(engine.snapshots) == 2
    assert controller.hydration_in_progress
    assert controller.native_window_routing_ready
    assert engine.snapshots[1][1].document.revision == documents.document.revision
    second_request, second_snapshot = engine.snapshots[1]
    engine.hydrations[1].set_result(
        engine._ack(second_request, second_snapshot.sequence, second_snapshot.document.revision)
    )
    assert not controller.hydration_in_progress
    assert controller.native_window_routing_ready
    assert controller.applied_scenes == controller.desired_scenes


def test_applied_native_window_route_remains_ready_during_graph_rehydration(request) -> None:
    class _PendingHydrateEngine(_Engine):
        def __init__(self) -> None:
            super().__init__()
            self.hydrations: list[Future[SceneEngineAck]] = []

        def hydrate(
            self,
            snapshot: SceneEngineSnapshot,
            *,
            request_id: str,
            deadline_ms: int,
        ) -> Future[SceneEngineAck]:
            assert deadline_ms > 0
            self.snapshots.append((request_id, snapshot))
            future: Future[SceneEngineAck] = Future()
            self.hydrations.append(future)
            return future

    engine = _PendingHydrateEngine()
    documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        _Projection(),
        request_ids=("initial-hydrate", "document-hydrate"),
    )
    controller.start_engine()
    initial_request, initial_snapshot = engine.snapshots[0]
    engine.hydrations[0].set_result(
        engine._ack(
            initial_request,
            initial_snapshot.sequence,
            initial_snapshot.document.revision,
        )
    )
    assert controller.native_window_routing_ready

    documents.rename_scene(CAMERA_SCENE_ID, "Camera wide")

    assert controller.hydration_in_progress
    assert controller.native_window_routing_ready


def test_output_change_during_hydration_is_folded_into_a_new_snapshot(request) -> None:
    class _PendingHydrateEngine(_Engine):
        def __init__(self) -> None:
            super().__init__()
            self.hydrations: list[Future[SceneEngineAck]] = []

        def hydrate(
            self,
            snapshot: SceneEngineSnapshot,
            *,
            request_id: str,
            deadline_ms: int,
        ) -> Future[SceneEngineAck]:
            self.snapshots.append((request_id, snapshot))
            future: Future[SceneEngineAck] = Future()
            self.hydrations.append(future)
            return future

    engine = _PendingHydrateEngine()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        _Projection(),
        request_ids=("hydrate-1", "hydrate-2"),
    )
    controller.start_engine()

    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, True)

    assert engine.outputs == []
    first_request, first_snapshot = engine.snapshots[0]
    engine.hydrations[0].set_result(
        engine._ack(first_request, first_snapshot.sequence, first_snapshot.document.revision)
    )

    assert len(engine.snapshots) == 2
    assert dict(engine.snapshots[1][1].output_enabled)[BusId.VIRTUAL_CAMERA]
    assert engine.outputs == []
    second_request, second_snapshot = engine.snapshots[1]
    engine.hydrations[1].set_result(
        engine._ack(second_request, second_snapshot.sequence, second_snapshot.document.revision)
    )
    assert controller.applied_scenes == controller.desired_scenes


def test_rejected_hydration_preserves_the_native_error_code(request) -> None:
    class _RejectingHydrateEngine(_Engine):
        def hydrate(
            self,
            snapshot: SceneEngineSnapshot,
            *,
            request_id: str,
            deadline_ms: int,
        ) -> Future[SceneEngineAck]:
            self.snapshots.append((request_id, snapshot))
            return _completed(
                SceneEngineAck(
                    request_id=request_id,
                    session_id=self.session_id,
                    process_generation=self.generation,
                    sequence=snapshot.sequence,
                    document_revision=snapshot.document.revision,
                    applied=False,
                    error_code="source_unavailable",
                    error_message="sensitive native detail",
                )
            )

    engine = _RejectingHydrateEngine()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        _Projection(),
        request_ids=("hydrate",),
    )
    errors: list[str] = []
    controller.engine_error.connect(errors.append)

    controller.start_engine()

    assert controller.engine_ready
    assert not controller.hydration_in_progress
    assert controller.applied_scenes == ()
    assert controller.last_engine_error_code == "source_unavailable"
    assert errors == ["Scene engine hydrate rejected (source_unavailable)"]
    assert "sensitive" not in errors[0]


def test_rejected_output_preserves_the_native_error_code(request) -> None:
    class _RejectingOutputEngine(_Engine):
        def set_output_enabled(
            self,
            bus_id: BusId,
            enabled: bool,
            *,
            request_id: str,
            sequence: int,
            deadline_ms: int,
        ) -> Future[SceneEngineAck]:
            self.outputs.append((request_id, bus_id, enabled))
            return _completed(
                SceneEngineAck(
                    request_id=request_id,
                    session_id=self.session_id,
                    process_generation=self.generation,
                    sequence=sequence,
                    document_revision=self.snapshots[-1][1].document.revision,
                    applied=False,
                    error_code="media_graph_stopped",
                    error_message="sensitive native detail",
                )
            )

    engine = _RejectingOutputEngine()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        _Projection(),
        request_ids=("hydrate", "output"),
    )
    errors: list[str] = []
    controller.engine_error.connect(errors.append)
    controller.start_engine()

    controller.set_output_enabled(BusId.VIRTUAL_CAMERA, True)

    # The emitted signal is the durable surface: last_engine_error_code is
    # transient and a later successful command clears it.
    assert errors == ["Scene engine output rejected (media_graph_stopped)"]
    assert "sensitive" not in errors[0]


def test_failed_preparation_cancels_its_native_resource(request) -> None:
    class _FailingPrepareEngine(_Engine):
        def prepare_scene(
            self,
            bus_id: BusId,
            scene_id: str,
            *,
            transition: TransitionSpec,
            document_revision: int,
            request_id: str,
            sequence: int,
            deadline_ms: int,
            content_media_epoch: int | None = None,
            content_source_kind: ContentSourceKind = ContentSourceKind.FRAMES,
        ) -> Future[ScenePreparation]:
            assert deadline_ms > 0
            assert document_revision >= 0
            self.preparations.append((request_id, bus_id, scene_id, sequence))
            return _failed(RuntimeError("synthetic preparation timeout"))

    projection = _Projection()
    engine = _FailingPrepareEngine()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        projection,
        request_ids=("hydrate", "initial-window-replay", "prepare-media", "prepare-vcam"),
    )
    errors: list[str] = []
    controller.engine_error.connect(errors.append)
    controller.start_engine()

    projection.set_type("image")

    assert set(engine.cancelled) >= {"prepare-media", "prepare-vcam"}
    assert errors == [
        "Scene engine prepare failed (unexpected_engine_response)",
        "Scene engine prepare failed (unexpected_engine_response)",
        "Scene engine prepare failed (unexpected_engine_response)",
    ]
    assert controller.desired_scene(BusId.EDITOR) == CONTENT_SCENE_ID
    assert controller.applied_scene(BusId.EDITOR) == CAMERA_SCENE_ID


def test_rejected_preparation_preserves_the_native_error_code(request) -> None:
    class _RejectingPrepareEngine(_Engine):
        def prepare_scene(
            self,
            bus_id: BusId,
            scene_id: str,
            *,
            transition: TransitionSpec,
            document_revision: int,
            request_id: str,
            sequence: int,
            deadline_ms: int,
            content_media_epoch: int | None = None,
            content_source_kind: ContentSourceKind = ContentSourceKind.FRAMES,
        ) -> Future[ScenePreparation]:
            self.preparations.append((request_id, bus_id, scene_id, sequence, transition))
            return _failed(SceneEngineCommandRejectedError("source_unavailable"))

    engine = _RejectingPrepareEngine()
    projection = _Projection()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        projection,
        request_ids=("hydrate", "initial-window-replay", "prepare-media", "prepare-vcam"),
    )
    errors: list[str] = []
    controller.engine_error.connect(errors.append)
    controller.start_engine()

    projection.set_type("image")

    assert controller.last_engine_error_code == "source_unavailable"
    assert errors == [
        "Scene engine prepare rejected (source_unavailable)",
        "Scene engine prepare rejected (source_unavailable)",
        "Scene engine prepare rejected (source_unavailable)",
    ]
    assert set(engine.cancelled) >= {"prepare-media", "prepare-vcam"}


def test_cancelled_preparation_does_not_publish_a_sticky_engine_error(request) -> None:
    class _CancelledPrepareEngine(_Engine):
        def prepare_scene(
            self,
            bus_id: BusId,
            scene_id: str,
            *,
            transition: TransitionSpec,
            document_revision: int,
            request_id: str,
            sequence: int,
            deadline_ms: int,
            content_media_epoch: int | None = None,
            content_source_kind: ContentSourceKind = ContentSourceKind.FRAMES,
        ) -> Future[ScenePreparation]:
            return _failed(CancelledError())

    engine = _CancelledPrepareEngine()
    projection = _Projection()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        projection,
        request_ids=("hydrate", "prepare-media", "prepare-vcam"),
    )
    errors: list[str] = []
    controller.engine_error.connect(errors.append)
    controller.start_engine()

    projection.set_type("image")

    assert controller.last_engine_error_code == ""
    assert errors == []


def test_rejected_take_keeps_applied_scene_and_reports_sanitized_error(request) -> None:
    class _RejectingEngine(_Engine):
        def take_prepared(
            self,
            preparation: ScenePreparation,
            *,
            request_id: str,
            sequence: int,
            deadline_ms: int,
        ) -> Future[SceneEngineAck]:
            return _completed(
                SceneEngineAck(
                    request_id=request_id,
                    session_id=self.session_id,
                    process_generation=self.generation,
                    sequence=sequence,
                    document_revision=preparation.document_revision,
                    applied=False,
                    error_code="source_unavailable",
                    error_message="rtsp://operator:secret@camera.local/stream",
                )
            )

    projection = _Projection()
    engine = _RejectingEngine()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        projection,
        request_ids=(
            "hydrate",
            "prepare-program",
            "take-program",
            "prepare-media",
            "take-media",
        ),
    )
    errors: list[str] = []
    controller.engine_error.connect(errors.append)
    controller.start_engine()

    projection.set_type("image")

    assert controller.desired_scene(BusId.EDITOR) == CONTENT_SCENE_ID
    assert controller.applied_scene(BusId.EDITOR) == CAMERA_SCENE_ID
    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == CAMERA_SCENE_ID
    assert errors == [
        "Scene engine take rejected (source_unavailable)",
        "Scene engine take rejected (source_unavailable)",
        "Scene engine take rejected (source_unavailable)",
    ]
    assert "secret" not in errors[0]


def test_scene_take_waits_for_ptz_positioning_before_cutting(request) -> None:
    projection = _Projection()
    engine = _Engine()
    ptz = _PtzExecutor()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        projection,
        request_ids=(
            "hydrate",
            "prepare-program",
            "take-program",
            "prepare-media",
            "take-media",
        ),
        document=_document_with_ptz_action(PtzTimeoutPolicy.KEEP_CURRENT),
        ptz=ptz,
    )
    events: list[ScenePtzEvent] = []
    controller.ptz_event.connect(events.append)
    controller.start_engine()

    projection.set_type("image")

    assert ptz.calls == [(DEFAULT_CAMERA_SOURCE_ID, "preset-wide", 2500)]
    assert len(engine.takes) == 0
    assert controller.applied_scene(BusId.EDITOR) == CAMERA_SCENE_ID
    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == CAMERA_SCENE_ID

    ptz.futures[0].set_result(_ptz_result(PtzRecallStatus.SUCCEEDED))

    assert len(engine.takes) == 3  # program, projection, editor
    assert controller.applied_scene(BusId.EDITOR) == CONTENT_SCENE_ID
    assert events[0].result.succeeded


@pytest.mark.parametrize("status", [PtzRecallStatus.SUCCEEDED, PtzRecallStatus.FAILED])
def test_replaced_video_ptz_batch_cannot_take_or_block_the_next_presentation(
    request,
    status: PtzRecallStatus,
) -> None:
    class _CancellingPtzExecutor(_PtzExecutor):
        def cancel(self, future):
            super().cancel(future)
            future.cancel()

    projection = _Projection()
    engine = _Engine()
    ptz = _CancellingPtzExecutor()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        projection,
        request_ids=(),
        document=_document_with_ptz_action(PtzTimeoutPolicy.KEEP_CURRENT),
        ptz=ptz,
    )
    errors: list[str] = []
    controller.engine_error.connect(errors.append)
    controller.start_engine()
    projection.set_type("video")
    _deliver_controller_results(controller)
    obsolete_request_id = engine.preparations[0][0]
    projection.set_type("image")

    ptz.futures[0].set_result(_ptz_result(status))

    assert len(ptz.futures) == 2
    assert engine.cancelled == [obsolete_request_id]
    assert engine.preparation_content_media_epochs == [1, projection.session_id]
    assert engine.preparation_content_source_kinds == [
        ContentSourceKind.NATIVE_MEDIA, ContentSourceKind.FRAMES,
    ]
    assert engine.takes == []
    assert errors == []

    ptz.futures[1].set_result(_ptz_result(PtzRecallStatus.SUCCEEDED))

    assert len(engine.takes) == 3
    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == CONTENT_SCENE_ID
    assert errors == []


@pytest.mark.parametrize("status", [PtzRecallStatus.SUCCEEDED, PtzRecallStatus.FAILED])
def test_ptz_event_can_return_to_idle_without_leaving_a_pending_video_take(
    request,
    status: PtzRecallStatus,
) -> None:
    projection = _Projection()
    engine = _Engine()
    ptz = _PtzExecutor()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        projection,
        request_ids=(),
        document=_document_with_ptz_action(PtzTimeoutPolicy.KEEP_CURRENT),
        ptz=ptz,
    )
    errors: list[str] = []
    controller.engine_error.connect(errors.append)
    controller.ptz_event.connect(lambda _event: projection.set_type("idle"))
    controller.start_engine()
    projection.set_type("video")
    _deliver_controller_results(controller)

    ptz.futures[0].set_result(_ptz_result(status))

    assert engine.takes == []
    assert controller._pending == {}
    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == CAMERA_SCENE_ID
    assert controller.desired_scene(BusId.VIRTUAL_CAMERA) == CAMERA_SCENE_ID
    assert errors == []


def test_manual_ptz_motion_is_scaled_stopped_and_can_store_a_preset(request) -> None:
    projection = _Projection()
    engine = _Engine()
    ptz = _PtzExecutor()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        projection,
        request_ids=(),
        document=_document_with_ptz_action(PtzTimeoutPolicy.KEEP_CURRENT),
        ptz=ptz,
    )

    moved = controller.move_camera(
        DEFAULT_CAMERA_SOURCE_ID,
        pan=-1.0,
        tilt=0.5,
        speed=0.4,
    ).result()
    stopped = controller.stop_camera(DEFAULT_CAMERA_SOURCE_ID).result()
    stored = controller.store_camera_preset("preset-wide").result()

    assert moved.succeeded and stopped.succeeded and stored.succeeded
    assert ptz.moves == [(DEFAULT_CAMERA_SOURCE_ID, -0.4, 0.2, 0.0)]
    assert ptz.stops == [DEFAULT_CAMERA_SOURCE_ID]
    assert ptz.stored == ["preset-wide"]


def test_keep_current_ptz_policy_blocks_take_on_failure(request) -> None:
    projection = _Projection()
    engine = _Engine()
    ptz = _PtzExecutor()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        projection,
        request_ids=(
            "hydrate", "initial-window-replay",
            "prepare-program",
            "prepare-media",
            "take-media",
        ),
        document=_document_with_ptz_action(PtzTimeoutPolicy.KEEP_CURRENT),
        ptz=ptz,
    )
    errors: list[str] = []
    controller.engine_error.connect(errors.append)
    controller.start_engine()
    projection.set_type("image")

    ptz.futures[0].set_result(
        _ptz_result(PtzRecallStatus.TIMED_OUT, "ptz_recall_timeout")
    )

    assert len(engine.takes) == 2  # projection took; the program stayed blocked
    assert engine.cancelled == ["prepare-program"]
    assert controller.applied_scene(BusId.EDITOR) == CONTENT_SCENE_ID
    assert controller.applied_scene(BusId.VIRTUAL_CAMERA) == CAMERA_SCENE_ID
    assert errors == ["Scene PTZ recall blocked Take (ptz_recall_timeout)"]


def test_take_anyway_ptz_policy_cuts_after_failure(request) -> None:
    projection = _Projection()
    engine = _Engine()
    ptz = _PtzExecutor()
    _documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        projection,
        request_ids=(
            "hydrate",
            "prepare-program",
            "take-program",
            "prepare-media",
            "take-media",
        ),
        document=_document_with_ptz_action(PtzTimeoutPolicy.TAKE_ANYWAY),
        ptz=ptz,
    )
    controller.start_engine()
    projection.set_type("image")

    ptz.futures[0].set_result(
        _ptz_result(PtzRecallStatus.FAILED, "ptz_authentication_failed")
    )

    assert len(engine.takes) == 3  # program, projection, editor
    assert controller.applied_scene(BusId.EDITOR) == CONTENT_SCENE_ID


def test_document_change_cancels_in_flight_ptz_and_native_preparation(request) -> None:
    projection = _Projection()
    engine = _Engine()
    ptz = _PtzExecutor()
    documents, _runtime, controller = _runtime_controller(
        request,
        engine,
        projection,
        request_ids=(
            "hydrate", "initial-window-replay",
            "prepare-program",
            "rehydrate",
        ),
        document=_document_with_ptz_action(PtzTimeoutPolicy.KEEP_CURRENT),
        ptz=ptz,
    )
    controller.start_engine()
    projection.set_type("image")

    documents.rename_scene(CAMERA_SCENE_ID, "Renamed camera")

    assert ptz.cancelled == [ptz.futures[0]]
    assert engine.cancelled == ["prepare-program"]
    assert len(engine.snapshots) == 2


def test_projection_and_program_can_show_different_scenes(request) -> None:
    # The point of the whole two-output change: the room's screen and the virtual
    # camera are routed independently.
    engine = _Engine()
    _documents, runtime, controller = _runtime_controller(
        request,
        engine, _Projection(), request_ids=("hydrate",)
    )
    controller.start_engine()

    # both differ from the shared starting default, so both really move
    controller.take_scene(BusId.VIRTUAL_CAMERA, CONTENT_SCENE_ID)
    controller.take_scene(BusId.MEDIA_WINDOWS, CONTENT_CAMERA_PIP_SCENE_ID)

    assert controller.desired_scene(BusId.VIRTUAL_CAMERA) == CONTENT_SCENE_ID
    assert controller.desired_scene(BusId.MEDIA_WINDOWS) == CONTENT_CAMERA_PIP_SCENE_ID
    # each output holds its own runtime selection
    assert runtime.state.output(BusId.VIRTUAL_CAMERA).base_scene_id == CONTENT_SCENE_ID
    assert (
        runtime.state.output(BusId.MEDIA_WINDOWS).base_scene_id
        == CONTENT_CAMERA_PIP_SCENE_ID
    )
    # and each was prepared on its own bus
    prepared = {bus_id: scene_id for _id, bus_id, scene_id, *_ in engine.preparations}
    assert prepared[BusId.VIRTUAL_CAMERA] == CONTENT_SCENE_ID
    assert prepared[BusId.MEDIA_WINDOWS] == CONTENT_CAMERA_PIP_SCENE_ID


def test_each_output_keeps_its_own_base_scene_across_a_save(request) -> None:
    from solin.core.scenes.runtime import SceneRuntimeState

    _documents, runtime, controller = _runtime_controller(
        request, _Engine(), _Projection(), request_ids=(),
    )
    controller.select_scene(BusId.MEDIA_WINDOWS, CONTENT_SCENE_ID)
    controller.select_scene(BusId.VIRTUAL_CAMERA, CAMERA_SCENE_ID)
    restored = SceneRuntimeState.from_record(runtime.state.to_record())
    assert restored.output(BusId.MEDIA_WINDOWS).base_scene_id == CONTENT_SCENE_ID
    assert restored.output(BusId.VIRTUAL_CAMERA).base_scene_id == CAMERA_SCENE_ID


def test_content_is_playing_tracks_what_the_content_channel_carries(request) -> None:
    """Idle media never fills the foreground content channel."""
    projection = _Projection()
    _, _, controller = _runtime_controller(
        request,
        _Engine(), projection, request_ids=("r1",)
    )

    assert controller.content_is_playing is False

    projection.set_type("video")
    assert controller.content_is_playing is True

    projection.set_type("idle")
    assert controller.content_is_playing is False

    # Idle is shared through its own source while Media stays transparent.
    projection.idle_media_path = "loop.mp4"
    assert controller.content_is_playing is False


@pytest.mark.parametrize("bus_id", DELIVERY_BUSES)
def test_media_can_be_base_and_explicit_return_without_an_immediate_take(request, bus_id):
    projection, engine = _Projection(), _Engine()
    _documents, runtime, controller = _runtime_controller(request, engine, projection, request_ids=())
    controller.select_scene(bus_id, CONTENT_SCENE_ID)
    controller.start_engine()
    projection.set_type("image")
    _deliver_controller_results(controller)
    takes = tuple(engine.takes)
    controller.set_return_scene(bus_id, CONTENT_SCENE_ID)
    assert tuple(engine.takes) == takes
    assert runtime.state.output(bus_id).base_scene_id == CONTENT_SCENE_ID
    engine.preparations.clear()
    engine.preparation_content_source_kinds.clear()
    projection.set_type("idle")
    assert controller.desired_scene(bus_id) == CONTENT_SCENE_ID
    assert controller.applied_scene(bus_id) == CONTENT_SCENE_ID
    assert any(bus == bus_id for _, bus, *_ in engine.preparations)
    assert all(kind is ContentSourceKind.IDLE for kind in engine.preparation_content_source_kinds)


@pytest.mark.parametrize("bus_id", DELIVERY_BUSES)
@pytest.mark.parametrize("resume_content", [False, True])
def test_manual_camera_selection_only_returns_to_a_after_content_resumes(request, bus_id, resume_content):
    projection = _Projection()
    _documents, runtime, controller = _runtime_controller(request, _Engine(), projection, request_ids=())
    controller.select_scene(bus_id, NO_SIGNAL_SCENE_ID)
    other_bus = next(bus for bus in DELIVERY_BUSES if bus != bus_id)
    other_base = runtime.state.output(other_bus)
    projection.set_type("image")
    controller.select_scene(bus_id, CAMERA_SCENE_ID)
    if resume_content:
        controller.select_scene(bus_id, CONTENT_CAMERA_PIP_SCENE_ID)
    projection.set_type("idle")
    assert controller.desired_scene(bus_id) == (NO_SIGNAL_SCENE_ID if resume_content else CAMERA_SCENE_ID)
    assert runtime.state.output(other_bus) == other_base


@pytest.mark.parametrize("deleted_bus", DELIVERY_BUSES)
def test_delete_live_scene_only_moves_outputs_referencing_it(request, deleted_bus):
    _documents, runtime, controller = _runtime_controller(request, _Engine(), _Projection(), request_ids=())
    other_bus = next(bus for bus in DELIVERY_BUSES if bus != deleted_bus)
    controller.select_scene(deleted_bus, NO_SIGNAL_SCENE_ID)
    controller.select_scene(other_bus, CONTENT_SCENE_ID)
    if deleted_bus is BusId.VIRTUAL_CAMERA:
        controller.set_output_enabled(BusId.VIRTUAL_CAMERA, True)
    else:
        controller.set_window_targets((OutputWindowTarget(
            bus_id=BusId.MEDIA_WINDOWS, target_id="media-window", screen_id="primary",
            native_handle=123, x=0, y=0, width=640, height=360, device_pixel_ratio=1.0,
        ),))
    before = runtime.state.output(other_bus)
    assert controller.program_scene_is_live(NO_SIGNAL_SCENE_ID)
    with pytest.raises(SceneValidationError, match="live scene requires"):
        controller.delete_scene(NO_SIGNAL_SCENE_ID)
    controller.delete_scene(NO_SIGNAL_SCENE_ID, live_replacement_scene_id=CAMERA_SCENE_ID)
    assert controller.desired_scene(deleted_bus) == CAMERA_SCENE_ID
    assert runtime.state.output(other_bus) == before


def test_idle_config_confirmation_prepares_idle_at_same_scene_and_epoch(request):
    from solin.core.projection.application import ProjectionSession

    class OrderedEngine(_PendingIdleEngine):
        def __init__(self):
            super().__init__()
            self.presentation_commands = []

        def set_content_presentation(self, epoch, **options):
            self.presentation_commands.append(("canonical", epoch))
            return super().set_content_presentation(epoch, **options)

        def prepare_scene(self, bus_id, scene_id, **options):
            self.presentation_commands.append(("prepare", bus_id))
            return super().prepare_scene(bus_id, scene_id, **options)

    session, engine = ProjectionSession(), OrderedEngine()
    _documents, _runtime, controller = _runtime_controller(request, engine, session, request_ids=())
    for bus in DELIVERY_BUSES:
        controller.select_scene(bus, CONTENT_SCENE_ID)
    controller.start_engine()
    epoch = session.presentation_session_id
    controller.request_idle_media("next.mp4")
    assert engine.presentation_commands == []
    engine.finish_idle(0)
    _deliver_controller_results(controller)
    assert session.presentation_session_id == epoch
    assert engine.presentation_commands[0] == ("canonical", epoch)
    assert len(engine.preparations) == 3
    assert engine.preparation_content_media_epochs == [epoch] * 3
    assert engine.preparation_content_source_kinds == [ContentSourceKind.IDLE] * 3
    assert all(scene == CONTENT_SCENE_ID for _, _, scene, *_ in engine.preparations)
    assert all(controller.applied_scene(bus) == CONTENT_SCENE_ID for bus in DELIVERY_BUSES)


@pytest.mark.parametrize("mode", list(SolinContentMode))
@pytest.mark.parametrize("error", ["idle_media_unavailable", "idle_media_invalid", "media_unavailable"])
def test_only_presentation_idle_errors_report_idle_failure(request, mode, error):
    engine = _Engine()
    document = _document()
    source = SourceDefinition(
        id="health-content", kind=SourceKind.SOLIN_CONTENT, name="Content",
        configuration=SolinContentConfig(mode=mode),
    )
    document = replace(document, sources=document.sources + (source,))
    _documents, _runtime, controller = _runtime_controller(request, engine, _Projection(), request_ids=(), document=document)
    controller.start_engine()
    failures = []
    controller.idle_media_failed.connect(failures.append)
    engine.listener(SourceHealthEvent(
        source_id=source.id, status=SourceHealthStatus.FAILED, error_code=error,
    ))
    _deliver_controller_results(controller)
    assert failures == ([error] if mode is SolinContentMode.PRESENTATION and error.startswith("idle_") else [])


def test_profile_hydration_and_round_trip_keep_each_output_base(scene_workspace_factory, request, tmp_path):
    workspace, collection = _real_workspace(scene_workspace_factory, tmp_path)
    first_id = workspace.active_collection.id
    engine = _Engine()
    controller = SceneRuntimeController(workspace, _Projection(), engine=engine)
    request.addfinalizer(controller.close)
    controller.activate_scene_profile(collection.id)
    controller.select_scene(BusId.MEDIA_WINDOWS, CAMERA_SCENE_ID)
    controller.select_scene(BusId.VIRTUAL_CAMERA, CONTENT_SCENE_ID)
    controller.activate_scene_profile(first_id)
    controller.select_scene(BusId.MEDIA_WINDOWS, CONTENT_SCENE_ID)
    controller.select_scene(BusId.VIRTUAL_CAMERA, CAMERA_SCENE_ID)
    controller.start_engine()
    target = OutputWindowTarget(
        bus_id=BusId.MEDIA_WINDOWS, target_id="media-window", screen_id="primary",
        native_handle=123, x=0, y=0, width=640, height=360, device_pixel_ratio=1.0,
    )
    controller.set_window_targets((target,))
    for collection_id, expected in [
        (collection.id, {BusId.MEDIA_WINDOWS: CAMERA_SCENE_ID, BusId.VIRTUAL_CAMERA: CONTENT_SCENE_ID}),
        (first_id, {BusId.MEDIA_WINDOWS: CONTENT_SCENE_ID, BusId.VIRTUAL_CAMERA: CAMERA_SCENE_ID}),
    ]:
        controller.activate_scene_profile(collection_id)
        _deliver_controller_results(controller)
        snapshot = engine.snapshots[-1][1]
        assert snapshot.window_targets == (target,)
        assert dict(snapshot.render_enabled)[BusId.MEDIA_WINDOWS]
        for bus, scene in expected.items():
            assert dict(snapshot.active_scenes)[bus] == scene
            assert controller.runtime.state.output(bus).base_scene_id == scene
            assert controller.applied_scene(bus) == scene


def test_fresh_profile_has_independent_initial_routes_without_configured_camera(scene_workspace_factory, request, tmp_path):
    workspace, _collection = _real_workspace(scene_workspace_factory, tmp_path)
    controller = SceneRuntimeController(workspace, _Projection())
    request.addfinalizer(controller.close)
    assert [scene.id for scene in controller.document.scenes] == [CONTENT_SCENE_ID, CAMERA_SCENE_ID]
    assert controller.document.scene(CAMERA_SCENE_ID).layers == ()
    assert workspace.configured_cameras == ()
    assert controller.desired_scene(BusId.MEDIA_WINDOWS) == CONTENT_SCENE_ID
    assert controller.desired_scene(BusId.VIRTUAL_CAMERA) == CAMERA_SCENE_ID
    assert all(not output.enabled for output in controller.runtime.state.outputs)


def test_rejected_idle_choice_does_not_replace_a_live_content_presentation(request):
    from solin.core.projection.application import ProjectionSession

    session, engine = ProjectionSession(), _PendingIdleEngine()
    session.set_idle_media_path("current.mp4")
    _documents, _runtime, controller = _runtime_controller(request, engine, session, request_ids=())
    for bus in DELIVERY_BUSES:
        controller.select_scene(bus, CONTENT_SCENE_ID)
    controller.start_engine()
    before = tuple(engine.takes)
    controller.request_idle_media("invalid.mp4")
    engine.finish_idle(0, applied=False)
    _deliver_controller_results(controller)
    assert session.idle_media_path == "current.mp4"
    assert tuple(engine.takes) == before
    assert not engine.preparations


def test_idle_configuration_revision_supersedes_preparation_at_same_epoch(request, monkeypatch):
    from solin.core.projection.application import ProjectionSession

    session, engine = ProjectionSession(), _PendingIdleEngine()
    _documents, _runtime, controller = _runtime_controller(request, engine, session, request_ids=())
    for bus in DELIVERY_BUSES:
        controller.select_scene(bus, CONTENT_SCENE_ID)
    controller.start_engine()
    prepare = engine.prepare_scene
    future = Future()
    old_preparations = []

    def defer_first_prepare(*args, **options):
        result = prepare(*args, **options)
        if not old_preparations:
            old_preparations.append(result.result())
            return future
        return result

    monkeypatch.setattr(engine, "prepare_scene", defer_first_prepare)
    epoch = session.presentation_session_id
    controller.request_idle_media("first.mp4")
    engine.finish_idle(0)
    _deliver_controller_results(controller)
    old = old_preparations[0]
    assert controller._pending[old.bus_id].idle_revision == engine.idle_requests[0][0].revision
    controller.request_idle_media("latest.mp4")
    engine.finish_idle(1)
    _deliver_controller_results(controller)
    future.set_result(old)
    _deliver_controller_results(controller)
    assert session.presentation_session_id == epoch
    assert old.request_id in engine.cancelled
    assert all(prepared.preparation_token != old.preparation_token for _, prepared in engine.takes)
    assert len(engine.takes) == 3
    assert engine.preparation_content_source_kinds == [ContentSourceKind.IDLE] * 4
    assert session.idle_media_path == "latest.mp4"


def test_windows_custom_size_alias_queries_current_selector_once(request, monkeypatch):
    import sys

    monkeypatch.setattr(sys, "platform", "win32")

    class Engine(_Engine):
        def __init__(self):
            super().__init__()
            self.mode_future = Future()
            self.mode_calls = []

        def query_local_camera_modes(self, device_id, width, height, **_kwargs):
            self.mode_calls.append((device_id, width, height))
            return self.mode_future

    engine = Engine()
    _documents, _runtime, controller = _runtime_controller(request, engine, _Projection(), request_ids=())
    controller.start_engine()
    controller.refresh_local_cameras()
    device = replace(controller.local_cameras.devices[0], device_id="Current label:USB-DEVICE",
                     resolution_ranges=(LocalVideoResolutionRange(
                         CameraMediaType.RAW, "NV12", 640, 1920, 16, 480, 1080, 8,
                     ),))
    controller._set_local_cameras(replace(controller.local_cameras, devices=(device,)))
    first = controller.query_local_camera_modes("Previous label:usb-device", 800, 600)
    assert controller.query_local_camera_modes(device.device_id, 800, 600) is first
    assert engine.mode_calls == [(device.device_id, 800, 600)]
    queried = replace(device, formats=(replace(device.formats[0], width=800, height=600),), resolution_ranges=())
    engine.mode_future.set_result(LocalCameraDiscovery(True, True, 1, (queried,)))
    _deliver_controller_results(controller)
    assert first.result().devices == (queried,)
    assert queried.formats[0] in controller.local_cameras.devices[0].formats
    assert controller.query_local_camera_modes("USB-DEVICE", 800, 600).result() == first.result()
    assert len(engine.mode_calls) == 1


def test_a_part_scene_takes_both_outputs_and_leaving_it_puts_them_back(request) -> None:
    documents, runtime, controller = _runtime_controller(request, _Engine(), _Projection(), request_ids=())
    projection, program = BusId.MEDIA_WINDOWS, BusId.VIRTUAL_CAMERA
    runtime.select_scene(projection, CAMERA_SCENE_ID)
    runtime.take_scene(program, CONTENT_CAMERA_PIP_SCENE_ID)  # the program pinned by hand
    documents.set_scene_part(NO_SIGNAL_SCENE_ID, True)
    assert controller.document.scene(NO_SIGNAL_SCENE_ID).part

    # Clicked on the projection only: both outputs take the part scene.
    controller.select_scene(projection, NO_SIGNAL_SCENE_ID)
    assert [runtime.state.output(bus).base_scene_id for bus in DELIVERY_BUSES] == [NO_SIGNAL_SCENE_ID] * 2

    # Another scene on the program: the projection goes back too, in its earlier mode.
    controller.select_scene(program, CAMERA_SCENE_ID)
    assert runtime.state.output(program).base_scene_id == CAMERA_SCENE_ID
    assert runtime.state.output(projection).base_scene_id == CAMERA_SCENE_ID
    assert runtime.state.output(projection).mode is OutputMode.AUTO

    # Back to the part, and this time leaving from the projection: the program returns pinned.
    controller.select_scene(program, NO_SIGNAL_SCENE_ID)
    controller.select_scene(projection, CONTENT_SCENE_ID)
    assert runtime.state.output(program).base_scene_id == CAMERA_SCENE_ID
    assert runtime.state.output(projection).base_scene_id == CONTENT_SCENE_ID


def test_scene_part_flag_round_trips_and_stays_out_of_ordinary_scenes() -> None:
    from solin.core.scenes.model import SceneDefinition

    plain = SceneDefinition(id="s1", name="Camera")
    part = replace(plain, part=True)
    assert "part" not in plain.to_record()
    assert part.to_record()["part"] is True
    assert SceneDefinition.from_record(part.to_record()).part is True
    assert SceneDefinition.from_record(plain.to_record()).part is False
