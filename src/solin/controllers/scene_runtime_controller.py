from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import CancelledError, Future
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Protocol, cast

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot

from solin.core.media.camera_identity import local_camera_device_key
from solin.core.projection.application import projection_presentation_type
from solin.core.scenes.application import SceneDocumentChange, SceneDocumentService
from solin.core.scenes.camera_discovery_process import CAMERA_DISCOVERY_DEADLINE_MS
from solin.core.scenes.composition import analyze_scene_compositions
from solin.core.scenes.engine import (
    DEFAULT_ENGINE_STARTUP_DEADLINE_MS,
    SCENE_THUMBNAILS_CHANNEL,
    THUMBNAIL_FEED_CLOSING,
    EngineHealthEvent,
    FrameChannelDescriptor,
    FrameEgressReadyEvent,
    LocalCameraDiscovery,
    LocalCameraModeQuery,
    MediaPlaybackEvent,
    MediaPreviewUnavailableEvent,
    MediaPresentationReadyEvent,
    MediaTrackSelectedEvent,
    OutputHealthEvent,
    OutputWindowTarget,
    ProgramRecordingEvent,
    MeetingAudioLevelsEvent,
    MeetingOutputEvent,
    SceneEngine,
    SceneEngineAck,
    SceneEngineCapabilities,
    SceneEngineEvent,
    SceneEngineSnapshot,
    SceneEngineStatus,
    ScenePreparation,
    SceneSourcePreview,
    SourceHealthEvent,
    SourceHealthStatus,
    WindowOutputBus,
    WindowTargetLostEvent,
    camera_still_camera_id,
    scene_engine_graph_signature,
)
from solin.core.scenes.media_control import ContentSourceKind
from solin.core.scenes.idle import IdleScreenState
from solin.core.scenes.model import (
    SolinContentConfig,
    SolinContentMode,
    DELIVERY_BUSES,
    AUTOMATIC_MEDIA_CATEGORIES,
    BusId,
    ContentCategory,
    OutputMode,
    PtzBinding,
    SceneDocument,
    SceneLayer,
    SceneValidationError,
    TransitionKind,
    TransitionSpec,
    new_identity,
)
from solin.core.scenes.model import (
    LocalCameraConfig,
    PtzTimeoutPolicy,
    RecallPtzPresetAction,
    RtspCameraConfig,
    ViscaIpPtzBinding,
    ViscaSerialPtzBinding,
)
from solin.core.scenes.ptz import (
    PendingCameraPreset,
    PtzControlKind,
    PtzControlResult,
    PtzRecallExecutor,
    PtzRecallResult,
    PtzRecallStatus,
)
from solin.core.scenes.process_engine import (
    SceneEngineCommandRejectedError,
    SceneEngineNotReadyError,
    SceneEngineProcessError,
    SceneEngineProtocolError,
    SceneEngineRequestTimeoutError,
)
from solin.core.scenes.runtime import SceneRuntimeService, SceneRuntimeState
from solin.core.scenes.output_health import OutputHealth, OutputHealthStatus
from solin.core.scenes.workspace import (
    SceneWorkspaceActivation,
    SceneWorkspaceChange,
    SceneWorkspaceChangeKind,
    SceneWorkspaceService,
)

if TYPE_CHECKING:
    from solin.core.media.camera_device_notifications import CameraDeviceSubscription


_START_DEADLINE_MS = DEFAULT_ENGINE_STARTUP_DEADLINE_MS
_HYDRATE_DEADLINE_MS = 12000
_PREPARE_DEADLINE_MS = 1500
_TAKE_DEADLINE_MS = 1000
_OUTPUT_LIFECYCLE_DEADLINE_MS = 10000
_LAYER_GEOMETRY_DEADLINE_MS = 500
_IDLE_DEADLINE_MS = 5000
_CANONICAL_CONTENT_RETRY_INITIAL_MS = 250
_CANONICAL_CONTENT_RETRY_MAX_MS = 2000
_THUMBNAIL_FEED_RETRY_MS = 1000

log = logging.getLogger(__name__)

_CATEGORY_BY_PROJECTION_TYPE = {
    "idle": ContentCategory.IDLE,
    "image": ContentCategory.IMAGE,
    "video": ContentCategory.VIDEO,
    "timer": ContentCategory.TIMER,
    "browser": ContentCategory.BROWSER,
    "obs_stream": ContentCategory.EXTERNAL_STREAM,
    # A Part item: its own scene is taken by PartProjectionController; no media scene.
    "part": ContentCategory.IDLE,
}
# How long past a transition's nominal duration its outgoing scene still counts
# as on air: the engine starts it once the take is acknowledged.
_OUTGOING_SCENE_MARGIN_MS = 250


class ProjectionStateSource(Protocol):
    @property
    def state(self) -> Mapping[str, Any]: ...

    @property
    def idle_media_path(self) -> str: ...

    def set_idle_media_path(self, path: str) -> None: ...

    def subscribe(self, listener: Callable[[], None]) -> Callable[[], None]: ...


@dataclass(frozen=True, slots=True)
class _PendingTake:
    scene_id: str
    prepare_request_id: str
    prepare_sequence: int
    document_revision: int
    content_presentation_id: int | None = None
    automatic_video_epoch: int | None = None
    content_source_kind: ContentSourceKind = ContentSourceKind.FRAMES
    content_demand_revision: int = 0
    idle_revision: int | None = None
    frame_ingress: FrameChannelDescriptor | None = None
    take_request_id: str = ""
    take_sequence: int = -1


@dataclass(frozen=True, slots=True)
class ScenePtzEvent:
    bus_id: BusId
    scene_id: str
    camera_source_id: str
    preset_id: str
    policy: PtzTimeoutPolicy
    result: PtzRecallResult


@dataclass(frozen=True, slots=True)
class _PtzActionContext:
    bus_id: BusId
    expected: _PendingTake
    preparation: ScenePreparation
    action: RecallPtzPresetAction
    camera_source_id: str
    future: Future[PtzRecallResult]


@dataclass(slots=True)
class _PendingPtzBatch:
    expected: _PendingTake
    preparation: ScenePreparation
    remaining: set[Future[PtzRecallResult]]
    blocking_error_codes: list[str]


@dataclass(frozen=True, slots=True)
class _PendingProfileActivation:
    request_id: str
    snapshot: SceneEngineSnapshot
    activation: SceneWorkspaceActivation
    source_health: dict[str, SourceHealthEvent] = field(
        default_factory=dict, compare=False, repr=False,
    )


@dataclass(frozen=True, slots=True)
class _PendingLayerGeometry:
    request_id: str
    sequence: int
    document_revision: int
    scene_id: str
    layer: SceneLayer
    committed: bool
    retry_count: int


@dataclass(frozen=True, slots=True)
class _PendingWindowTargets:
    request_id: str
    sequence: int
    document_revision: int
    process_generation: str
    targets: tuple[OutputWindowTarget, ...]
    may_retry: bool


@dataclass(frozen=True, slots=True)
class _AutomaticMediaSceneSelection:
    projection_session_id: int
    scene_id: str
    return_scene_id: str
    awaiting_track_selection: bool = False


@dataclass(frozen=True, slots=True)
class _CanonicalContentIdentity:
    process_generation: str
    epoch: int
    document_revision: int
    source_kind: ContentSourceKind
    idle_revision: int | None = None
    frame_ingress: FrameChannelDescriptor | None = None


@dataclass(frozen=True, slots=True)
class _PendingCanonicalContent:
    identity: _CanonicalContentIdentity
    request_id: str
    sequence: int
    demand_revision: int
    native_ready_revision: int


@dataclass(frozen=True, slots=True)
class _PendingThumbnailFeed:
    channel_id: str
    scene_ids: tuple[str, ...]
    descriptor: FrameChannelDescriptor | None
    cell_width: int
    cell_height: int
    process_generation: str
    request_id: str
    sequence: int
    on_complete: Callable[[SceneEngineAck | None], None] | None


def content_category_for_projection(state: Mapping[str, Any]) -> ContentCategory:
    state_type = projection_presentation_type(state)
    return _CATEGORY_BY_PROJECTION_TYPE.get(
        state_type,
        ContentCategory.EXTERNAL_STREAM,
    )


class SceneRuntimeController(QObject):
    """Reconciles desired, pending, and applied state without blocking Qt."""

    document_changed = Signal(object)
    desired_scenes_changed = Signal(object)
    applied_scenes_changed = Signal(object)
    # A scene finished leaving an output: its transition has run its course.
    outgoing_scenes_changed = Signal()
    engine_capabilities_changed = Signal(object)
    engine_ready_changed = Signal(bool)
    engine_event = Signal(object)
    ptz_event = Signal(object)
    engine_error = Signal(str)
    window_target_failed = Signal(object)
    media_preview_unavailable = Signal()
    transition_fallback = Signal(str)
    operational_state_changed = Signal()
    local_cameras_changed = Signal(object)
    content_ingress_demand_changed = Signal(bool)
    source_health_changed = Signal(str)
    output_health_changed = Signal(object)
    preview_scene_changed = Signal(object)
    preview_frame_changed = Signal(str, object)
    content_playing_changed = Signal(bool)
    preview_egress_changed = Signal(object)
    editor_source_preview_invalidated = Signal()
    scene_profiles_changed = Signal(object)
    runtime_changed = Signal(object)
    idle_media_applied = Signal(str)
    idle_media_failed = Signal(str)
    _async_result = Signal(object)
    _queued_async_result = Signal(object)
    _camera_devices_changed = Signal()
    _async_engine_event = Signal(object)

    def __init__(
        self,
        workspace: SceneWorkspaceService,
        projection: ProjectionStateSource,
        *,
        engine: SceneEngine | None = None,
        ptz: PtzRecallExecutor | None = None,
        request_id_factory: Callable[[], str] = new_identity,
        session_id: str | None = None,
        camera_device_notifications: Callable[[Callable[[], None]], CameraDeviceSubscription] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._workspace = workspace
        self._documents = workspace.documents
        self._runtime = workspace.runtime
        self._projection = projection
        self._engine = engine
        self._closed = False
        self._ptz = ptz
        self._request_id_factory = request_id_factory
        self._session_id = session_id or new_identity()
        self._sequence = 0
        self._engine_started = False
        self._engine_ready = False
        self._process_generation = ""
        self._hydrate_in_flight: tuple[str, SceneEngineSnapshot] | None = None
        self._hydrate_dirty = False
        self._engine_document_revision = 0
        self._idle_screen = IdleScreenState(media_path=projection.idle_media_path)
        self._idle_applied_revision = -1
        self._idle_in_flight: tuple[str, int, int, str, IdleScreenState] | None = None
        self._observed_graph_record = scene_engine_graph_signature(self._documents.document)
        self._observed_document = self._documents.document
        self._layer_geometry_in_flight: _PendingLayerGeometry | None = None
        self._queued_layer_geometry: dict[tuple[str, str], tuple[SceneLayer, bool, int]] = {}
        self._profile_activation: _PendingProfileActivation | None = None
        self._profile_idle_waiter: Future[SceneEngineAck] | None = None
        self._profile_preview_scene_id: str | None = None
        self._delete_after_profile_activation = ""
        self._committing_hydrated_profile = False
        self._last_engine_error: tuple[str, object] = ("", None)
        self._content_ingress: FrameChannelDescriptor | None = None
        self._preview_egress: FrameChannelDescriptor | None = None
        self._program_egress: FrameChannelDescriptor | None = None
        self._program_recording_required = False
        self._meeting_output_required = False
        self._preview_scene_id: str | None = None
        self._window_targets: tuple[OutputWindowTarget, ...] = ()
        self._surface_binding_id = 0
        self._last_window_targets_sequence = -1
        # A standalone MEDIA_WINDOWS target for the editor's direct-GPU preview,
        # merged with the projection targets on dispatch. Independent of the
        # projection native_presentation gate so the editor gets a GPU preview
        # even where projection stays on the app-side path.
        self._editor_preview_target: OutputWindowTarget | None = None
        self._local_cameras = _unavailable_local_cameras("engine_unavailable")
        self._source_health: dict[str, SourceHealthEvent] = {}
        self._output_health: dict[BusId, OutputHealth] = {}
        self._output_health_sequences: dict[BusId, int] = {}
        self._local_camera_request_id = ""
        self._camera_inventory_epoch = 0
        self._camera_mode_inflight: dict[tuple[str, int, int], tuple[str, Future[LocalCameraDiscovery]]] = {}
        self._camera_mode_results: dict[tuple[str, int, int], LocalCameraDiscovery] = {}
        self._local_camera_future: Future[LocalCameraDiscovery] | None = None
        self._camera_device_notifications = camera_device_notifications
        self._camera_device_subscription: CameraDeviceSubscription | None = None
        self._camera_device_notifications_attempted = False
        self._camera_devices_revision = 0
        self._camera_recovery_revision: int | None = None
        self._camera_recovery_dispatch: tuple[str, int] | None = None
        self._camera_inventory_revision = 0
        self._camera_inventory_dirty = True
        self._camera_inventory_active = False
        self._camera_refresh_timer = QTimer(self)
        self._camera_refresh_timer.setSingleShot(True)
        self._camera_refresh_timer.setInterval(250)
        self._camera_refresh_timer.timeout.connect(self._refresh_changed_camera_inventory)
        self._camera_recovery_timer = QTimer(self)
        self._camera_recovery_timer.setSingleShot(True)
        self._camera_recovery_timer.setInterval(250)
        self._camera_recovery_timer.timeout.connect(self._reconcile_changed_cameras)
        self._camera_devices_changed.connect(
            self._on_camera_devices_changed, Qt.ConnectionType.QueuedConnection,
        )
        self._automatic_media_scene_selections: dict[BusId, _AutomaticMediaSceneSelection] = {}
        # Part scenes: what each output showed before a part scene took it (scene id, mode).
        self._part_return: dict[BusId, tuple[str, OutputMode]] = {}
        self._native_track_has_video: bool | None = None
        self._ready_native_presentation: MediaPresentationReadyEvent | None = None
        self._last_projection_session_id = self._projection_session_id()
        self._pending_content_presentation_epoch: int | None = None
        self._last_content_playing = self.content_is_playing
        self._desired_scenes = self._resolve_desired_scenes()
        self._applied_scenes: tuple[tuple[BusId, str], ...] = ()
        # The scene each output is transitioning away from, with when its
        # transition ends: the audience still sees it until then.
        self._outgoing_scenes: dict[BusId, tuple[str, float]] = {}
        self._outgoing_timer = QTimer(self)
        self._outgoing_timer.setSingleShot(True)
        self._outgoing_timer.timeout.connect(self._expire_outgoing_scenes)
        # VISCA preset slots chosen for saves the document does not hold yet,
        # by pending preset id: (camera, slot). Released from executor threads.
        self._preset_slot_reservations: dict[str, tuple[str, int]] = {}
        self._preset_slot_lock = threading.Lock()
        self._pending: dict[BusId, _PendingTake] = {}
        self._waiting_native_take: tuple[ScenePreparation, _PendingTake] | None = None
        self._native_ready_revision = 0
        self._preview_rejected_native_ready_revision: int | None = None
        self._canonical_content_sent: _CanonicalContentIdentity | None = None
        self._canonical_content_in_flight: _PendingCanonicalContent | None = None
        self._canonical_content_retry_identity: _CanonicalContentIdentity | None = None
        self._canonical_content_retry_timer = QTimer(self)
        self._canonical_content_retry_timer.setSingleShot(True)
        self._canonical_content_retry_timer.timeout.connect(self._schedule_next_take)
        self._empty_content_epoch: int | None = None
        self._thumbnail_scene_ids: dict[str, tuple[str, ...]] = {}
        self._pending_thumbnail_feeds: dict[str, _PendingThumbnailFeed] = {}
        self._composition_document: SceneDocument | None = None
        self._content_scene_ids: frozenset[str] = frozenset()
        self._content_demand_revision = 0
        self._failed_takes: set[tuple[BusId, str]] = set()
        self._take_reconciliation_required: set[BusId] = set()
        self._ptz_batches: dict[BusId, _PendingPtzBatch] = {}
        self._moving_camera_bindings: dict[str, PtzBinding] = {}
        self._last_destination_enabled = self._destination_enabled()
        self._last_render_enabled = self._render_enabled()
        self._last_content_ingress_required = self._content_ingress_required()
        self._async_result.connect(self._consume_async_result)
        self._queued_async_result.connect(
            self._consume_async_result, Qt.ConnectionType.QueuedConnection,
        )
        self._async_engine_event.connect(self._consume_engine_event)
        self._unsubscribe_document = self._documents.subscribe(self._on_document_changed)
        self._unsubscribe_runtime = self._runtime.subscribe(self._on_runtime_changed)
        self._unsubscribe_workspace = workspace.subscribe(self._on_workspace_changed)
        self._unsubscribe_projection = projection.subscribe(self._on_projection_changed)
        self._unsubscribe_engine = (
            engine.subscribe(self._on_engine_event) if engine is not None else None
        )

    @property
    def documents(self) -> SceneDocumentService:
        return self._documents

    @property
    def runtime(self) -> SceneRuntimeService:
        return self._runtime

    @property
    def workspace(self) -> SceneWorkspaceService:
        return self._workspace

    @property
    def document(self) -> SceneDocument:
        return self._documents.document

    @property
    def desired_scenes(self) -> tuple[tuple[BusId, str], ...]:
        return self._desired_scenes

    @property
    def applied_scenes(self) -> tuple[tuple[BusId, str], ...]:
        return self._applied_scenes

    @property
    def engine_configured(self) -> bool:
        return self._engine is not None

    @property
    def ptz_controls_available(self) -> bool:
        return callable(getattr(self._ptz, "move", None)) and callable(
            getattr(self._ptz, "stop", None)
        )

    @property
    def engine_ready(self) -> bool:
        return self._engine_ready

    @property
    def native_window_routing_ready(self) -> bool:
        """Whether native windows have an applied graph they can keep presenting."""
        return self._engine_ready and len(self._applied_scenes) == len(BusId)

    @property
    def local_cameras(self) -> LocalCameraDiscovery:
        return self._local_cameras

    @property
    def local_cameras_pending(self) -> bool:
        return bool(self._local_camera_request_id)

    def source_health(self, source_id: str) -> SourceHealthEvent | None:
        return self._source_health.get(source_id)

    def output_health(self, bus_id: BusId) -> OutputHealth:
        return self._output_health.get(bus_id, OutputHealth())

    def _set_output_health(self, bus_id: BusId, state: OutputHealth) -> None:
        if self.output_health(bus_id) != state:
            self._output_health[bus_id] = state
            self.output_health_changed.emit(bus_id)

    def _expect_output_health(
        self, bus_id: BusId, enabled: bool, sequence: int | None = None,
    ) -> None:
        # Retire the old request even when the new command must wait for hydration.
        self._output_health_sequences.pop(bus_id, None)
        if sequence is not None:
            self._output_health_sequences[bus_id] = sequence
        self._set_output_health(bus_id, OutputHealth(
            OutputHealthStatus.STARTING if enabled else OutputHealthStatus.STOPPED,
            generation=self.output_health(bus_id).generation,
        ))

    def _expect_snapshot_output_health(self, snapshot: SceneEngineSnapshot) -> None:
        for bus_id, enabled in snapshot.output_enabled:
            self._expect_output_health(bus_id, enabled, snapshot.sequence)

    def _clear_output_health(self) -> None:
        self._output_health_sequences.clear()
        for bus_id in tuple(self._output_health):
            self._set_output_health(bus_id, OutputHealth())

    @property
    def content_ingress_required(self) -> bool:
        return self._content_ingress_required()

    @property
    def program_recording_required(self) -> bool:
        return self._program_recording_required

    @property
    def hydration_in_progress(self) -> bool:
        return self._hydrate_in_flight is not None or self._profile_activation is not None

    @property
    def profile_activation_in_progress(self) -> bool:
        return self._profile_activation is not None

    @property
    def preview_scene_id(self) -> str | None:
        return self._preview_scene_id

    @property
    def preview_egress(self) -> FrameChannelDescriptor | None:
        return self._preview_egress

    @property
    def last_engine_error_code(self) -> str:
        return self._last_engine_error[0]

    def desired_scene(self, bus_id: BusId) -> str:
        return _scene_for_bus(self._desired_scenes, bus_id)

    def scenes_on_air(self, bus_id: BusId) -> tuple[str, ...]:
        """Every scene the audience may see on this output now, most visible first.

        The applied scene, then the one a transition is still leaving, then the
        desired scene a switch is heading to: during a switch more than one of
        them is on screen, and safety checks must count each of them.
        """
        scenes: list[str] = []
        outgoing = self._outgoing_scenes.get(bus_id)
        for scene_id in (
            self.applied_scene(bus_id),
            outgoing[0] if outgoing is not None and outgoing[1] > time.monotonic() else None,
            self.desired_scene(bus_id),
        ):
            if scene_id and scene_id not in scenes:
                scenes.append(scene_id)
        return tuple(scenes)

    def applied_scene(self, bus_id: BusId) -> str | None:
        return next(
            (
                scene_id
                for candidate_bus_id, scene_id in self._applied_scenes
                if candidate_bus_id is bus_id
            ),
            None,
        )

    @property
    def program_output_enabled(self) -> bool:
        """Whether the virtual camera — the output recording captures — is on."""
        return self._runtime.state.output(BusId.VIRTUAL_CAMERA).enabled

    @property
    def content_is_playing(self) -> bool:
        """Whether foreground content is present, independently of idle media."""
        if (
            content_category_for_projection(self._projection.state)
            in AUTOMATIC_MEDIA_CATEGORIES
        ):
            return True
        return False

    def select_scene(self, bus_id: BusId, scene_id: str) -> SceneRuntimeState:
        """Take one output now; only content scenes return after the media session.

        A part scene goes on every delivery output at once (each remembers what it showed);
        leaving it on one output puts the others still on a part scene back as they were.
        """
        scene = self._documents.document.scene(scene_id)
        if scene.part:
            return self._select_part_scene(scene_id)
        state = self._select_one_scene(bus_id, scene_id)
        if self._part_return:
            state = self._leave_part_scenes(skip=bus_id) or state
        return state

    def _is_part_scene(self, scene_id: str) -> bool:
        try:
            return self._documents.document.scene(scene_id).part
        except StopIteration:
            return False

    def _select_part_scene(self, scene_id: str) -> SceneRuntimeState:
        state = self._runtime.state
        for bus in DELIVERY_BUSES:
            output = state.output(bus)
            if not self._is_part_scene(output.base_scene_id):
                self._part_return[bus] = (output.base_scene_id, output.mode)
        for bus in DELIVERY_BUSES:
            state = self._select_one_scene(bus, scene_id)
        return state

    def _leave_part_scenes(self, *, skip: BusId) -> SceneRuntimeState | None:
        state = None
        for bus, (previous, mode) in list(self._part_return.items()):
            if bus is skip:
                self._part_return.pop(bus)
                continue
            if not self._is_part_scene(self._runtime.state.output(bus).base_scene_id):
                self._part_return.pop(bus)  # switched by hand meanwhile: it stays
                continue
            self._part_return.pop(bus)
            try:
                self._documents.document.scene(previous)
            except StopIteration:
                continue
            state = (self._select_one_scene(bus, previous) if mode is OutputMode.AUTO
                     else self.take_scene(bus, previous))
        return state

    def _select_one_scene(self, bus_id: BusId, scene_id: str) -> SceneRuntimeState:
        self._documents.document.scene(scene_id)
        previous_selections = self._automatic_media_scene_selections.copy()
        category = self._automation_category()
        try:
            if category in AUTOMATIC_MEDIA_CATEGORIES:
                keeps_automation = self._scene_keeps_media_automation(scene_id)
                selection = self._media_session_selection(
                    scene_id, bus_id,
                    awaiting_track_selection=(
                        keeps_automation
                        and category is ContentCategory.VIDEO
                        and self._native_track_has_video is None
                    ),
                )
                self._automatic_media_scene_selections[bus_id] = selection
                state = self._runtime.select_scene(
                    bus_id,
                    selection.return_scene_id if keeps_automation else scene_id,
                )
            else:
                self._automatic_media_scene_selections.pop(bus_id, None)
                state = self._runtime.select_scene(bus_id, scene_id)
        except Exception:  # noqa: BLE001 - restore transient state on write failure
            self._automatic_media_scene_selections = previous_selections
            raise
        self._reconcile_desired(prepare=True)
        return state

    def take_scene(self, bus_id: BusId, scene_id: str) -> SceneRuntimeState:
        """Route one output to a scene; the other outputs keep their own."""
        state = self._runtime.take_scene(bus_id, scene_id)
        self._automatic_media_scene_selections.pop(bus_id, None)
        self._reconcile_desired(prepare=True)
        return state

    def return_scene_override_available(self, bus_id: BusId) -> bool:
        """Return whether this output is showing an automatic media composition."""
        return (
            self._runtime.state.output(bus_id).mode is OutputMode.AUTO
            and self._automation_category() in AUTOMATIC_MEDIA_CATEGORIES
            and self._scene_keeps_media_automation(self.desired_scene(bus_id))
        )

    def set_return_scene(self, bus_id: BusId, scene_id: str) -> SceneRuntimeState:
        """Change only this output's return target, without taking it on air."""
        self._documents.document.scene(scene_id)
        if not self.return_scene_override_available(bus_id):
            raise SceneValidationError("Return can only change during automatic media")
        return self._set_return_scenes({bus_id: scene_id})

    def _set_return_scenes(self, selections: Mapping[BusId, str]) -> SceneRuntimeState:
        previous_selections = self._automatic_media_scene_selections.copy()
        for bus_id, scene_id in selections.items():
            selection = self._current_media_session_selection(bus_id)
            if selection is not None:
                self._automatic_media_scene_selections[bus_id] = replace(
                    selection,
                    return_scene_id=scene_id,
                    awaiting_track_selection=False,
                )
        try:
            return self._runtime.select_base_scenes(selections)
        except Exception:  # noqa: BLE001 - restore transient state on write failure
            self._automatic_media_scene_selections = previous_selections
            raise

    def set_program_automatic(self, enabled: bool) -> SceneRuntimeState:
        if enabled and not self._documents.media_automation_configured:
            raise SceneValidationError(
                "Automatic switching requires a media scene"
            )
        previous_selections = self._automatic_media_scene_selections.copy()
        scene_ids: dict[BusId, str] = {}
        category = self._automation_category()
        valid_scene_ids = {scene.id for scene in self._documents.document.scenes}
        if enabled:
            for bus_id in DELIVERY_BUSES:
                selection = self._current_media_session_selection(bus_id)
                scene_id = (
                    selection.return_scene_id if selection is not None
                    else self._runtime.state.output(bus_id).base_scene_id
                )
                if scene_id not in valid_scene_ids:
                    scene_id = self._documents.document.scenes[0].id
                scene_ids[bus_id] = scene_id
            self._automatic_media_scene_selections.clear()
        else:
            for bus_id in DELIVERY_BUSES:
                scene_id = self.desired_scene(bus_id)
                scene_ids[bus_id] = scene_id
                if category in AUTOMATIC_MEDIA_CATEGORIES:
                    self._automatic_media_scene_selections[bus_id] = self._media_session_selection(
                        scene_id, bus_id,
                    )
        try:
            state = self._runtime.set_program_automatic(
                bool(enabled),
                scene_ids=scene_ids,
            )
        except Exception:  # noqa: BLE001 - restore transient state on write failure
            self._automatic_media_scene_selections = previous_selections
            raise
        self._reconcile_desired(prepare=True)
        return state

    def set_output_enabled(self, bus_id: BusId, enabled: bool) -> SceneRuntimeState:
        return self._runtime.set_output_enabled(bus_id, enabled)

    def program_scene_is_live(self, scene_id: str) -> bool:
        """Return whether a live delivery output uses or is applying the scene."""

        self._documents.document.scene(scene_id)
        return any(
            scene_id in {self.desired_scene(bus_id), self.applied_scene(bus_id)}
            for bus_id, live in (
                (BusId.MEDIA_WINDOWS, self._media_windows_visible()),
                (BusId.VIRTUAL_CAMERA, self.program_output_enabled),
            )
            if live
        )

    def delete_scene(
        self,
        scene_id: str,
        *,
        live_replacement_scene_id: str | None = None,
    ) -> SceneDocument:
        """Delete configuration references after safely moving a live Program scene."""

        self._documents.document.scene(scene_id)
        is_live = self.program_scene_is_live(scene_id)
        if is_live and live_replacement_scene_id is None:
            raise SceneValidationError("A live scene requires a replacement")
        if not is_live and live_replacement_scene_id is not None:
            raise SceneValidationError("A non-live scene does not accept a replacement")
        if live_replacement_scene_id is not None:
            if live_replacement_scene_id == scene_id:
                raise SceneValidationError("Live replacement scene must be different")
            self._documents.document.scene(live_replacement_scene_id)
            for bus_id in DELIVERY_BUSES:
                if scene_id in {self.desired_scene(bus_id), self.applied_scene(bus_id)}:
                    self.select_scene(bus_id, live_replacement_scene_id)
        previous_selections = self._automatic_media_scene_selections.copy()
        self._automatic_media_scene_selections = {
            bus_id: selection
            for bus_id, selection in previous_selections.items()
            if selection.scene_id != scene_id
        }
        try:
            return self._documents.delete_scene(scene_id)
        except Exception:  # noqa: BLE001 - restore transient state on write failure
            self._automatic_media_scene_selections = previous_selections
            raise

    def activate_scene_profile(self, collection_id: str) -> Future[SceneEngineAck] | None:
        if self._profile_activation is not None:
            raise RuntimeError("A Scene profile switch is already in progress")
        self.stop_all_camera_movements()
        activation = self._workspace.prepare_collection_activation(collection_id)
        target_scene_ids = {scene.id for scene in activation.documents.document.scenes}
        self._profile_preview_scene_id = (
            self._preview_scene_id
            if self._preview_scene_id in target_scene_ids
            else activation.documents.document.scenes[0].id
            if self._preview_scene_id is not None
            else None
        )
        if self._engine is None or not self._engine_ready:
            try:
                self._workspace.commit_collection_activation(activation)
            finally:
                self._profile_preview_scene_id = None
            return None
        self._cancel_all_pending(cancel_native=True)
        request_id = self._request_id_factory()
        sequence = self._next_sequence()
        category = self._automation_category(require_native_confirmation=True)
        program_scene = activation.runtime.resolve_scene(BusId.VIRTUAL_CAMERA, category)
        projection_scene = activation.runtime.resolve_scene(BusId.MEDIA_WINDOWS, category)
        active_scenes = (
            (BusId.MEDIA_WINDOWS, projection_scene),
            (BusId.VIRTUAL_CAMERA, program_scene),
            (BusId.EDITOR, self._profile_preview_scene_id or program_scene),
        )
        camera_enabled = activation.runtime.state.output(BusId.VIRTUAL_CAMERA).enabled
        snapshot = SceneEngineSnapshot(
            session_id=self._session_id,
            sequence=sequence,
            document=activation.documents.document,
            active_scenes=active_scenes,
            render_enabled=self._render_enabled(
                camera_enabled=camera_enabled,
                editor_required=self._profile_preview_scene_id is not None,
            ),
            output_enabled=self._destination_enabled(camera_enabled=camera_enabled),
            content_ingress=self._content_ingress,
            preview_egress=self._preview_egress,
            program_egress=self._program_egress,
            window_targets=self._combined_window_targets(),
            idle_screen=self._idle_screen,
        )
        context = _PendingProfileActivation(
            request_id=request_id,
            snapshot=snapshot,
            activation=activation,
        )
        self._profile_activation = context
        self.operational_state_changed.emit()
        if self._idle_in_flight is not None:
            # Stage the profile while native preparation completes. Hydration
            # must replay a confirmed choice, never recover an unaccepted one.
            self._profile_idle_waiter = Future()
            return self._profile_idle_waiter
        self._expect_snapshot_output_health(snapshot)
        future = self._engine.hydrate(
            snapshot,
            request_id=request_id,
            deadline_ms=_HYDRATE_DEADLINE_MS,
        )
        self._track_future(future, "profile_hydrate", context)
        return future

    def _dispatch_profile_after_idle(self) -> None:
        waiter, context = self._profile_idle_waiter, self._profile_activation
        if waiter is None or context is None or self._idle_in_flight is not None:
            return
        self._profile_idle_waiter = None
        if self._engine is None or not self._engine_ready:
            waiter.cancel()
            self._fail_profile_activation(context, SceneEngineNotReadyError("engine_not_ready"))
            return
        idle = self._idle_screen
        if idle.media_path != self._projection.idle_media_path:
            self._idle_screen = replace(idle, revision=idle.revision + 1)
            idle = replace(idle, media_path=self._projection.idle_media_path)
        context = replace(context, snapshot=replace(
            context.snapshot, sequence=self._next_sequence(), idle_screen=idle,
        ))
        self._profile_activation = context
        self._expect_snapshot_output_health(context.snapshot)
        future = self._engine.hydrate(
            context.snapshot, request_id=context.request_id, deadline_ms=_HYDRATE_DEADLINE_MS,
        )
        self._track_future(future, "profile_hydrate", context)

        def complete(result: Future[SceneEngineAck]) -> None:
            if waiter.done():
                return
            if result.cancelled():
                waiter.cancel()
            elif (error := result.exception()) is not None:
                waiter.set_exception(error)
            else:
                waiter.set_result(result.result())

        future.add_done_callback(complete)

    def delete_scene_profile(
        self,
        collection_id: str,
        *,
        replacement_collection_id: str,
    ) -> None:
        if collection_id != self._workspace.catalog.active_collection_id:
            self._workspace.delete_collection(collection_id)
            return
        self._delete_after_profile_activation = collection_id
        try:
            future = self.activate_scene_profile(replacement_collection_id)
        except Exception:  # noqa: BLE001 - restore staged deletion state before propagation
            self._delete_after_profile_activation = ""
            raise
        if future is None:
            self._workspace.delete_collection(collection_id)
            self._delete_after_profile_activation = ""

    def set_preview_scene(self, scene_id: str | None) -> None:
        if scene_id is not None:
            self._documents.document.scene(scene_id)
        if scene_id == self._preview_scene_id:
            return
        self.editor_source_preview_invalidated.emit()
        self._preview_scene_id = scene_id
        self._reconcile_content_ingress_demand()
        self._reconcile_engine_outputs()
        self._reconcile_desired(prepare=True)
        # Preview demand is independent from the resolved Media bus scene.  If
        # both scene ids already match, desired_scenes_changed is intentionally
        # silent, but the application still has to attach/detach the frame
        # egress used by the editor.
        self.preview_scene_changed.emit(scene_id)

    def preview_layer_geometry(self, scene_id: str, layer: SceneLayer) -> None:
        scene = self._documents.document.scene(scene_id)
        authored = next(
            (candidate for candidate in scene.layers if candidate.id == layer.id),
            None,
        )
        if authored is None or authored.source_id != layer.source_id:
            raise SceneValidationError("Preview layer does not match the scene document")
        if not authored.visible:
            return
        self._queue_layer_geometry(scene_id, layer, committed=False)
        self._dispatch_layer_geometry()

    def set_editor_source_preview(
        self, scene_id: str, layer_id: str | None,
    ) -> Future[SceneSourcePreview]:
        """Borrow a full source for the editor without changing delivery scenes."""
        if layer_id is not None:
            scene = self.document.scene(scene_id)
            layer = next((layer for layer in scene.layers if layer.id == layer_id), None)
            if layer is None or not layer.visible or layer.locked:
                raise SceneValidationError("Source is unavailable for editor framing")
        if (
            self._engine is None or not self._engine_ready
            or self._hydrate_in_flight is not None or self._hydrate_dirty
            or self._profile_activation is not None
        ):
            future: Future[SceneSourcePreview] = Future()
            future.set_result(SceneSourcePreview(
                error_code="runtime_unavailable" if layer_id is not None else "",
            ))
            return future
        return self._engine.set_editor_source_preview(
            scene_id, layer_id,
            document_revision=self._engine_document_revision,
            request_id=self._request_id_factory(),
            sequence=self._next_sequence(),
            deadline_ms=_PREPARE_DEADLINE_MS,
        )

    def _queue_layer_geometry(
        self, scene_id: str, layer: SceneLayer, *, committed: bool, retry_count: int = 0,
    ) -> None:
        key = (scene_id, layer.id)
        previous = self._queued_layer_geometry.get(key)
        self._queued_layer_geometry[key] = (
            layer, committed or (previous is not None and previous[1]), retry_count,
        )

    @Slot(object)
    def publish_preview_frame(self, image: object) -> None:
        scene_id = self.applied_scene(BusId.EDITOR)
        if scene_id is not None:
            self.preview_frame_changed.emit(scene_id, image)

    def start_engine(self) -> Future[SceneEngineCapabilities] | None:
        if self._engine is None:
            return None
        if self._engine_started:
            raise RuntimeError("Scene engine is already started")
        self._engine_started = True
        future = self._engine.start(
            session_id=self._session_id,
            deadline_ms=_START_DEADLINE_MS,
        )
        self._track_future(future, "start", None)
        return future

    @Slot(str)
    def request_idle_media(self, path: str) -> None:
        """Prepare a session choice; publish it only after native acceptance."""
        if self._engine is None or not self._engine_ready:
            self._report_exception("idle_screen", SceneEngineNotReadyError("engine_not_ready"))
            self.idle_media_failed.emit("engine_not_ready")
            return
        try:
            self._idle_screen = replace(
                self._idle_screen, revision=self._idle_screen.revision + 1, media_path=path,
            )
        except ValueError:
            self._report_exception(
                "idle_screen", SceneEngineCommandRejectedError("invalid_idle_screen"),
            )
            self.idle_media_failed.emit("invalid_idle_screen")
            return
        self._dispatch_idle_screen()

    def set_yeartext_image(self, path: str, revision: int) -> None:
        """Replay the rendered fallback explicitly, without foreground transport."""
        if (path, revision) == (self._idle_screen.yeartext_image_path,
                                self._idle_screen.yeartext_revision):
            return
        self._idle_screen = replace(
            self._idle_screen, revision=self._idle_screen.revision + 1,
            yeartext_image_path=path, yeartext_revision=revision,
        )
        self._dispatch_idle_screen()

    def _dispatch_idle_screen(self) -> None:
        if (self._engine is None or not self._engine_ready
                or self._hydrate_in_flight is not None or self._profile_activation is not None
                or self._idle_applied_revision == self._idle_screen.revision):
            return
        if self._idle_in_flight is not None and self._idle_in_flight[4] == self._idle_screen:
            return
        context = (new_identity(), self._next_sequence(), self._engine_document_revision,
                   self._process_generation, self._idle_screen)
        self._idle_in_flight = context
        future = self._engine.set_idle_screen(
            context[4], request_id=context[0], sequence=context[1],
            deadline_ms=_IDLE_DEADLINE_MS,
        )
        self._track_future(future, "idle_screen", context, queued=True)

    def _finish_idle_screen(self, context: object, result: object, error: object) -> None:
        if context != self._idle_in_flight or self._idle_in_flight is None:
            return
        request_id, sequence, revision, generation, state = self._idle_in_flight
        self._idle_in_flight = None
        if generation != self._process_generation or not self._engine_ready:
            return
        if error is None:
            try:
                ack = self._validated_ack(result, request_id=request_id,
                                          sequence=sequence, document_revision=revision)
                if not ack.applied:
                    error = SceneEngineCommandRejectedError(ack.error_code)
            except Exception as exc:  # noqa: BLE001 - engine response boundary
                error = exc
        if error is not None:
            if state == self._idle_screen:
                self._report_exception("idle_screen", error)
                self.idle_media_failed.emit(self.last_engine_error_code)
                # A superseded candidate may already be on the sidecar. Restore
                # the last choice published to the UI if the latest one fails.
                self._idle_screen = replace(
                    self._idle_screen, revision=self._idle_screen.revision + 1,
                    media_path=self._projection.idle_media_path,
                )
                if state.media_path == self._projection.idle_media_path:
                    self._idle_applied_revision = self._idle_screen.revision
            self._dispatch_idle_screen()
            self._dispatch_profile_after_idle()
            if self._hydrate_dirty:
                self._hydrate_if_ready()
            return
        self._idle_applied_revision = state.revision
        if state == self._idle_screen:
            self._projection.set_idle_media_path(state.media_path)
            self.idle_media_applied.emit(state.media_path)
            if self._content_source_kind() is ContentSourceKind.IDLE:
                self._pending_content_presentation_epoch = self._projection_session_id()
                self._require_pending_content_takes()
                self._failed_takes = {
                    (bus_id, scene_id) for bus_id, scene_id in self._failed_takes
                    if scene_id not in self._scenes_using_content()
                }
                self._empty_content_epoch = self._projection_session_id()
                self._schedule_next_take()
        self._dispatch_idle_screen()
        self._dispatch_profile_after_idle()
        if self._hydrate_dirty:
            self._hydrate_if_ready()

    @Slot(object)
    def set_content_ingress(self, descriptor: FrameChannelDescriptor | None) -> None:
        if descriptor == self._content_ingress:
            return
        self._content_ingress = descriptor
        self._clear_canonical_content_retry()
        if self._pending:
            desired_program = self.desired_scene(BusId.VIRTUAL_CAMERA)
            applied_program = self.applied_scene(BusId.VIRTUAL_CAMERA)
            entering_content_scene = (
                desired_program != applied_program
                and desired_program in self._scenes_using_content()
            )
            if entering_content_scene:
                # A preparation bound to the previous shared-memory generation can
                # only animate stale pixels. Rebuild the currently live scene on
                # the new registry generation first, then prepare the desired
                # content scene against that same generation.
                self._cancel_all_pending(cancel_native=self._engine_ready)
            else:
                # When leaving content, the previous generation is precisely the
                # transition origin. Let Take consume it before retiring the
                # transport; hydrating now would replace Program with the target
                # scene as an implicit Cut.
                self._hydrate_dirty = True
                return
        self._hydrate_if_ready()

    def set_thumbnail_egress(
        self,
        descriptor: FrameChannelDescriptor | None,
        scene_ids: tuple[str, ...],
        cell_width: int,
        cell_height: int,
        *,
        channel_id: str = SCENE_THUMBNAILS_CHANNEL,
        on_complete: Callable[[SceneEngineAck | None], None] | None = None,
    ) -> bool:
        """Point the engine at a scene-render feed: the card atlas or a scene window.

        Each ``channel_id`` is an independent feed; clearing one (``descriptor``
        None) leaves the others running.

        Returns False when there is no engine to tell yet, so the caller knows to
        try again rather than assuming the engine heard it.

        A caller supplying ``on_complete`` owns retries. It receives the matching
        ACK on the Qt thread, or None when the result is uncertain. Engine loss
        or a superseding request ends tracking without invoking the callback.

        Sent as its own command rather than through the snapshot: a hydrate
        rebuilds the whole scene graph (and reopens cameras), which is far too
        much to pay for opening a panel.
        """
        requested = tuple(scene_ids) if descriptor is not None else ()
        if not requested:
            self._pending_thumbnail_feeds.pop(channel_id, None)
            self._set_accepted_thumbnail_scenes(channel_id, ())
        engine = self._engine
        if engine is None or not self._engine_ready:
            return False
        pending = _PendingThumbnailFeed(
            channel_id, requested, descriptor, int(cell_width), int(cell_height),
            self._process_generation, self._request_id_factory(), self._next_sequence(), on_complete,
        )
        self._send_thumbnail_feed(engine, pending)
        return True

    def _send_thumbnail_feed(
        self, engine: SceneEngine, pending: _PendingThumbnailFeed, *, retry: bool = False,
    ) -> None:
        if pending.scene_ids or pending.on_complete is not None:
            self._pending_thumbnail_feeds[pending.channel_id] = pending
        self._track_future(
            engine.set_thumbnail_egress(
                pending.descriptor, pending.scene_ids, pending.cell_width, pending.cell_height,
                request_id=pending.request_id, sequence=pending.sequence,
                deadline_ms=_TAKE_DEADLINE_MS, channel_id=pending.channel_id,
            ),
            "thumbnail_egress", pending, queued=retry or pending.on_complete is not None,
        )

    def _set_accepted_thumbnail_scenes(self, channel_id: str, scene_ids: tuple[str, ...]) -> None:
        previous = self._thumbnail_scene_ids.get(channel_id, ())
        if scene_ids == previous:
            return
        if scene_ids:
            self._thumbnail_scene_ids[channel_id] = scene_ids
        else:
            self._thumbnail_scene_ids.pop(channel_id, None)
        if self._reconcile_content_ingress_demand():
            self._schedule_next_take()

    def _finish_thumbnail_egress(self, context: object, result: object, error: object) -> None:
        if not isinstance(context, _PendingThumbnailFeed):
            return
        channel_id = context.channel_id
        if self._pending_thumbnail_feeds.get(channel_id) != context:
            return
        if context.process_generation != self._process_generation:
            del self._pending_thumbnail_feeds[channel_id]
            return
        # The process engine takes its own snapshot of the document revision
        # when sending this graph-independent command.
        ack = result if (
            error is None
            and isinstance(result, SceneEngineAck)
            and result.session_id == self._session_id
            and result.process_generation == self._process_generation
            and result.request_id == context.request_id
            and result.sequence == context.sequence
        ) else None
        accepted = ack is not None and ack.applied
        closing = ack is not None and not ack.applied and ack.error_code == THUMBNAIL_FEED_CLOSING
        timed_out = isinstance(error, SceneEngineRequestTimeoutError)
        if context.on_complete is not None or not (closing or timed_out):
            del self._pending_thumbnail_feeds[channel_id]
        if not accepted:
            detail = result.error_code if isinstance(result, SceneEngineAck) else type(error).__name__
            log.debug("Scene thumbnail subscription failed (%s)", detail)
        scene_ids = context.scene_ids if accepted and not camera_still_camera_id(channel_id) else ()
        self._set_accepted_thumbnail_scenes(channel_id, scene_ids)
        if context.on_complete is not None:
            context.on_complete(ack)
        elif closing:
            QTimer.singleShot(_THUMBNAIL_FEED_RETRY_MS, self, lambda: self._retry_thumbnail_feed(context))
        elif timed_out:
            # A lost ACK leaves attachment uncertain. Replay with a fresh deadline.
            self._retry_thumbnail_feed(context)

    def _retry_thumbnail_feed(self, pending: _PendingThumbnailFeed) -> None:
        engine = self._engine
        if (
            self._closed or engine is None or not self._engine_ready
            or pending.process_generation != self._process_generation
            or self._pending_thumbnail_feeds.get(pending.channel_id) != pending
        ):
            return
        self._send_thumbnail_feed(engine, replace(
            pending, request_id=self._request_id_factory(), sequence=self._next_sequence(),
        ), retry=True)

    def set_window_targets(
        self,
        targets: tuple[OutputWindowTarget, ...],
    ) -> None:
        if not isinstance(targets, tuple) or not all(
            isinstance(target, OutputWindowTarget) for target in targets
        ):
            raise TypeError("Window targets must be an immutable target tuple")
        if any(target.surface_endpoint or target.bus_id is WindowOutputBus.PREVIEW for target in targets):
            previous = {target.target_id: target for target in self._window_targets if target.visible}
            targets = tuple(self._assign_surface_binding(target, previous.get(target.target_id)) for target in targets)
        if targets == self._window_targets:
            return
        previous_render_enabled = self._render_enabled()
        preview_was_visible = self._player_preview_visible()
        self._window_targets = targets
        visibility_changed = dict(previous_render_enabled)[BusId.MEDIA_WINDOWS] != self._media_windows_visible()
        self._reconcile_content_ingress_demand()
        if (
            self._engine is None
            or not self._engine_ready
            or self._hydrate_in_flight is not None
            or not self._applied_scenes
        ):
            desired = self._resolve_desired_scenes()
            if desired != self._desired_scenes:
                self._desired_scenes = desired
                self.desired_scenes_changed.emit(desired)
            self._last_destination_enabled = self._destination_enabled()
            self._last_render_enabled = self._render_enabled()
            self._hydrate_if_ready()
        else:
            # Window targets bind to their output routes independently of graph edits.
            self._reconcile_engine_outputs()
            self._dispatch_window_targets()
            if (
                previous_render_enabled != self._render_enabled()
                or preview_was_visible != self._player_preview_visible()
            ):
                self._schedule_next_take()
        if visibility_changed:
            self.operational_state_changed.emit()

    def _assign_surface_binding(
        self, target: OutputWindowTarget, previous: OutputWindowTarget | None,
    ) -> OutputWindowTarget:
        if not target.visible or not (target.surface_endpoint or target.bus_id is WindowOutputBus.PREVIEW):
            return target
        if (
            previous is not None and previous.visible
            and previous.target_id == target.target_id and previous.bus_id is target.bus_id
            and previous.surface_endpoint == target.surface_endpoint and previous.native_handle == target.native_handle
        ):
            return replace(target, surface_binding_id=previous.surface_binding_id)
        self._surface_binding_id += 1
        return replace(target, surface_binding_id=self._surface_binding_id)

    @Slot(object)
    def set_preview_egress(
        self,
        descriptor: FrameChannelDescriptor | None,
    ) -> None:
        if descriptor == self._preview_egress:
            return
        if descriptor is not None and not isinstance(
            descriptor,
            FrameChannelDescriptor,
        ):
            raise TypeError("Invalid preview egress descriptor")
        self._preview_egress = descriptor
        self.preview_egress_changed.emit(descriptor)
        self._last_render_enabled = self._render_enabled()
        self._reconcile_content_ingress_demand()
        self._hydrate_if_ready()

    @Slot(object)
    def set_program_egress(
        self,
        descriptor: FrameChannelDescriptor | None,
    ) -> None:
        if descriptor == self._program_egress:
            return
        if descriptor is not None and not isinstance(
            descriptor,
            FrameChannelDescriptor,
        ):
            raise TypeError("Invalid program egress descriptor")
        self._program_egress = descriptor
        self._last_render_enabled = self._render_enabled()
        self._reconcile_content_ingress_demand()
        self._hydrate_if_ready()

    def set_meeting_output_required(self, required: bool) -> None:
        """Keep the Program mix rendering while a hosted meeting publishes it."""
        if type(required) is not bool:
            raise TypeError("Meeting output render demand must be a boolean")
        if required == self._meeting_output_required:
            return
        self._meeting_output_required = required
        self._reconcile_engine_outputs()

    @property
    def scene_engine(self) -> SceneEngine | None:
        return self._engine

    def set_program_recording_required(self, required: bool) -> None:
        if type(required) is not bool:
            raise TypeError("Program recording render demand must be a boolean")
        if required == self._program_recording_required:
            return
        self._program_recording_required = required
        self._reconcile_engine_outputs()
        self._reconcile_desired(prepare=True)

    def refresh_local_cameras(
        self, force: bool = True,
    ) -> Future[LocalCameraDiscovery] | None:
        """Share pending discovery; reuse successful inventory until invalidated."""
        if self._closed:
            return None
        if self._engine is None or not self._engine_ready:
            self._reset_local_camera_discovery()
            return None
        self._ensure_camera_device_notifications()
        # Order the topology invalidation before metadata requests, including
        # callers that reopen the dialog before the debounce timer expires.
        self._reconcile_changed_cameras()
        if self._local_camera_request_id and self._local_camera_future is not None:
            return self._local_camera_future
        if (
            not force
            and not self._camera_inventory_dirty
            and not (self._camera_device_notifications_attempted and self._camera_device_subscription is None)
            and self._local_cameras.supported
            and self._local_cameras.ready
            and not self._local_cameras.error_code
        ):
            cached: Future[LocalCameraDiscovery] = Future()
            cached.set_result(self._local_cameras)
            return cached
        request_id = self._request_id_factory()
        revision = self._camera_devices_revision
        self._camera_refresh_timer.stop()
        self._camera_inventory_dirty = False
        self._invalidate_camera_mode_inflight()
        self._local_camera_request_id = request_id
        try:
            future = self._engine.list_local_cameras(
                request_id=request_id,
                deadline_ms=CAMERA_DISCOVERY_DEADLINE_MS,
            )
        except Exception as error:  # noqa: BLE001 - invalidate discovery before propagating dispatch failure
            self._fail_local_camera_discovery(error)
            raise
        self._local_camera_future = future
        self._set_local_cameras(self._local_cameras, force=True)
        self._track_future(future, "local_cameras", (request_id, revision))
        return future

    def set_local_camera_inventory_active(self, active: bool) -> None:
        """Refresh device changes only while a consumer needs live inventory."""
        if self._closed or self._camera_inventory_active == active:
            return
        self._camera_inventory_active = active
        if active:
            self._schedule_camera_inventory_refresh()
        else:
            self._camera_refresh_timer.stop()

    def _ensure_camera_device_notifications(self) -> None:
        subscribe = self._camera_device_notifications
        if subscribe is None or self._camera_device_notifications_attempted:
            return
        self._camera_device_notifications_attempted = True
        try:
            self._camera_device_subscription = subscribe(self._camera_devices_changed.emit)
        except Exception:  # noqa: BLE001 - discovery remains available when reopening the dialog
            log.warning("Camera device notifications are unavailable; discovery will refresh on demand", exc_info=True)

    @Slot()
    def _on_camera_devices_changed(self) -> None:
        if self._closed:
            return
        self._camera_devices_revision += 1
        self._camera_recovery_revision = self._camera_devices_revision
        self._camera_inventory_dirty = True
        self._invalidate_camera_mode_inflight()
        if self._engine_ready:
            self._camera_recovery_timer.start()
        if self._camera_inventory_active:
            self._camera_refresh_timer.start()

    @Slot()
    def _reconcile_changed_cameras(self) -> None:
        revision = self._camera_recovery_revision
        if self._closed or self._engine is None or not self._engine_ready or revision is None:
            return
        dispatch = (self._process_generation, revision)
        if dispatch == self._camera_recovery_dispatch:
            return
        self._camera_recovery_timer.stop()
        self._camera_recovery_dispatch = dispatch
        try:
            future = self._engine.reconcile_local_cameras(
                revision, request_id=self._request_id_factory(), deadline_ms=5000,
            )
            self._track_future(future, "camera_recovery", dispatch)
        except Exception:  # noqa: BLE001 - recovery dispatch cannot interrupt scene operation
            self._camera_recovery_dispatch = None
            log.warning("Could not request local camera reconciliation", exc_info=True)

    def _schedule_camera_inventory_refresh(self) -> None:
        if (not self._closed and self._camera_inventory_active and self._engine_ready
                and self._camera_inventory_dirty and not self._camera_refresh_timer.isActive()):
            self._camera_refresh_timer.start()

    @Slot()
    def _refresh_changed_camera_inventory(self) -> None:
        if (self._closed or not self._camera_inventory_active or not self._engine_ready
                or not self._camera_inventory_dirty or self.local_cameras_pending):
            return
        try:
            self.refresh_local_cameras()
        except Exception:  # noqa: BLE001 - dispatch failure already updates contextual discovery state
            log.warning("Could not refresh changed camera inventory", exc_info=True)

    def query_local_camera_modes(
        self, device_id: str, width: int, height: int,
    ) -> Future[LocalCameraDiscovery]:
        """Query rates at a custom size; never infer them from another resolution."""
        LocalCameraModeQuery(device_id, width, height)
        if self._camera_inventory_revision != self._camera_devices_revision:
            obsolete: Future[LocalCameraDiscovery] = Future()
            obsolete.cancel()
            return obsolete
        device = next((item for item in self._local_cameras.devices
                       if local_camera_device_key(item.device_id) == local_camera_device_key(device_id)), None)
        native_id = device.device_id if device is not None else device_id
        key = native_id, width, height
        pending = self._camera_mode_inflight.get(key)
        if pending is not None:
            return pending[1]
        visible: Future[LocalCameraDiscovery] = Future()
        cached = self._camera_mode_results.get(key)
        if cached is not None:
            visible.set_result(cached)
            return visible
        if self._engine is None or not self._engine_ready:
            visible.set_exception(SceneEngineNotReadyError("Camera discovery is unavailable"))
            return visible
        if device is None or not any(item.supports(width, height) for item in device.resolution_ranges):
            visible.set_exception(ValueError("Camera resolution is outside its reported capabilities"))
            return visible
        request_id = self._request_id_factory()
        self._camera_mode_inflight[key] = request_id, visible
        context = request_id, key, self._camera_inventory_epoch
        try:
            future = self._engine.query_local_camera_modes(
                native_id, width, height, request_id=request_id,
                deadline_ms=CAMERA_DISCOVERY_DEADLINE_MS,
            )
        except Exception as error:  # noqa: BLE001 - deliver dispatch failure to the dialog's future
            self._camera_mode_inflight.pop(key, None)
            visible.set_exception(error)
        else:
            self._track_future(future, "camera_modes", context)
        return visible

    def _invalidate_camera_mode_inflight(self) -> None:
        self._camera_inventory_epoch += 1
        self._camera_mode_results.clear()
        pending, self._camera_mode_inflight = self._camera_mode_inflight, {}
        for _request_id, future in pending.values():
            future.cancel()

    def _finish_camera_modes(self, context: object, result: object, error: object) -> None:
        request_id, key, epoch = cast(tuple[str, tuple[str, int, int], int], context)
        pending = self._camera_mode_inflight.get(key)
        if pending is None or pending[0] != request_id or epoch != self._camera_inventory_epoch:
            return
        self._camera_mode_inflight.pop(key)
        visible = pending[1]
        if visible.done():
            return
        if error is not None:
            visible.set_exception(error if isinstance(error, BaseException) else RuntimeError(str(error)))
            return
        if (not isinstance(result, LocalCameraDiscovery) or not result.ready or not result.supported or result.error_code
                or len(result.devices) != 1 or result.devices[0].device_id != key[0]):
            visible.set_exception(ValueError("Camera capability query failed"))
            return
        queried = result.devices[0]
        if (queried.probe.error_code or queried.resolution_ranges
                or any((item.width, item.height) != key[1:] for item in (*queried.formats, *queried.frame_rate_ranges))):
            visible.set_exception(ValueError("Camera capability query returned unrelated modes"))
            return
        try:
            devices = tuple(
                replace(
                    device,
                    formats=tuple(dict.fromkeys((*device.formats, *queried.formats))),
                    frame_rate_ranges=tuple(dict.fromkeys((*device.frame_rate_ranges, *queried.frame_rate_ranges))),
                ) if device.device_id == key[0] else device
                for device in self._local_cameras.devices
            )
            merged = replace(self._local_cameras, devices=devices)
        except ValueError as failure:
            visible.set_exception(failure)
            return
        self._set_local_cameras(merged)
        self._camera_mode_results[key] = result
        visible.set_result(result)

    def _fail_local_camera_discovery(self, error: object) -> None:
        if isinstance(error, CancelledError):
            error_code = "discovery_cancelled"
        elif isinstance(error, SceneEngineCommandRejectedError):
            error_code = error.error_code or "discovery_request_failed"
        elif isinstance(error, SceneEngineRequestTimeoutError):
            error_code = "discovery_timed_out"
        else:
            error_code = "discovery_request_failed"
        self._reset_local_camera_discovery(error_code, supported=self._engine_ready)
        if not isinstance(error, CancelledError):
            log.warning("Camera discovery failed (%s: %s)", error_code, type(error).__name__)

    def _reset_local_camera_discovery(
        self, error_code: str = "engine_not_ready", *, supported: bool = False,
    ) -> None:
        # An old native request still owns its future. Forget its identity so its
        # eventual completion cannot overwrite inventory from a new process.
        was_pending = self.local_cameras_pending
        self._camera_refresh_timer.stop()
        self._camera_inventory_dirty = True
        self._local_camera_request_id = ""
        self._local_camera_future = None
        self._invalidate_camera_mode_inflight()
        self._set_local_cameras(
            replace(_unavailable_local_cameras(error_code), supported=supported),
            force=was_pending,
        )

    def recall_camera_preset(
        self,
        preset_id: str,
        *,
        timeout_ms: int = 4000,
    ) -> Future[PtzRecallResult]:
        if not 500 <= timeout_ms <= 10_000:
            raise ValueError("PTZ recall timeout must be between 500 and 10000 ms")
        preset = next(
            (
                candidate
                for candidate in self._documents.document.camera_presets
                if candidate.id == preset_id
            ),
            None,
        )
        if preset is None:
            return _completed_ptz_failure(
                preset_id,
                "ptz-camera-unavailable",
                "ptz_preset_not_found",
            )
        source = self._documents.document.source(preset.camera_source_id)
        configuration = source.configuration
        if not isinstance(configuration, (LocalCameraConfig, RtspCameraConfig)):
            return _completed_ptz_failure(
                preset.id,
                preset.camera_source_id,
                "ptz_camera_configuration_invalid",
            )
        if configuration.ptz_binding is None:
            return _completed_ptz_failure(
                preset.id,
                preset.camera_source_id,
                "ptz_binding_unavailable",
            )
        if self._ptz is None:
            return _completed_ptz_failure(
                preset.id,
                preset.camera_source_id,
                "ptz_executor_unavailable",
            )
        return self._ptz.recall(
            camera_source_id=preset.camera_source_id,
            binding=configuration.ptz_binding,
            preset=preset,
            timeout_ms=timeout_ms,
        )

    def cancel_ptz_recall(
        self,
        future: Future[PtzRecallResult],
    ) -> None:
        if self._ptz is not None:
            self._ptz.cancel(future)

    def move_camera(
        self,
        camera_source_id: str,
        *,
        pan: float = 0.0,
        tilt: float = 0.0,
        zoom: float = 0.0,
        speed: float = 0.5,
    ) -> Future[PtzControlResult]:
        if not 0.05 <= speed <= 1.0:
            raise ValueError("PTZ speed must be between 0.05 and 1.0")
        binding = self._camera_ptz_binding(camera_source_id)
        if binding is None:
            return _completed_ptz_control_failure(
                camera_source_id,
                PtzControlKind.MOVE,
                "ptz_binding_unavailable",
            )
        ptz = self._ptz
        if ptz is None:
            return _completed_ptz_control_failure(
                camera_source_id,
                PtzControlKind.MOVE,
                "ptz_executor_unavailable",
            )
        self._moving_camera_bindings[camera_source_id] = binding
        return ptz.move(
            camera_source_id=camera_source_id,
            binding=binding,
            pan=pan * speed,
            tilt=tilt * speed,
            zoom=zoom * speed,
        )

    def stop_camera(self, camera_source_id: str) -> Future[PtzControlResult]:
        binding = self._moving_camera_bindings.get(camera_source_id)
        if binding is None:
            binding = self._camera_ptz_binding(camera_source_id)
        if binding is None:
            return _completed_ptz_control_failure(
                camera_source_id,
                PtzControlKind.STOP,
                "ptz_binding_unavailable",
            )
        ptz = self._ptz
        if ptz is None:
            return _completed_ptz_control_failure(
                camera_source_id,
                PtzControlKind.STOP,
                "ptz_executor_unavailable",
            )
        self._moving_camera_bindings.pop(camera_source_id, None)
        return ptz.stop(camera_source_id=camera_source_id, binding=binding)

    def stop_all_camera_movements(self) -> None:
        for camera_source_id in tuple(self._moving_camera_bindings):
            self.stop_camera(camera_source_id)

    def store_camera_preset(self, preset_id: str) -> Future[PtzControlResult]:
        preset = next(
            (
                candidate
                for candidate in self._documents.document.camera_presets
                if candidate.id == preset_id
            ),
            None,
        )
        if preset is None:
            return _completed_ptz_control_failure(
                "ptz-camera-unavailable",
                PtzControlKind.STORE_PRESET,
                "ptz_preset_not_found",
            )
        binding = self._camera_ptz_binding(preset.camera_source_id)
        if binding is None:
            return _completed_ptz_control_failure(
                preset.camera_source_id,
                PtzControlKind.STORE_PRESET,
                "ptz_binding_unavailable",
            )
        ptz = self._ptz
        if ptz is None:
            return _completed_ptz_control_failure(
                preset.camera_source_id,
                PtzControlKind.STORE_PRESET,
                "ptz_executor_unavailable",
            )
        return ptz.store_preset(
            camera_source_id=preset.camera_source_id,
            binding=binding,
            preset=preset,
        )

    def store_current_camera_position(
        self,
        camera_source_id: str,
        name: str,
    ) -> tuple[PendingCameraPreset | None, Future[PtzControlResult]]:
        """Save where the camera points now as a new preset, on the camera itself.

        Returns the pending preset and the store future. Nothing is added to the
        document here: a store the camera refuses must leave no orphan preset, so
        the caller adds ``pending.stored(result.preset_token)`` on success. VISCA
        presets take the lowest number this camera does not use yet; ONVIF
        presets are created by the camera, which chooses the token.
        """
        binding = self._camera_ptz_binding(camera_source_id)
        if binding is None:
            return None, _completed_ptz_control_failure(
                camera_source_id, PtzControlKind.STORE_PRESET, "ptz_binding_unavailable",
            )
        ptz = self._ptz
        if ptz is None:
            return None, _completed_ptz_control_failure(
                camera_source_id, PtzControlKind.STORE_PRESET, "ptz_executor_unavailable",
            )
        if isinstance(binding, (ViscaIpPtzBinding, ViscaSerialPtzBinding)):
            presets = self._documents.document.camera_presets
            used: set[int] = set()
            for preset in presets:
                if preset.camera_source_id != camera_source_id:
                    continue
                try:
                    used.add(int(preset.remote_token, 0))
                except ValueError:
                    continue
            pending_id = new_identity()
            with self._preset_slot_lock:
                # A save the document now holds no longer needs its reservation.
                saved = {preset.id for preset in presets}
                for reserved_id in tuple(self._preset_slot_reservations):
                    if reserved_id in saved:
                        del self._preset_slot_reservations[reserved_id]
                # Saves still on their way to the camera or the document own
                # their slots too, or two quick saves would share one.
                used.update(
                    slot for camera, slot in self._preset_slot_reservations.values()
                    if camera == camera_source_id
                )
                free = next((number for number in range(1, 128) if number not in used), None)
                if free is None and 0 not in used:
                    free = 0
                if free is not None:
                    self._preset_slot_reservations[pending_id] = (camera_source_id, free)
            if free is None:
                return None, _completed_ptz_control_failure(
                    camera_source_id, PtzControlKind.STORE_PRESET, "ptz_preset_slots_full",
                )
            pending = PendingCameraPreset(pending_id, camera_source_id, name, str(free))
            try:
                future = ptz.store_preset(
                    camera_source_id=camera_source_id,
                    binding=binding,
                    preset=pending.stored(),
                )
            except BaseException:  # noqa: BLE001 - free the slot, then re-raise
                self.release_camera_preset_slot(pending_id)
                raise
            future.add_done_callback(
                lambda done: None if _ptz_future_succeeded(done)
                else self.release_camera_preset_slot(pending_id)
            )
            return pending, future
        create = getattr(ptz, "create_preset", None)
        if not callable(create):
            return None, _completed_ptz_control_failure(
                camera_source_id, PtzControlKind.CREATE_PRESET, "ptz_control_unsupported",
            )
        pending = PendingCameraPreset(new_identity(), camera_source_id, name)
        return pending, cast(
            Future[PtzControlResult],
            create(camera_source_id=camera_source_id, binding=binding, name=name),
        )

    def release_camera_preset_slot(self, preset_id: str) -> None:
        """Free the camera slot a save reserved: it failed, was abandoned, or is saved.

        Safe from any thread; releasing an unknown or already released id does
        nothing. A failed store releases its own slot.
        """
        with self._preset_slot_lock:
            self._preset_slot_reservations.pop(preset_id, None)

    def stop_engine(self) -> None:
        if self._profile_idle_waiter is not None:
            self._profile_idle_waiter.cancel()
            self._profile_idle_waiter = None
        self._native_track_has_video = self._ready_native_presentation = None
        self._canonical_content_in_flight = None
        self._take_reconciliation_required.clear()
        if self._profile_activation is not None:
            self._workspace.discard_collection_activation(
                self._profile_activation.activation
            )
            self._profile_activation = None
        self._profile_preview_scene_id = None
        self._delete_after_profile_activation = ""
        if self._engine is not None and self._engine_started:
            self._cancel_all_pending(cancel_native=True)
            self._engine.stop()
        else:
            self._cancel_all_pending(cancel_native=False)
        self._reset_local_camera_discovery()
        self._set_engine_ready(False)
        self._engine_started = False
        self._process_generation = ""
        self._hydrate_in_flight = None
        self._hydrate_dirty = False
        self._engine_document_revision = 0
        self._failed_takes.clear()
        self._layer_geometry_in_flight = None
        self._queued_layer_geometry.clear()
        self._set_last_engine_error_code("")
        self._outgoing_scenes.clear()
        self._outgoing_timer.stop()
        if self._applied_scenes:
            self._applied_scenes = ()
            self.applied_scenes_changed.emit(())

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._camera_refresh_timer.stop()
        subscription, self._camera_device_subscription = self._camera_device_subscription, None
        if subscription is not None:
            try:
                subscription.close()
            except Exception:  # noqa: BLE001 - notification teardown must not skip runtime cleanup
                log.warning("Could not close camera device notifications", exc_info=True)
        self.stop_all_camera_movements()
        self.stop_engine()
        self._unsubscribe_document()
        self._unsubscribe_runtime()
        self._unsubscribe_workspace()
        self._unsubscribe_projection()
        self._workspace.close()
        if self._unsubscribe_engine is not None:
            self._unsubscribe_engine()
        if self._ptz is not None:
            self._ptz.close()

    def _on_document_changed(self, change: SceneDocumentChange) -> None:
        previous_document = self._observed_document
        self._observed_document = change.document
        scene_ids = {scene.id for scene in change.document.scenes}
        self._automatic_media_scene_selections = {
            bus_id: replace(
                selection,
                return_scene_id=(selection.return_scene_id
                                 if selection.return_scene_id in scene_ids
                                 else change.document.scenes[0].id),
            )
            for bus_id, selection in self._automatic_media_scene_selections.items()
            if selection.scene_id in scene_ids
        }
        graph_record = scene_engine_graph_signature(change.document)
        graph_changed = graph_record != self._observed_graph_record
        self._observed_graph_record = graph_record
        self.document_changed.emit(change.document)
        if not graph_changed:
            previous_layers = {
                (scene.id, layer.id): layer
                for scene in previous_document.scenes
                for layer in scene.layers
            }
            for scene in change.document.scenes:
                for layer in scene.layers:
                    previous = previous_layers.get((scene.id, layer.id))
                    if layer.visible and previous is not None and (
                        previous.rect != layer.rect or previous.crop != layer.crop
                    ):
                        self._queue_layer_geometry(scene.id, layer, committed=True)
            self._dispatch_layer_geometry()
            return
        # The next snapshot includes all commits. Discard previews for the old
        # graph before any removed or replaced layer can reach the new graph.
        self._queued_layer_geometry.clear()
        self._cancel_all_pending(cancel_native=self._engine_ready)
        self._reconcile_desired(prepare=False)
        self._hydrate_if_ready()

    def _on_workspace_changed(self, change: SceneWorkspaceChange) -> None:
        if change.kind is not SceneWorkspaceChangeKind.ACTIVATED:
            self.scene_profiles_changed.emit(change)
            return
        self.stop_all_camera_movements()
        self._cancel_all_pending(cancel_native=self._engine_ready)
        self._unsubscribe_document()
        self._unsubscribe_runtime()
        self._documents = self._workspace.documents
        self._runtime = self._workspace.runtime
        self._unsubscribe_document = self._documents.subscribe(self._on_document_changed)
        self._unsubscribe_runtime = self._runtime.subscribe(self._on_runtime_changed)
        self._hydrate_in_flight = None
        self._hydrate_dirty = False
        self._engine_document_revision = 0
        self._failed_takes.clear()
        profile = self._profile_activation
        target_source_ids = {source.id for source in self._documents.document.sources}
        retained_health = (
            {source_id: event for source_id, event in profile.source_health.items()
             if source_id in target_source_ids}
            if self._committing_hydrated_profile and profile is not None
            else None
        )
        self._clear_source_health(retained=retained_health)
        if not self._committing_hydrated_profile:
            self._clear_output_health()
        self._observed_graph_record = scene_engine_graph_signature(self._documents.document)
        self._observed_document = self._documents.document
        self._layer_geometry_in_flight = None
        self._queued_layer_geometry.clear()
        self._preview_scene_id = self._profile_preview_scene_id
        self._automatic_media_scene_selections.clear()
        self._desired_scenes = self._resolve_desired_scenes()
        self._last_destination_enabled = self._destination_enabled()
        self._last_render_enabled = self._render_enabled()
        self._reconcile_content_ingress_demand()
        self._set_applied_scenes(())
        self.scene_profiles_changed.emit(change)
        self.document_changed.emit(self._documents.document)
        self.desired_scenes_changed.emit(self._desired_scenes)
        if not self._committing_hydrated_profile:
            self._hydrate_if_ready()

    def _on_runtime_changed(self, _state: SceneRuntimeState) -> None:
        previous = dict(self._last_destination_enabled)
        for bus_id, enabled in self._destination_enabled():
            if previous.get(bus_id) != enabled:
                self._expect_output_health(bus_id, enabled)
        self.runtime_changed.emit(_state)
        self._reconcile_engine_outputs()
        self._reconcile_desired(prepare=True)

    def _on_projection_changed(self) -> None:
        session_id = self._projection_session_id()
        if session_id != self._last_projection_session_id:
            self._native_track_has_video = self._ready_native_presentation = None
            self.editor_source_preview_invalidated.emit()
            category = content_category_for_projection(self._projection.state)
            self._empty_content_epoch = session_id if category is ContentCategory.IDLE else None
            self._pending_content_presentation_epoch = session_id
            self._require_pending_content_takes()
            self._last_projection_session_id = session_id
            # A failed content take belongs to that presentation, even when the
            # next playlist item uses the same scene. Keep unrelated failures.
            self._failed_takes = {
                (bus_id, scene_id)
                for bus_id, scene_id in self._failed_takes
                if scene_id not in self._scenes_using_content()
            }
            # Pinned outputs keep their return bases until automation resumes.
            self._automatic_media_scene_selections = {
                bus_id: selection
                for bus_id, selection in self._automatic_media_scene_selections.items()
                if self._runtime.state.output(bus_id).mode is OutputMode.MANUAL
            }
        self._notify_content_playing()
        self._reconcile_desired(prepare=True)

    def _require_pending_content_takes(self) -> None:
        if self._pending_content_presentation_epoch is None:
            return
        # Scene identity does not commit a content presentation. Every new
        # presentation, including native media and idle, needs an accepted Take.
        self._take_reconciliation_required.update(
            bus_id for bus_id, scene_id in self._applied_scenes
            if scene_id in self._scenes_using_content()
        )

    def _restore_frame_presentation(self) -> None:
        if self._content_source_kind() is ContentSourceKind.FRAMES:
            self._pending_content_presentation_epoch = self._projection_session_id()

    def _notify_content_playing(self) -> None:
        playing = self.content_is_playing
        if playing == self._last_content_playing:
            return
        self._last_content_playing = playing
        self.content_playing_changed.emit(playing)

    def _on_engine_event(self, event: SceneEngineEvent) -> None:
        self._async_engine_event.emit(event)

    def _consume_engine_event(self, event: object) -> None:
        if not isinstance(
            event,
            (
                EngineHealthEvent,
                SourceHealthEvent,
                OutputHealthEvent,
                FrameEgressReadyEvent,
                ProgramRecordingEvent,
                MeetingOutputEvent,
                MeetingAudioLevelsEvent,
                MediaPlaybackEvent,
                MediaPreviewUnavailableEvent,
                MediaPresentationReadyEvent,
                MediaTrackSelectedEvent,
                WindowTargetLostEvent,
            ),
        ):
            self._report_exception("event", RuntimeError("Invalid scene engine event"))
            return
        self.engine_event.emit(event)
        if isinstance(event, WindowTargetLostEvent):
            if self._engine_ready and (event.session_id, event.process_generation) == (
                self._session_id, self._process_generation,
            ):
                for target in self._combined_window_targets():
                    if (
                        target.visible
                        and target.target_id == event.target_id
                        and target.surface_endpoint == event.surface_endpoint
                        and target.surface_binding_id == event.surface_binding_id
                    ):
                        self.window_target_failed.emit(target)
                        break
            return
        if isinstance(event, OutputHealthEvent):
            if (
                not self._engine_ready
                or event.session_id != self._session_id
                or event.process_generation != self._process_generation
                or event.sequence != self._output_health_sequences.get(event.bus_id)
            ):
                return
            self._set_output_health(event.bus_id, event.state)
            return
        if isinstance(event, MediaPreviewUnavailableEvent):
            if (
                self._engine_ready
                and (event.session_id, event.process_generation) == (self._session_id, self._process_generation)
                and any(
                    target.visible
                    and target.bus_id is WindowOutputBus.PREVIEW
                    and target.surface_binding_id == event.surface_binding_id
                    for target in self._window_targets
                )
            ):
                self.media_preview_unavailable.emit()
            return
        if isinstance(event, (MediaTrackSelectedEvent, MediaPresentationReadyEvent)):
            if (
                not self._engine_ready or event.session_id != self._session_id
                or event.process_generation != self._process_generation
                or event.content_media_epoch != self._projection_session_id()
                or content_category_for_projection(self._projection.state) is not ContentCategory.VIDEO
            ):
                return
            self._native_track_has_video = event.has_video
            if isinstance(event, MediaTrackSelectedEvent):
                self._resolve_unclassified_media_selections(event.content_media_epoch, event.has_video)
                self._reconcile_desired(prepare=True)
                return
            previous_kind = self._content_source_kind()
            self._ready_native_presentation = event
            self._empty_content_epoch = None if event.has_video else event.content_media_epoch
            self._native_ready_revision += 1
            kind_changed = self._content_source_kind() is not previous_kind
            if kind_changed:
                self._pending_content_presentation_epoch = event.content_media_epoch
                self._require_pending_content_takes()
            self._resolve_unclassified_media_selections(event.content_media_epoch, event.has_video)
            if kind_changed:
                # Reclassify automation before resuming a prepared Take.
                self._reconcile_desired(prepare=False)
            waiting, self._waiting_native_take = self._waiting_native_take, None
            if waiting is not None:
                preparation, pending = waiting
                if not self._discard_superseded_take(preparation.bus_id, pending):
                    self._run_ptz_entry_actions(preparation, pending)
            self._reconcile_desired(prepare=True)
            return
        if isinstance(event, (FrameEgressReadyEvent, ProgramRecordingEvent, MeetingOutputEvent,
                              MeetingAudioLevelsEvent, MediaPlaybackEvent)):
            return
        if isinstance(event, SourceHealthEvent):
            if event.configuration_id:
                from solin.core.scenes.camera_catalog import camera_configuration_id

                profile = self._profile_activation
                document = (profile.snapshot.document
                            if profile is not None and self._profile_idle_waiter is None
                            else self._documents.document)
                source = next((item for item in document.sources if item.id == event.source_id), None)
                revision = (profile.snapshot.document.revision
                            if profile is not None and self._profile_idle_waiter is None
                            else self._hydrate_in_flight[1].document.revision
                            if self._hydrate_in_flight is not None
                            else self._engine_document_revision)
                if (source is None or not isinstance(source.configuration, LocalCameraConfig)
                        or camera_configuration_id(source.configuration) != event.configuration_id
                        or event.document_revision < revision):
                    return
            # Only fresh events from a dispatched profile belong to its commit.
            # Record before deduplication: a new source may reuse an old ID and
            # report the same value without inheriting that source's old cache.
            profile = self._profile_activation
            if self._engine_ready and profile is not None and self._profile_idle_waiter is None and any(
                source.id == event.source_id for source in profile.snapshot.document.sources
            ):
                if event.status is SourceHealthStatus.STOPPED:
                    profile.source_health.pop(event.source_id, None)
                else:
                    profile.source_health[event.source_id] = event
            previous = self._source_health.get(event.source_id)
            if event.status is SourceHealthStatus.STOPPED:
                if previous is not None:
                    self._source_health.pop(event.source_id, None)
                    self.source_health_changed.emit(event.source_id)
            elif previous != event:
                self._source_health[event.source_id] = event
                self.source_health_changed.emit(event.source_id)
                # Hydration publishes source health before its ACK commits the
                # target collection. Classify against the dispatched snapshot;
                # a profile staged behind idle preparation is not dispatched yet.
                profile = self._profile_activation
                health_document = (
                    profile.snapshot.document
                    if profile is not None and self._profile_idle_waiter is None
                    else self._documents.document
                )
                if event.status is SourceHealthStatus.FAILED and any(
                    source.id == event.source_id
                    and isinstance(source.configuration, SolinContentConfig)
                    and source.configuration.mode is SolinContentMode.PRESENTATION
                    and event.error_code.startswith("idle_")
                    for source in health_document.sources
                ):
                    self.idle_media_failed.emit(event.error_code)
            return
        if not isinstance(event, EngineHealthEvent) or not self._engine_started:
            return
        health = event.health
        if health.session_id != self._session_id:
            self._report_exception("event", RuntimeError("Stale scene engine session"))
            return
        if health.status is SceneEngineStatus.READY:
            generation_changed = health.process_generation != self._process_generation
            was_ready = self._engine_ready
            if generation_changed:
                self._clear_output_health()
                self._reset_local_camera_discovery()
                self._clear_source_health()
                self._reset_idle_update()
                self._native_track_has_video = self._ready_native_presentation = None
                self._canonical_content_in_flight = None
                self._clear_canonical_content_retry()
                self._restore_frame_presentation()
                self._cancel_all_pending(cancel_native=False)
                self._failed_takes.clear()
                self._layer_geometry_in_flight = None
                self._queued_layer_geometry.clear()
                self._hydrate_in_flight = None
                self._hydrate_dirty = False
                self._engine_document_revision = 0
                self._set_applied_scenes(())
            self._process_generation = health.process_generation
            self._set_engine_ready(True)
            if generation_changed or not was_ready:
                self._hydrate_if_ready()
            return
        if health.status in {
            SceneEngineStatus.STARTING,
            SceneEngineStatus.DEGRADED,
            SceneEngineStatus.FAILED,
            SceneEngineStatus.STOPPED,
        }:
            self._native_track_has_video = self._ready_native_presentation = None
            self._canonical_content_in_flight = None
            self._cancel_all_pending(cancel_native=False)
            self._reset_local_camera_discovery()
            self._set_engine_ready(False)
            self._clear_source_health()
            self._set_applied_scenes(())
            self._hydrate_in_flight = None
            self._hydrate_dirty = False
            self._engine_document_revision = 0
            self._layer_geometry_in_flight = None
            self._queued_layer_geometry.clear()
            self._failed_takes.clear()
            self.operational_state_changed.emit()

    def _reconcile_desired(self, *, prepare: bool) -> None:
        desired = self._resolve_desired_scenes()
        if desired != self._desired_scenes:
            self._desired_scenes = desired
            self._failed_takes.clear()
            self.desired_scenes_changed.emit(desired)
        self._reconcile_content_ingress_demand()
        if not prepare or not self._engine_ready:
            return
        if self._waiting_native_take is not None:
            preparation, pending = self._waiting_native_take
            if self._discard_superseded_take(preparation.bus_id, pending):
                return
        if self._hydrate_in_flight is not None or not self._applied_scenes:
            self._hydrate_if_ready()
            return
        self._schedule_next_take()

    def _schedule_next_take(
        self,
        *,
        skip: tuple[BusId, str] | None = None,
    ) -> None:
        """Serialize scene transactions, live Program first, editor last.

        Order is priority: the program feeds the virtual camera and the recording,
        the projection feeds the room, and the editor canvas is the one nobody is
        watching but the operator.
        """

        if (
            not self._engine_ready
            or self._hydrate_in_flight is not None
            or self._profile_activation is not None
            or not self._applied_scenes
        ):
            return
        source_kind = self._content_source_kind()
        preview_requires_presentation = (
            source_kind is not ContentSourceKind.IDLE and self._player_preview_visible()
        )
        audio_only = self._ready_native_presentation is not None and not self._ready_native_presentation.has_video
        publish_after_takes = preview_requires_presentation or audio_only
        if self._pending:
            if (
                publish_after_takes and self._player_preview_visible()
                and self._preview_can_publish_during_ptz()
            ):
                self._reconcile_canonical_content(source_kind, offscreen_only=True)
            return
        frame_routes = dict(self._render_enabled()) if (
            source_kind is ContentSourceKind.FRAMES and self._content_ingress is not None
        ) else dict.fromkeys(BusId, True)
        content_scenes = self._scenes_using_content()
        scenes_without_native_automation = (
            dict(self._resolve_desired_scenes(category=ContentCategory.IDLE))
            if source_kind is ContentSourceKind.NATIVE_MEDIA
            else {}
        )
        if not publish_after_takes:
            self._reconcile_canonical_content(source_kind, offscreen_only=not any(
                frame_routes[bus_id] and scene_id in content_scenes
                for bus_id, scene_id in self._desired_scenes
            ))
        for bus_id in (BusId.VIRTUAL_CAMERA, BusId.MEDIA_WINDOWS, BusId.EDITOR):
            desired_scene_id = self.desired_scene(bus_id)
            if skip == (bus_id, desired_scene_id):
                continue
            if (bus_id, desired_scene_id) in self._failed_takes:
                continue
            if (
                self.applied_scene(bus_id) != desired_scene_id
                or bus_id in self._take_reconciliation_required
            ):
                if not frame_routes[bus_id] and desired_scene_id in content_scenes:
                    # Thumbnail feeds observe content. Opening one must not take
                    # a delivery bus to a scene or run its entry actions.
                    continue
                requires_video_selection = (
                    desired_scene_id not in content_scenes
                    and desired_scene_id != scenes_without_native_automation.get(bus_id, desired_scene_id)
                )
                if requires_video_selection and self._native_track_has_video is not True:
                    continue
                self._prepare_take(
                    bus_id, desired_scene_id,
                    automatic_video_epoch=self._projection_session_id() if requires_video_selection else None,
                )
                return
        if publish_after_takes:
            # Route live outputs first. If no Take committed content, publish
            # the missing epoch directly for the graph's offscreen consumers.
            self._reconcile_canonical_content(source_kind, offscreen_only=True)

    def _preview_can_publish_during_ptz(self) -> bool:
        if not self._ptz_batches or self._hydrate_dirty:
            return False
        content_scenes = self._scenes_using_content()
        # Only bypass a local camera-only PTZ wait. Keep the live origins of
        # other delivery buses intact for the Takes queued behind it.
        return all(
            bus_id in self._ptz_batches
            and pending.content_presentation_id is None
            for bus_id, pending in self._pending.items()
        ) and all(
            self.applied_scene(bus_id) not in content_scenes
            for bus_id, render_enabled in self._render_enabled()
            if bus_id in self._pending or (render_enabled and bus_id in DELIVERY_BUSES)
        )

    def _reconcile_canonical_content(
        self, source_kind: ContentSourceKind, *, offscreen_only: bool,
    ) -> None:
        if self._engine is None or self._canonical_content_in_flight is not None:
            return
        if source_kind is ContentSourceKind.IDLE:
            if self._empty_content_epoch is None:
                self._clear_canonical_content_retry()
                return
        elif not offscreen_only or (
            source_kind is ContentSourceKind.FRAMES and not self._last_content_ingress_required
        ) or (
            source_kind is ContentSourceKind.NATIVE_MEDIA and (
                not self._player_preview_visible()
                or self._ready_native_presentation is None
                or self._native_ready_revision == self._preview_rejected_native_ready_revision
            )
        ):
            # A routed scene normally commits the presentation as part of its Take.
            self._clear_canonical_content_retry()
            return
        identity = self._canonical_content_identity(source_kind)
        if identity == self._canonical_content_sent:
            self._clear_canonical_content_retry()
            return
        retrying = identity == self._canonical_content_retry_identity
        if retrying and self._canonical_content_retry_timer.isActive():
            return
        request_id = self._request_id_factory()
        sequence = self._next_sequence()
        context = _PendingCanonicalContent(
            identity, request_id, sequence, self._content_demand_revision, self._native_ready_revision,
        )
        future = self._engine.set_content_presentation(
            identity.epoch, source_kind=source_kind,
            document_revision=identity.document_revision, request_id=request_id,
            sequence=sequence, deadline_ms=_TAKE_DEADLINE_MS,
        )
        self._canonical_content_in_flight = context
        self._track_future(future, "canonical_content", context, queued=True)
        if not retrying:
            self._clear_canonical_content_retry()

    def _canonical_content_identity(self, source_kind: ContentSourceKind) -> _CanonicalContentIdentity:
        return _CanonicalContentIdentity(
            self._process_generation, self._projection_session_id(),
            self._engine_document_revision, source_kind,
            idle_revision=self._idle_applied_revision if source_kind is ContentSourceKind.IDLE else None,
            frame_ingress=self._content_ingress if source_kind is ContentSourceKind.FRAMES else None,
        )

    def _finish_canonical_content(self, context: object, result: object, error: object) -> None:
        inflight = self._canonical_content_in_flight
        if inflight is None or context != inflight:
            return
        self._canonical_content_in_flight = None
        identity = inflight.identity
        if identity != self._canonical_content_identity(self._content_source_kind()):
            self._clear_canonical_content_retry()
            self._schedule_next_take()
            return
        if identity == self._canonical_content_sent:
            # A delivery Take already published this presentation.
            self._clear_canonical_content_retry()
            return
        if error is not None:
            if (
                isinstance(error, SceneEngineRequestTimeoutError)
                and self._retry_canonical_frame_publication(identity, inflight.demand_revision, error)
            ):
                return
            cancelled = isinstance(error, CancelledError)
            self._clear_canonical_content_retry(keep_error=not cancelled)
            if not cancelled:
                self._report_exception("canonical_content", error)
            if (
                isinstance(error, SceneEngineRequestTimeoutError)
                and identity.source_kind is ContentSourceKind.NATIVE_MEDIA
                and self._native_ready_revision != inflight.native_ready_revision
            ):
                self._schedule_next_take()
            return
        try:
            ack = self._validated_ack(
                result, request_id=inflight.request_id, sequence=inflight.sequence,
                document_revision=self._engine_document_revision,
            )
        except Exception as exc:  # noqa: BLE001 - untrusted engine response boundary
            self._clear_canonical_content_retry(keep_error=True)
            self._report_exception("canonical_content", exc)
            return
        if not ack.applied:
            if ack.error_code == "source_unavailable":
                if identity.source_kind is ContentSourceKind.NATIVE_MEDIA:
                    # The cached ready event can outlive the last frame at EOF.
                    # Replay may deliver fresh readiness before this ACK arrives.
                    self._preview_rejected_native_ready_revision = inflight.native_ready_revision
                    if self._native_ready_revision != inflight.native_ready_revision:
                        self._schedule_next_take()
                    return
                if self._retry_canonical_frame_publication(identity, inflight.demand_revision, ack):
                    return
            self._clear_canonical_content_retry(keep_error=True)
            self._report_rejection("canonical_content", ack)
        else:
            self._canonical_content_sent = identity
            self._clear_canonical_content_retry(keep_error=True)
            if self._last_engine_error[1] == "canonical_content":
                self._set_last_engine_error_code("")

    def _retry_canonical_frame_publication(
        self, identity: _CanonicalContentIdentity, demand_revision: int,
        failure: SceneEngineRequestTimeoutError | SceneEngineAck,
    ) -> bool:
        if identity.source_kind is not ContentSourceKind.FRAMES or identity.frame_ingress is None:
            return False
        if self._recover_interrupted_frame_request(demand_revision):
            self._schedule_next_take()
            return True

        # The frame can reach the renderer after the command deadline. Recheck
        # the current route and presentation through the scheduler on retry.
        timer = self._canonical_content_retry_timer
        if self._canonical_content_retry_identity == identity:
            timer.start(min(timer.interval() * 2, _CANONICAL_CONTENT_RETRY_MAX_MS))
        else:
            self._canonical_content_retry_identity = identity
            timer.start(_CANONICAL_CONTENT_RETRY_INITIAL_MS)
            if isinstance(failure, SceneEngineAck):
                self._report_rejection("canonical_content", failure)
            else:
                self._report_exception("canonical_content", failure)
        return True

    def _clear_canonical_content_retry(self, *, keep_error: bool = False) -> None:
        if self._canonical_content_retry_identity is not None:
            self._canonical_content_retry_identity = None
            self._canonical_content_retry_timer.stop()
            if not keep_error and self._last_engine_error[1] == "canonical_content":
                self._set_last_engine_error_code("")

    def _reconcile_engine_outputs(self) -> None:
        destinations = self._destination_enabled()
        previous_destinations = dict(self._last_destination_enabled)
        self._last_destination_enabled = destinations
        renders = self._render_enabled()
        previous_renders = dict(self._last_render_enabled)
        self._last_render_enabled = renders
        self._reconcile_content_ingress_demand()
        if self._engine is None or not self._engine_ready:
            return
        if self._hydrate_in_flight is not None or not self._applied_scenes:
            self._hydrate_if_ready()
            return
        for bus_id, enabled in destinations:
            if previous_destinations.get(bus_id) == enabled:
                continue
            request_id = self._request_id_factory()
            sequence = self._next_sequence()
            self._expect_output_health(bus_id, enabled, sequence)
            future = self._engine.set_output_enabled(
                bus_id,
                enabled,
                request_id=request_id,
                sequence=sequence,
                deadline_ms=_OUTPUT_LIFECYCLE_DEADLINE_MS,
            )
            self._track_future(
                future,
                "output",
                (
                    request_id,
                    sequence,
                    bus_id,
                    enabled,
                    self._engine_document_revision,
                ),
            )
        for bus_id, enabled in renders:
            if previous_renders.get(bus_id) == enabled:
                continue
            request_id = self._request_id_factory()
            sequence = self._next_sequence()
            future = self._engine.set_render_enabled(
                bus_id,
                enabled,
                request_id=request_id,
                sequence=sequence,
                deadline_ms=_TAKE_DEADLINE_MS,
            )
            self._track_future(
                future,
                "render",
                (
                    request_id,
                    sequence,
                    bus_id,
                    enabled,
                    self._engine_document_revision,
                ),
            )

    def _hydrate_if_ready(self) -> None:
        if self._engine is None or not self._engine_ready:
            return
        if self._idle_in_flight is not None:
            self._hydrate_dirty = True
            return
        if self._pending:
            self._hydrate_dirty = True
            return
        if self._layer_geometry_in_flight is not None:
            self._hydrate_dirty = True
            return
        if self._hydrate_in_flight is not None:
            _, snapshot = self._hydrate_in_flight
            # Scene choices reconcile through Takes after this snapshot. Only
            # graph or output changes need another hydration.
            if (
                scene_engine_graph_signature(self._documents.document)
                != scene_engine_graph_signature(snapshot.document)
                or self._render_enabled() != snapshot.render_enabled
                or self._destination_enabled() != snapshot.output_enabled
                or self._content_ingress != snapshot.content_ingress
                or self._preview_egress != snapshot.preview_egress
                or self._program_egress != snapshot.program_egress
                or self._combined_window_targets() != snapshot.window_targets
            ):
                self._hydrate_dirty = True
            return
        request_id = self._request_id_factory()
        sequence = self._next_sequence()
        snapshot = SceneEngineSnapshot(
            session_id=self._session_id,
            sequence=sequence,
            document=self._documents.document,
            active_scenes=self._hydration_active_scenes(),
            render_enabled=self._render_enabled(),
            output_enabled=self._destination_enabled(),
            content_ingress=self._content_ingress,
            preview_egress=self._preview_egress,
            program_egress=self._program_egress,
            window_targets=self._combined_window_targets(),
            idle_screen=self._idle_screen,
        )
        context = (request_id, snapshot)
        self._hydrate_in_flight = context
        self._hydrate_dirty = False
        self.operational_state_changed.emit()
        self._expect_snapshot_output_health(snapshot)
        future = self._engine.hydrate(
            snapshot,
            request_id=request_id,
            deadline_ms=_HYDRATE_DEADLINE_MS,
        )
        self._track_future(future, "hydrate", context)

    def _hydration_active_scenes(self) -> tuple[tuple[BusId, str], ...]:
        """Preserve on-air ownership while graph topology is replaced."""

        scene_ids = {scene.id for scene in self._documents.document.scenes}
        applied = {
            bus_id: scene_id for bus_id, scene_id in self._applied_scenes
            if scene_id in scene_ids
        }
        if len(applied) == len(BusId):
            return self._applied_scenes

        category = self._automation_category()
        # A video track can activate a scene that renders independently of its frames.
        if category is ContentCategory.VIDEO and self._native_track_has_video is not True:
            category = ContentCategory.IDLE
        fallback = self._resolve_desired_scenes(category=category)
        if category is ContentCategory.VIDEO and self._ready_native_presentation is None:
            idle_fallback = dict(self._resolve_desired_scenes(category=ContentCategory.IDLE))
            content_scenes = self._scenes_using_content()
            fallback = tuple(
                (bus_id, idle_fallback[bus_id] if scene_id in content_scenes else scene_id)
                for bus_id, scene_id in fallback
            )
        return tuple(
            (bus_id, applied.get(bus_id, scene_id)) for bus_id, scene_id in fallback
        )

    def _dispatch_layer_geometry(self) -> None:
        if (
            self._engine is None
            or not self._engine_ready
            or self._hydrate_in_flight is not None
            or self._profile_activation is not None
            or self._hydrate_dirty
            or not self._applied_scenes
            or self._layer_geometry_in_flight is not None
            or not self._queued_layer_geometry
        ):
            return
        key = next(iter(self._queued_layer_geometry))
        scene_id, _layer_id = key
        layer, committed, retry_count = self._queued_layer_geometry.pop(key)
        context = _PendingLayerGeometry(
            request_id=self._request_id_factory(),
            sequence=self._next_sequence(),
            document_revision=self._engine_document_revision,
            scene_id=scene_id,
            layer=layer,
            committed=committed,
            retry_count=retry_count,
        )
        self._layer_geometry_in_flight = context
        try:
            future = self._engine.preview_layer_geometry(
                BusId.MEDIA_WINDOWS,
                scene_id,
                layer,
                document_revision=context.document_revision,
                request_id=context.request_id,
                sequence=context.sequence,
                deadline_ms=_LAYER_GEOMETRY_DEADLINE_MS,
            )
        except Exception as exc:  # noqa: BLE001 - engine dispatch boundary
            self._finish_layer_geometry(context, error=exc)
            return
        self._track_future(future, "layer_geometry", context)

    def _combined_window_targets(self) -> tuple[OutputWindowTarget, ...]:
        """Projection targets plus the editor preview target (if any)."""
        if self._editor_preview_target is None:
            return self._window_targets
        return self._window_targets + (self._editor_preview_target,)

    def set_editor_preview_target(self, target: OutputWindowTarget | None) -> None:
        """Install (or clear) the editor's direct-GPU preview window target.

        Dispatched together with the projection targets; safe to call before the
        engine is ready (it's picked up on the next dispatch)."""
        if target is not None and not isinstance(target, OutputWindowTarget):
            raise TypeError("editor preview target must be an OutputWindowTarget or None")
        if target is not None:
            target = self._assign_surface_binding(target, self._editor_preview_target)
        if target == self._editor_preview_target:
            return
        self._editor_preview_target = target
        self._dispatch_window_targets()

    def _dispatch_window_targets(self, *, may_retry: bool = True) -> None:
        if self._engine is None or not self._engine_ready:
            return
        context = _PendingWindowTargets(
            request_id=self._request_id_factory(),
            sequence=self._next_sequence(),
            document_revision=self._engine_document_revision,
            process_generation=self._process_generation,
            targets=self._combined_window_targets(),
            may_retry=may_retry,
        )
        self._last_window_targets_sequence = context.sequence
        try:
            future = self._engine.set_window_targets(
                context.targets,
                request_id=context.request_id,
                sequence=context.sequence,
                deadline_ms=_TAKE_DEADLINE_MS,
            )
        except Exception as exc:  # noqa: BLE001 - engine dispatch boundary
            self._report_exception("window_targets", exc)
            return
        self._track_future(future, "window_targets", context)

    def _window_targets_current(self, context: _PendingWindowTargets) -> bool:
        return (
            self._engine_ready
            and context.process_generation == self._process_generation
            and context.sequence == self._last_window_targets_sequence
            and context.targets == self._combined_window_targets()
        )

    def _prepare_take(self, bus_id: BusId, scene_id: str, *, automatic_video_epoch: int | None) -> None:
        if self._engine is None:
            return
        current = self._pending.get(bus_id)
        if current is not None:
            if current.scene_id == scene_id:
                return
            # Preparation and Take share the sidecar's ordered control stream.
            # Queueing another preparation here only puts its cancellation behind
            # the expensive work that it is meant to cancel, and can starve the
            # heartbeat during rapid selection.  Desired state already records the
            # newest scene, so let the one in-flight transaction reach a safe
            # boundary and reconcile exactly once from its completion callback.
            if bus_id not in self._ptz_batches:
                return
            # PTZ is the only pending stage which can be cancelled locally before
            # another native command is issued.
            self._cancel_pending(bus_id, cancel_native=True)
        request_id = self._request_id_factory()
        sequence = self._next_sequence()
        content_source_kind = self._content_source_kind()
        uses_content = scene_id in self._scenes_using_content()
        pending = _PendingTake(
            scene_id=scene_id,
            prepare_request_id=request_id,
            prepare_sequence=sequence,
            document_revision=self._engine_document_revision,
            automatic_video_epoch=automatic_video_epoch,
            content_presentation_id=(
                self._projection_session_id()
                if uses_content else None
            ),
            idle_revision=(
                self._idle_applied_revision
                if uses_content and content_source_kind is ContentSourceKind.IDLE else None
            ),
            content_source_kind=content_source_kind,
            content_demand_revision=self._content_demand_revision,
            frame_ingress=(
                self._content_ingress if uses_content and content_source_kind is ContentSourceKind.FRAMES else None
            ),
        )
        self._pending[bus_id] = pending
        # The editor canvas wants an instant cut to whatever is selected; the
        # delivery outputs animate with the scene's own transition.
        transition = (
            TransitionSpec(TransitionKind.CUT, 0)
            if bus_id is BusId.EDITOR
            else self._documents.effective_transition(scene_id)
        )
        # Every producer uses the visual presentation identity. Native media must
        # resolve its source at Take, without waiting for app ingress in Prepare.
        future = self._engine.prepare_scene(
            bus_id,
            scene_id,
            transition=transition,
            document_revision=pending.document_revision,
            request_id=request_id,
            sequence=sequence,
            deadline_ms=_PREPARE_DEADLINE_MS,
            content_media_epoch=pending.content_presentation_id,
            content_source_kind=content_source_kind,
        )
        # Projection publishes its identity before enqueueing open_media. Even
        # an already-completed native Prepare must yield to that caller before
        # Take can wait for the decoder on the engine's ordered command stream.
        self._track_future(
            future, "prepare", (bus_id, pending),
            queued=content_source_kind is ContentSourceKind.NATIVE_MEDIA,
        )

    def _run_ptz_entry_actions(
        self,
        preparation: ScenePreparation,
        expected: _PendingTake,
    ) -> None:
        scene = self._documents.document.scene(preparation.scene_id)
        # Entry actions physically move PTZ heads, so only the program take drives
        # them — an editor selection or a projection take must never swing a camera.
        if preparation.bus_id is not BusId.VIRTUAL_CAMERA or not scene.entry_actions:
            self._take_prepared(preparation)
            return
        document = self._documents.document
        preset_by_id = {preset.id: preset for preset in document.camera_presets}
        contexts: list[_PtzActionContext] = []
        for action in scene.entry_actions:
            preset = preset_by_id[action.preset_id]
            source = document.source(preset.camera_source_id)
            configuration = source.configuration
            if not isinstance(configuration, (LocalCameraConfig, RtspCameraConfig)):
                future = _completed_ptz_failure(
                    preset.id,
                    preset.camera_source_id,
                    "ptz_camera_configuration_invalid",
                )
            elif configuration.ptz_binding is None:
                future = _completed_ptz_failure(
                    preset.id,
                    preset.camera_source_id,
                    "ptz_binding_unavailable",
                )
            elif self._ptz is None:
                future = _completed_ptz_failure(
                    preset.id,
                    preset.camera_source_id,
                    "ptz_executor_unavailable",
                )
            else:
                try:
                    future = self._ptz.recall(
                        camera_source_id=preset.camera_source_id,
                        binding=configuration.ptz_binding,
                        preset=preset,
                        timeout_ms=action.timeout_ms,
                    )
                except (RuntimeError, TypeError, ValueError):
                    future = _completed_ptz_failure(
                        preset.id,
                        preset.camera_source_id,
                        "ptz_recall_failed",
                    )
            contexts.append(
                _PtzActionContext(
                    bus_id=preparation.bus_id,
                    expected=expected,
                    preparation=preparation,
                    action=action,
                    camera_source_id=preset.camera_source_id,
                    future=future,
                )
            )
        batch = _PendingPtzBatch(
            expected=expected,
            preparation=preparation,
            remaining={context.future for context in contexts},
            blocking_error_codes=[],
        )
        self._ptz_batches[preparation.bus_id] = batch
        for context in contexts:
            self._track_future(context.future, "ptz", context)
        if self._player_preview_visible() and self._ptz_batches.get(preparation.bus_id) is batch:
            self._schedule_next_take()

    def _take_prepared(self, preparation: ScenePreparation) -> None:
        if self._engine is None:
            return
        pending = self._pending.get(preparation.bus_id)
        if (
            pending is None
            or pending.prepare_request_id != preparation.request_id
            or pending.scene_id != preparation.scene_id
        ):
            return
        if self._discard_superseded_take(preparation.bus_id, pending):
            return
        request_id = self._request_id_factory()
        sequence = self._next_sequence()
        pending = replace(
            pending,
            take_request_id=request_id,
            take_sequence=sequence,
        )
        self._pending[preparation.bus_id] = pending
        future = self._engine.take_prepared(
            preparation,
            request_id=request_id,
            sequence=sequence,
            deadline_ms=_TAKE_DEADLINE_MS,
        )
        self._track_future(future, "take", (preparation.bus_id, pending))

    def _track_future(
        self,
        future: Future[Any],
        operation: str,
        context: object,
        *,
        queued: bool = False,
    ) -> None:
        delivery = self._queued_async_result if queued else self._async_result

        def completed(result_future: Future[Any]) -> None:
            try:
                result = result_future.result()
                error: BaseException | None = None
            except BaseException as exc:  # noqa: BLE001 - async process boundary
                result = None
                error = exc
            delivery.emit((operation, context, result, error))

        future.add_done_callback(completed)

    @Slot(object)
    def _consume_async_result(self, payload: object) -> None:
        values = _context_tuple(payload, 4, "async result")
        operation, context, result, error = values
        if operation == "camera_recovery":
            generation, revision = _context_tuple(context, 2, "camera recovery")
            if (generation, revision) == self._camera_recovery_dispatch:
                self._camera_recovery_dispatch = None
            if not self._closed and generation == self._process_generation:
                if error is not None:
                    log.warning("Local camera reconciliation failed (%s)", type(error).__name__)
                elif (isinstance(result, SceneEngineAck) and result.applied
                        and revision == self._camera_recovery_revision):
                    self._camera_recovery_revision = None
            return
        if operation == "camera_modes":
            self._finish_camera_modes(context, result, error)
            return
        if operation == "local_cameras":
            request_id, revision = _context_tuple(context, 2, "local camera inventory")
            if request_id != self._local_camera_request_id:
                return
            if revision != self._camera_devices_revision:
                self._local_camera_request_id = ""
                self._local_camera_future = None
                self._set_local_cameras(self._local_cameras, force=True)
                self._schedule_camera_inventory_refresh()
                return
            if error is not None:
                self._fail_local_camera_discovery(error)
                return
            try:
                self._handle_local_cameras(request_id, result)
            except Exception as failure:  # noqa: BLE001 - metadata cannot change engine health
                self._fail_local_camera_discovery(failure)
            return
        if operation == "canonical_content":
            self._finish_canonical_content(context, result, error)
            return
        if operation == "thumbnail_egress":
            self._finish_thumbnail_egress(context, result, error)
            return
        if operation == "idle_screen":
            self._finish_idle_screen(context, result, error)
            return
        if (
            operation == "window_targets" and isinstance(context, _PendingWindowTargets)
            and not self._window_targets_current(context)
        ):
            return
        if (
            (operation == "prepare" or operation == "take" and error is not None)
            and isinstance(context, tuple)
            and len(context) == 2
            and isinstance(context[0], BusId)
            and isinstance(context[1], _PendingTake)
            and self._discard_superseded_take(context[0], context[1])
        ):
            return
        if error is not None:
            if operation == "layer_geometry":
                self._finish_layer_geometry(context, error=error)
                return
            if operation == "profile_hydrate":
                self._fail_profile_activation(context, error)
                return
            if operation == "ptz":
                self._handle_ptz_exception(context)
                return
            if operation == "start":
                self._set_engine_ready(False)
            if (
                operation in {"prepare", "take"}
                and (
                    isinstance(error, SceneEngineRequestTimeoutError)
                    or isinstance(error, SceneEngineCommandRejectedError) and error.error_code == "source_unavailable"
                )
                and self._recover_rejected_frame_take(context)
            ):
                return
            self._clear_failed_pending(operation, context)
            if isinstance(error, CancelledError):
                if operation == "hydrate":
                    self._finish_hydration(context)
                return
            self._report_exception(operation, error)
            if operation == "hydrate":
                self._finish_hydration(context)
            return
        hydration_applied = False
        try:
            if operation == "start":
                self._handle_started(result)
            elif operation == "hydrate":
                hydration_applied = self._handle_hydrated(context, result)
            elif operation == "profile_hydrate":
                self._handle_profile_hydrated(context, result)
            elif operation == "prepare":
                self._handle_prepared(context, result)
            elif operation == "take":
                self._handle_taken(context, result)
            elif operation == "output":
                self._handle_output_ack("output", context, result)
            elif operation == "render":
                self._handle_output_ack("render", context, result)
            elif operation == "window_targets":
                self._handle_window_targets_ack(context, result)
            elif operation == "ptz":
                self._handle_ptz_result(context, result)
            elif operation == "layer_geometry":
                self._finish_layer_geometry(context, result=result)
        except Exception as exc:  # noqa: BLE001 - untrusted engine response boundary
            self._clear_failed_pending(operation, context)
            self._report_exception(operation, exc)
            if operation == "profile_hydrate":
                if (
                    isinstance(context, _PendingProfileActivation)
                    and self._profile_activation == context
                ):
                    self._workspace.discard_collection_activation(context.activation)
                    self._profile_activation = None
                self._profile_preview_scene_id = None
                self._delete_after_profile_activation = ""
                self._hydrate_if_ready()
                self.operational_state_changed.emit()
        finally:
            if operation == "hydrate":
                self._finish_hydration(context, applied=hydration_applied)

    def _handle_started(self, result: object) -> None:
        if not isinstance(result, SceneEngineCapabilities):
            raise RuntimeError("Scene engine returned invalid capabilities")
        generation_changed = result.process_generation != self._process_generation
        was_ready = self._engine_ready
        if generation_changed:
            self._clear_output_health()
            self._reset_local_camera_discovery()
            self._restore_frame_presentation()
        self._process_generation = result.process_generation
        self._set_engine_ready(True)
        self.engine_capabilities_changed.emit(result)
        if generation_changed or not was_ready:
            self._hydrate_if_ready()

    def _handle_hydrated(self, context: object, result: object) -> bool:
        if context != self._hydrate_in_flight:
            return False
        request_id, snapshot = _context_tuple(context, 2, "hydration")
        if not isinstance(request_id, str) or not isinstance(snapshot, SceneEngineSnapshot):
            raise RuntimeError("Invalid hydration context")
        ack = self._validated_ack(
            result,
            request_id=request_id,
            sequence=snapshot.sequence,
            document_revision=snapshot.document.revision,
        )
        if not ack.applied:
            self._report_rejection("hydrate", ack)
            return False
        self._set_last_engine_error_code("")
        self._engine_document_revision = snapshot.document.revision
        self._idle_applied_revision = snapshot.idle_screen.revision
        self._failed_takes.clear()
        self._set_applied_scenes(snapshot.active_scenes)
        # Hydration records routes, not a committed content epoch. Restore the
        # Take obligation even when recovery cleared the applied scene cache.
        self._require_pending_content_takes()
        if self._hydrate_dirty:
            return True
        self._schedule_next_take()
        return True

    def _handle_profile_hydrated(self, context: object, result: object) -> None:
        if not isinstance(context, _PendingProfileActivation):
            raise RuntimeError("Invalid Scene profile hydration context")
        if context != self._profile_activation:
            return
        ack = self._validated_ack(
            result,
            request_id=context.request_id,
            sequence=context.snapshot.sequence,
            document_revision=context.snapshot.document.revision,
        )
        if not ack.applied:
            self._workspace.discard_collection_activation(context.activation)
            self._profile_activation = None
            self._profile_preview_scene_id = None
            self._delete_after_profile_activation = ""
            self._report_rejection("profile_hydrate", ack)
            self._dispatch_layer_geometry()
            self.operational_state_changed.emit()
            self._schedule_next_take()
            self._dispatch_idle_screen()
            return
        self._committing_hydrated_profile = True
        try:
            self._workspace.commit_collection_activation(context.activation)
        finally:
            self._committing_hydrated_profile = False
            self._profile_activation = None
            self._profile_preview_scene_id = None
        self._set_last_engine_error_code("")
        self._engine_document_revision = context.snapshot.document.revision
        self._idle_applied_revision = context.snapshot.idle_screen.revision
        self._failed_takes.clear()
        self._observed_graph_record = scene_engine_graph_signature(context.snapshot.document)
        self._set_applied_scenes(context.snapshot.active_scenes)
        self._require_pending_content_takes()
        delete_collection_id = self._delete_after_profile_activation
        self._delete_after_profile_activation = ""
        if delete_collection_id:
            self._workspace.delete_collection(delete_collection_id)
        self.operational_state_changed.emit()
        self._schedule_next_take()
        self._dispatch_idle_screen()
        self._dispatch_window_targets()

    def _fail_profile_activation(self, context: object, error: object) -> None:
        if not isinstance(context, _PendingProfileActivation):
            self._report_exception("profile_hydrate", error)
            return
        if context != self._profile_activation:
            return
        self._workspace.discard_collection_activation(context.activation)
        self._profile_activation = None
        self._profile_preview_scene_id = None
        self._delete_after_profile_activation = ""
        if not isinstance(error, CancelledError):
            self._report_exception("profile_hydrate", error)
        self._dispatch_layer_geometry()
        self.operational_state_changed.emit()
        self._schedule_next_take()
        self._dispatch_idle_screen()

    def _handle_prepared(self, context: object, result: object) -> None:
        bus_id, expected = _context_tuple(context, 2, "prepare")
        if not isinstance(bus_id, BusId) or not isinstance(expected, _PendingTake):
            raise RuntimeError("Invalid prepare context")
        if self._pending.get(bus_id) != expected:
            return
        if not isinstance(result, ScenePreparation):
            raise RuntimeError("Scene engine returned an invalid preparation")
        if (
            result.session_id != self._session_id
            or result.process_generation != self._process_generation
        ):
            raise RuntimeError("Scene engine preparation belongs to a stale process")
        self._validate_response_identity(
            request_id=result.request_id,
            sequence=result.sequence,
            document_revision=result.document_revision,
            expected_request_id=expected.prepare_request_id,
            expected_sequence=expected.prepare_sequence,
            expected_document_revision=expected.document_revision,
        )
        if result.bus_id is not bus_id or result.scene_id != expected.scene_id:
            raise RuntimeError("Scene engine prepared a different scene")
        if self._discard_superseded_take(bus_id, expected):
            return
        if result.fallback_applied:
            log.warning(
                "Scene transition fell back to Cut (%s)",
                result.fallback_reason,
            )
            self.transition_fallback.emit(
                self.tr("The selected transition is unavailable. The scene was cut instead.")
            )
        if (
            expected.content_presentation_id is not None
            and expected.content_source_kind is ContentSourceKind.NATIVE_MEDIA
            and (
                self._ready_native_presentation is None
                or expected.content_presentation_id != self._ready_native_presentation.content_media_epoch
            )
        ):
            # The decoder must resolve the incoming presentation before starting
            # a transition, including when its visual content is empty.
            # Keep the ordered transaction pending while loading; Take's deadline
            # bounds application of a ready presentation, not network startup.
            self._waiting_native_take = result, expected
            return
        self._run_ptz_entry_actions(result, expected)

    def _handle_taken(self, context: object, result: object) -> None:
        bus_id, expected = _context_tuple(context, 2, "take")
        if not isinstance(bus_id, BusId) or not isinstance(expected, _PendingTake):
            raise RuntimeError("Invalid take context")
        if self._pending.get(bus_id) != expected:
            return
        ack = self._validated_ack(
            result,
            request_id=expected.take_request_id,
            sequence=expected.take_sequence,
            document_revision=expected.document_revision,
        )
        if not ack.applied:
            if self._discard_superseded_take(bus_id, expected):
                return
            if ack.error_code == "source_unavailable" and self._recover_rejected_frame_take(context):
                return
            self._clear_failed_pending("take", context)
            self._report_rejection("take", ack)
            return
        self._pending.pop(bus_id, None)
        if (
            (expected.content_presentation_id is not None and (
                expected.content_presentation_id != self._projection_session_id()
                or expected.content_source_kind is not self._content_source_kind()
            ))
            or (expected.idle_revision is not None
                and expected.idle_revision != self._idle_applied_revision)
        ):
            self._take_reconciliation_required.add(bus_id)
        else:
            self._take_reconciliation_required.discard(bus_id)
            if expected.content_presentation_id is not None:
                self._canonical_content_sent = _CanonicalContentIdentity(
                    self._process_generation, expected.content_presentation_id,
                    expected.document_revision, expected.content_source_kind,
                    idle_revision=expected.idle_revision,
                    frame_ingress=expected.frame_ingress,
                )
        if not self._take_reconciliation_required:
            self._pending_content_presentation_epoch = None
        applied = dict(self._applied_scenes)
        applied[bus_id] = expected.scene_id
        self._set_applied_scenes(
            tuple((candidate, applied[candidate]) for candidate in BusId if candidate in applied)
        )
        self._set_last_engine_error_code("")
        self._continue_pending_reconciliation(bus_id, expected.scene_id)

    def _handle_ptz_exception(self, context: object) -> None:
        if not isinstance(context, _PtzActionContext):
            self._report_exception("ptz", RuntimeError("Invalid PTZ context"))
            return
        result = PtzRecallResult(
            request_id="ptz-exception",
            camera_source_id=context.camera_source_id,
            preset_id=context.action.preset_id,
            status=PtzRecallStatus.FAILED,
            error_code="ptz_recall_failed",
        )
        self._complete_ptz_action(context, result)

    def _handle_ptz_result(self, context: object, result: object) -> None:
        if not isinstance(context, _PtzActionContext):
            raise RuntimeError("Invalid PTZ context")
        if not isinstance(result, PtzRecallResult):
            raise RuntimeError("PTZ executor returned an invalid result")
        if (
            result.camera_source_id != context.camera_source_id
            or result.preset_id != context.action.preset_id
        ):
            raise RuntimeError("PTZ executor returned a mismatched result")
        self._complete_ptz_action(context, result)

    def _complete_ptz_action(
        self,
        context: _PtzActionContext,
        result: PtzRecallResult,
    ) -> None:
        batch = self._ptz_batches.get(context.bus_id)
        if (
            batch is None
            or batch.expected != context.expected
            or batch.preparation != context.preparation
            or context.future not in batch.remaining
            or self._pending.get(context.bus_id) != context.expected
        ):
            return
        if self._discard_superseded_take(context.bus_id, context.expected):
            return
        batch.remaining.remove(context.future)
        if not result.succeeded and context.action.on_timeout is PtzTimeoutPolicy.KEEP_CURRENT:
            batch.blocking_error_codes.append(result.error_code or "ptz_recall_failed")
        self.ptz_event.emit(
            ScenePtzEvent(
                bus_id=context.bus_id,
                scene_id=context.preparation.scene_id,
                camera_source_id=context.camera_source_id,
                preset_id=context.action.preset_id,
                policy=context.action.on_timeout,
                result=result,
            )
        )
        if self._discard_superseded_take(context.bus_id, context.expected):
            return
        if batch.remaining:
            return
        self._ptz_batches.pop(context.bus_id, None)
        if batch.blocking_error_codes:
            if self._engine is not None:
                self._engine.cancel_preparation(context.expected.prepare_request_id)
            self._pending.pop(context.bus_id, None)
            self._failed_takes.add(
                (context.bus_id, context.expected.scene_id)
            )
            self.engine_error.emit(
                f"Scene PTZ recall blocked Take ({batch.blocking_error_codes[0]})"
            )
            self._schedule_next_take(
                skip=(context.bus_id, context.expected.scene_id),
            )
            return
        self._take_prepared(context.preparation)

    def _handle_output_ack(
        self,
        operation: str,
        context: object,
        result: object,
    ) -> None:
        request_id, sequence, _bus_id, _enabled, document_revision = _context_tuple(
            context,
            5,
            operation,
        )
        if (
            not isinstance(request_id, str)
            or not isinstance(sequence, int)
            or not isinstance(document_revision, int)
        ):
            raise RuntimeError(f"Invalid {operation} context")
        ack = self._validated_ack(
            result,
            request_id=request_id,
            sequence=sequence,
            document_revision=document_revision,
        )
        if not ack.applied:
            self._report_rejection(operation, ack)
            return
        self._set_last_engine_error_code("")

    def _handle_window_targets_ack(self, context: object, result: object) -> None:
        if not isinstance(context, _PendingWindowTargets):
            raise RuntimeError("Invalid window targets context")
        ack = self._validated_ack(
            result,
            request_id=context.request_id,
            sequence=context.sequence,
            document_revision=context.document_revision,
        )
        if not ack.applied:
            live_target_ids = {target.target_id for target in context.targets if target.visible}
            if not live_target_ids.issuperset(ack.failed_target_ids):
                raise RuntimeError("Window target acknowledgement refers to an unrequested target")
            if ack.failed_target_ids and context.may_retry:
                # Reconcile in place. The transport keeps bindings that already match.
                self._dispatch_window_targets(may_retry=False)
                return
            self._report_rejection("window_targets", ack)
            for target in context.targets:
                # A notification can synchronously replace its owner's target.
                if (
                    target.target_id in ack.unbound_target_ids
                    and self._process_generation == context.process_generation
                    and self._engine_ready
                    and target in self._combined_window_targets()
                ):
                    self.window_target_failed.emit(target)
            return
        self._set_last_engine_error_code("")

    def _handle_local_cameras(self, context: object, result: object) -> None:
        if not isinstance(context, str):
            raise RuntimeError("Invalid local camera discovery context")
        if context != self._local_camera_request_id:
            return
        if not isinstance(result, LocalCameraDiscovery):
            raise RuntimeError("Scene engine returned invalid local cameras")
        self._local_camera_request_id = ""
        self._local_camera_future = None
        self._camera_inventory_revision = self._camera_devices_revision
        self._set_local_cameras(result, force=True)

    def _validated_ack(
        self,
        result: object,
        *,
        request_id: str,
        sequence: int,
        document_revision: int,
    ) -> SceneEngineAck:
        if not isinstance(result, SceneEngineAck):
            raise RuntimeError("Scene engine returned an invalid acknowledgement")
        if (
            result.session_id != self._session_id
            or result.process_generation != self._process_generation
        ):
            raise RuntimeError("Scene engine acknowledgement belongs to a stale process")
        self._validate_response_identity(
            request_id=result.request_id,
            sequence=result.sequence,
            document_revision=result.document_revision,
            expected_request_id=request_id,
            expected_sequence=sequence,
            expected_document_revision=document_revision,
        )
        return result

    def _validate_response_identity(
        self,
        *,
        request_id: str,
        sequence: int,
        document_revision: int,
        expected_request_id: str,
        expected_sequence: int,
        expected_document_revision: int | None = None,
    ) -> None:
        if request_id != expected_request_id or sequence != expected_sequence:
            raise RuntimeError("Scene engine response does not match its request")
        if expected_document_revision is None:
            expected_document_revision = self._documents.document.revision
        if document_revision != expected_document_revision:
            raise RuntimeError("Scene engine response has a stale document revision")

    def _set_applied_scenes(
        self,
        scenes: tuple[tuple[BusId, str], ...],
    ) -> None:
        if not scenes:
            self._take_reconciliation_required.clear()
        if scenes == self._applied_scenes:
            return
        self._remember_outgoing_scenes(dict(self._applied_scenes), dict(scenes))
        self._applied_scenes = scenes
        self.applied_scenes_changed.emit(scenes)

    def _remember_outgoing_scenes(
        self, previous: dict[BusId, str], current: dict[BusId, str],
    ) -> None:
        now = time.monotonic()
        for bus_id, scene_id in previous.items():
            incoming = current.get(bus_id)
            if incoming == scene_id:
                continue
            duration_ms = 0
            if incoming:
                try:
                    duration_ms = self._documents.effective_transition(incoming).duration_ms
                except Exception:  # noqa: BLE001 - a deleted scene simply cuts
                    duration_ms = 0
            if duration_ms <= 0:
                self._outgoing_scenes.pop(bus_id, None)
                continue
            # A little past the nominal end: the engine starts the transition
            # after the take is acknowledged, not at this instant.
            self._outgoing_scenes[bus_id] = (
                scene_id, now + (duration_ms + _OUTGOING_SCENE_MARGIN_MS) / 1000,
            )
        self._schedule_outgoing_expiry()

    def _schedule_outgoing_expiry(self) -> None:
        if not self._outgoing_scenes:
            self._outgoing_timer.stop()
            return
        soonest = min(deadline for _scene_id, deadline in self._outgoing_scenes.values())
        self._outgoing_timer.start(max(0, round((soonest - time.monotonic()) * 1000)) + 1)

    def _expire_outgoing_scenes(self) -> None:
        now = time.monotonic()
        expired = [
            bus_id for bus_id, (_scene_id, deadline) in self._outgoing_scenes.items()
            if deadline <= now
        ]
        for bus_id in expired:
            del self._outgoing_scenes[bus_id]
        self._schedule_outgoing_expiry()
        if expired:
            self.outgoing_scenes_changed.emit()

    def _cancel_pending(self, bus_id: BusId, *, cancel_native: bool) -> None:
        if self._waiting_native_take is not None and self._waiting_native_take[0].bus_id is bus_id:
            self._waiting_native_take = None
        pending = self._pending.pop(bus_id, None)
        batch = self._ptz_batches.pop(bus_id, None)
        if batch is not None and self._ptz is not None:
            for future in tuple(batch.remaining):
                self._ptz.cancel(future)
        if cancel_native and pending is not None and self._engine is not None:
            self._engine.cancel_preparation(pending.prepare_request_id)

    def _discard_superseded_take(self, bus_id: BusId, expected: _PendingTake) -> bool:
        if self._pending.get(bus_id) != expected:
            return True
        presentation_id = expected.content_presentation_id
        current_epoch = self._projection_session_id()
        automatic_video_epoch = expected.automatic_video_epoch
        route_closed = (
            expected.frame_ingress is not None
            and not expected.take_request_id
            and not dict(self._render_enabled())[bus_id]
        )
        if (
            not route_closed
            and self.desired_scene(bus_id) == expected.scene_id
            and (presentation_id is None or (
                presentation_id == current_epoch
                and expected.content_source_kind is self._content_source_kind()
            ))
            and (automatic_video_epoch is None or (
                automatic_video_epoch == current_epoch and self._native_track_has_video is True
            ))
            and (expected.idle_revision is None or expected.idle_revision == self._idle_applied_revision)
        ):
            return False
        # Scene identity alone is insufficient: video and the next image can use
        # the same content scene but require different sources/readiness guards.
        # Retire the old transaction before callbacks can target its replacement.
        if expected.take_request_id:
            # A lost/stale Take result cannot prove which scene is physically
            # applied. Reconcile this bus even when the previous cache matches.
            self._take_reconciliation_required.add(bus_id)
        self._cancel_pending(bus_id, cancel_native=True)
        self._reconcile_desired(prepare=True)
        return True

    def _cancel_all_pending(self, *, cancel_native: bool) -> None:
        for bus_id in set(self._pending) | set(self._ptz_batches):
            self._cancel_pending(bus_id, cancel_native=cancel_native)

    def _clear_failed_pending(self, operation: object, context: object) -> None:
        if operation == "ptz" and isinstance(context, _PtzActionContext):
            if self._pending.get(context.bus_id) == context.expected:
                self._cancel_pending(context.bus_id, cancel_native=True)
            return
        if operation not in {"prepare", "take"} or not isinstance(context, tuple):
            return
        bus_id = context[0]
        expected = context[1]
        if (
            not isinstance(bus_id, BusId)
            or not isinstance(expected, _PendingTake)
            or self._pending.get(bus_id) != expected
        ):
            return
        if self._engine is not None:
            self._engine.cancel_preparation(expected.prepare_request_id)
        self._cancel_pending(bus_id, cancel_native=False)
        self._failed_takes.add((bus_id, expected.scene_id))
        self._continue_pending_reconciliation(bus_id, expected.scene_id)

    def _recover_rejected_frame_take(self, context: object) -> bool:
        bus_id, pending = _context_tuple(context, 2, "frame take")
        if (
            not isinstance(bus_id, BusId)
            or not isinstance(pending, _PendingTake)
            or pending.content_source_kind is not ContentSourceKind.FRAMES
            or pending.content_presentation_id is None
            or not self._recover_interrupted_frame_request(pending.content_demand_revision)
        ):
            return False
        self._cancel_pending(bus_id, cancel_native=True)
        self._take_reconciliation_required.add(bus_id)
        self._continue_pending_reconciliation(bus_id, pending.scene_id)
        return True

    def _continue_pending_reconciliation(
        self,
        bus_id: BusId,
        completed_scene_id: str,
    ) -> None:
        if (
            not self._engine_ready
            or self._hydrate_in_flight is not None
            or not self._applied_scenes
            or self._pending
        ):
            return
        if self._hydrate_dirty:
            self._hydrate_if_ready()
            return
        self._schedule_next_take(
            skip=None if bus_id in self._take_reconciliation_required else (bus_id, completed_scene_id),
        )

    def _report_exception(self, operation: object, error: object) -> None:
        if isinstance(error, SceneEngineCommandRejectedError):
            error_code = error.error_code or "request_rejected"
            self._set_last_engine_error_code(error_code, operation=operation)
            log.warning("Scene engine %s rejected request (%s)", operation, error_code)
            self.engine_error.emit(f"Scene engine {operation} rejected ({error_code})")
            return
        if isinstance(error, SceneEngineNotReadyError):
            error_code = "engine_not_ready"
        elif isinstance(error, SceneEngineRequestTimeoutError):
            error_code = "engine_request_timed_out"
        elif isinstance(error, SceneEngineProtocolError):
            error_code = "engine_protocol_error"
        elif isinstance(error, SceneEngineProcessError):
            error_code = "engine_process_failed"
        else:
            error_code = "unexpected_engine_response"
        self._set_last_engine_error_code(error_code, operation=operation)
        log.warning(
            "Scene engine %s failed (%s: %s)",
            operation,
            error_code,
            type(error).__name__,
        )
        self.engine_error.emit(f"Scene engine {operation} failed ({error_code})")

    def _report_rejection(self, operation: str, ack: SceneEngineAck) -> None:
        error_code = ack.error_code or "request_rejected"
        self._set_last_engine_error_code(error_code, operation=operation)
        log.warning("Scene engine %s rejected request (%s)", operation, error_code)
        self.engine_error.emit(f"Scene engine {operation} rejected ({error_code})")

    def _finish_hydration(self, context: object, *, applied: bool = False) -> None:
        if self._hydrate_in_flight != context:
            return
        self._hydrate_in_flight = None
        should_retry = self._hydrate_dirty
        self._hydrate_dirty = False
        if should_retry:
            self._hydrate_if_ready()
            return
        self._dispatch_layer_geometry()
        self._dispatch_idle_screen()
        if applied:
            # The snapshot restores outputs best-effort. Reconcile separately
            # so an output failure has its own ACK without rejecting the graph.
            self._dispatch_window_targets()
        self.operational_state_changed.emit()
        self._schedule_next_take()

    def _finish_layer_geometry(
        self,
        context: object,
        *,
        result: object | None = None,
        error: object | None = None,
    ) -> None:
        if context != self._layer_geometry_in_flight:
            return
        self._layer_geometry_in_flight = None
        if isinstance(context, _PendingLayerGeometry):
            if error is None:
                try:
                    ack = self._validated_ack(
                        result,
                        request_id=context.request_id,
                        sequence=context.sequence,
                        document_revision=context.document_revision,
                    )
                    if not ack.applied:
                        error = SceneEngineCommandRejectedError(ack.error_code or "request_rejected")
                except Exception as exc:  # noqa: BLE001 - transient engine boundary
                    error = exc
            if error is not None:
                if context.committed and not self._recover_layer_geometry(context):
                    self._report_exception("layer_geometry", error)
                else:
                    log.debug("Scene layer geometry update failed (%s)", type(error).__name__)
        if (
            self._hydrate_dirty
            and self._hydrate_in_flight is None
            and self._layer_geometry_in_flight is None
        ):
            self._hydrate_if_ready()
        else:
            self._dispatch_layer_geometry()

    def _recover_layer_geometry(self, context: _PendingLayerGeometry) -> bool:
        if (
            not self._engine_ready
            or self._hydrate_dirty
            or self._hydrate_in_flight is not None
            or self._profile_activation is not None
        ):
            return False
        key = (context.scene_id, context.layer.id)
        queued = self._queued_layer_geometry.get(key)
        if queued is not None:
            # A newer value owns this layer. Preserve it and its queue position,
            # carrying the committed update's reliability requirement forward.
            layer, _committed, retry_count = queued
            self._queued_layer_geometry[key] = (layer, True, retry_count)
            return True
        if context.retry_count >= 1:
            return False
        # Geometry commands are idempotent. One retry at the end of the queue
        # recovers a lost acknowledgement without delaying other layer commits.
        self._queue_layer_geometry(
            context.scene_id, context.layer, committed=True, retry_count=1,
        )
        return True

    def _automation_category(self, *, require_native_confirmation: bool = False) -> ContentCategory:
        category = content_category_for_projection(self._projection.state)
        if category is ContentCategory.VIDEO:
            if self._native_track_has_video is False or (
                require_native_confirmation and self._ready_native_presentation is None
            ):
                return ContentCategory.IDLE
        return category

    def _resolve_unclassified_media_selections(self, epoch: int, has_video: bool) -> None:
        selections = {
            bus_id: selection
            for bus_id, selection in self._automatic_media_scene_selections.items()
            if selection.awaiting_track_selection and selection.projection_session_id == epoch
        }
        if has_video:
            for bus_id, selection in selections.items():
                self._automatic_media_scene_selections[bus_id] = replace(
                    selection, awaiting_track_selection=False,
                )
            return

        bases = {}
        for bus_id, selection in selections.items():
            output = self._runtime.state.output(bus_id)
            if output.mode is OutputMode.AUTO and output.base_scene_id == selection.return_scene_id:
                bases[bus_id] = selection.scene_id
        if bases:
            try:
                self._runtime.select_base_scenes(bases)
            except Exception:  # noqa: BLE001 - persistence boundary for an engine event
                # Keep the requested route and let presentation readiness retry the save.
                log.warning("Could not save scene selections for audio playback", exc_info=True)
                return
        for bus_id, selection in selections.items():
            if self._automatic_media_scene_selections.get(bus_id) is selection:
                del self._automatic_media_scene_selections[bus_id]

    def _resolve_desired_scenes(
        self, *, category: ContentCategory | None = None,
    ) -> tuple[tuple[BusId, str], ...]:
        if category is None:
            category = self._automation_category()
        scene_ids = {scene.id for scene in self._documents.document.scenes}
        resolved = {}
        for bus_id in DELIVERY_BUSES:
            runtime = self._runtime.state.output(bus_id)
            selection = self._current_media_session_selection(bus_id)
            resolved[bus_id] = (
                selection.scene_id
                if runtime.mode is OutputMode.AUTO
                and selection is not None
                and selection.scene_id in scene_ids
                and (
                    category in AUTOMATIC_MEDIA_CATEGORIES
                    or (
                        selection.awaiting_track_selection
                        and self._native_track_has_video is False
                        and runtime.base_scene_id == selection.return_scene_id
                    )
                )
                else self._runtime.resolve_scene(bus_id, category)
            )
        program_scene = resolved[BusId.VIRTUAL_CAMERA]
        editor_scene = self._preview_scene_id if self._preview_scene_id in scene_ids else program_scene
        return (
            (BusId.MEDIA_WINDOWS, resolved[BusId.MEDIA_WINDOWS]),
            (BusId.VIRTUAL_CAMERA, program_scene),
            (BusId.EDITOR, editor_scene),
        )

    def _projection_session_id(self) -> int:
        value = getattr(
            self._projection,
            "presentation_session_id",
            getattr(self._projection, "session_id", 0),
        )
        return value if isinstance(value, int) and not isinstance(value, bool) else 0

    def _scene_keeps_media_automation(self, scene_id: str) -> bool:
        if not any(scene.id == scene_id for scene in self._documents.document.scenes):
            return False
        return (
            scene_id == self._documents.program_media_scene_id
            or scene_id in self._scenes_using_content()
        )

    def _current_media_session_selection(
        self, bus_id: BusId,
    ) -> _AutomaticMediaSceneSelection | None:
        selection = self._automatic_media_scene_selections.get(bus_id)
        return (
            selection
            if selection is not None
            and (
                selection.projection_session_id == self._projection_session_id()
                or self._runtime.state.output(bus_id).mode is OutputMode.MANUAL
            )
            else None
        )

    def _media_session_selection(
        self, scene_id: str, bus_id: BusId, *, awaiting_track_selection: bool = False,
    ) -> _AutomaticMediaSceneSelection:
        current = self._current_media_session_selection(bus_id)
        document = self._documents.document
        return_scene_id = (
            current.return_scene_id if current is not None
            else self._runtime.state.output(bus_id).base_scene_id
        )
        if not any(scene.id == return_scene_id for scene in document.scenes):
            return_scene_id = document.scenes[0].id
        return _AutomaticMediaSceneSelection(
            projection_session_id=self._projection_session_id(),
            scene_id=scene_id,
            return_scene_id=return_scene_id,
            awaiting_track_selection=awaiting_track_selection,
        )

    def _destination_enabled(self, *, camera_enabled: bool | None = None) -> tuple[tuple[BusId, bool], ...]:
        if camera_enabled is None:
            camera_enabled = self.program_output_enabled
        return tuple((bus_id, bus_id is BusId.VIRTUAL_CAMERA and camera_enabled) for bus_id in BusId)

    def _render_enabled(
        self, *, camera_enabled: bool | None = None, editor_required: bool | None = None,
    ) -> tuple[tuple[BusId, bool], ...]:
        if camera_enabled is None:
            camera_enabled = self.program_output_enabled
        if editor_required is None:
            editor_required = self._preview_scene_id is not None
        program_required = (
            camera_enabled
            or self._program_egress is not None
            or self._program_recording_required
            or self._meeting_output_required
            or any(
                target.bus_id is BusId.VIRTUAL_CAMERA for target in self._window_targets
            )
        )
        return (
            (BusId.MEDIA_WINDOWS, self._media_windows_visible()),
            (BusId.VIRTUAL_CAMERA, program_required),
            (BusId.EDITOR, editor_required),
        )

    def _media_windows_visible(self) -> bool:
        return any(target.visible and target.bus_id is BusId.MEDIA_WINDOWS for target in self._window_targets)

    def _player_preview_visible(self) -> bool:
        return any(target.visible and target.bus_id is WindowOutputBus.PREVIEW for target in self._window_targets)

    def _scenes_using_content(self) -> frozenset[str]:
        document = self._documents.document
        if document is not self._composition_document:
            self._content_scene_ids = frozenset(
                scene_id for scene_id, composition in analyze_scene_compositions(document).items()
                if composition.uses_content
            )
            self._composition_document = document
        return self._content_scene_ids

    def _routed_content_ingress_required(self) -> bool:
        if self._media_windows_visible():
            return True
        desired = dict(self._desired_scenes)
        return any(
            enabled and desired[bus_id] in self._scenes_using_content()
            for bus_id, enabled in self._render_enabled()
        )

    def _content_ingress_required(self) -> bool:
        if self._player_preview_visible() and self._content_source_kind() is ContentSourceKind.FRAMES:
            return True
        return self._routed_content_ingress_required() or any(
            not self._scenes_using_content().isdisjoint(scene_ids)
            for scene_ids in self._thumbnail_scene_ids.values()
        )

    def _content_source_kind(self) -> ContentSourceKind:
        # The idle graph supplies the presentation fallback and empty media-only
        # source for confirmed audio, while playback keeps its own decoder.
        category = content_category_for_projection(self._projection.state)
        if category is ContentCategory.IDLE:
            return ContentSourceKind.IDLE
        if category is ContentCategory.VIDEO:
            ready = self._ready_native_presentation
            if ready is not None and not ready.has_video:
                return ContentSourceKind.IDLE
            return ContentSourceKind.NATIVE_MEDIA
        return ContentSourceKind.FRAMES

    def _recover_interrupted_frame_request(self, demand_revision: int) -> bool:
        # Demand may disappear and return before a rejection reaches Qt. Only
        # requests interrupted by a demand change should bypass failure latching.
        return self._content_ingress is not None and (
            not self._last_content_ingress_required or demand_revision != self._content_demand_revision
        )

    def _reconcile_content_ingress_demand(self) -> bool:
        required = self._content_ingress_required()
        if required == self._last_content_ingress_required:
            return False
        self._last_content_ingress_required = required
        self._content_demand_revision += 1
        self._clear_canonical_content_retry()
        self.content_ingress_demand_changed.emit(required)
        return True

    def _next_sequence(self) -> int:
        self._sequence += 1
        return self._sequence

    def _set_engine_ready(self, ready: bool) -> None:
        ready = bool(ready)
        if not ready:
            self._camera_recovery_timer.stop()
            self._camera_recovery_dispatch = None
            self._clear_output_health()
        if self._engine_ready == ready:
            return
        self._engine_ready = ready
        if not ready:
            self._pending_thumbnail_feeds.clear()
            self._thumbnail_scene_ids.clear()
            self._reconcile_content_ingress_demand()
            self._clear_canonical_content_retry()
            self._reset_idle_update()
            self._dispatch_profile_after_idle()
            self.editor_source_preview_invalidated.emit()
        self.engine_ready_changed.emit(ready)
        self.operational_state_changed.emit()
        if ready:
            self._ensure_camera_device_notifications()
            if self._camera_recovery_revision is not None:
                self._camera_recovery_timer.start()
            self._schedule_camera_inventory_refresh()

    def _reset_idle_update(self) -> None:
        self._idle_in_flight = None
        self._idle_applied_revision = -1
        if self._idle_screen.media_path != self._projection.idle_media_path:
            self._idle_screen = replace(
                self._idle_screen, revision=self._idle_screen.revision + 1,
                media_path=self._projection.idle_media_path,
            )

    def _set_last_engine_error_code(self, error_code: str, *, operation: object = None) -> None:
        previous_code = self.last_engine_error_code
        self._last_engine_error = (error_code, operation)
        if error_code != previous_code:
            self.operational_state_changed.emit()

    def _clear_source_health(
        self, *, retained: Mapping[str, SourceHealthEvent] | None = None,
    ) -> None:
        source_ids = self._source_health.keys() | (retained or {}).keys()
        self._source_health = dict(retained or {})
        if retained is None and self._profile_activation is not None:
            self._profile_activation.source_health.clear()
        for source_id in source_ids:
            self.source_health_changed.emit(source_id)

    def _set_local_cameras(self, discovery: LocalCameraDiscovery, *, force: bool = False) -> None:
        if discovery == self._local_cameras and not force:
            return
        self._local_cameras = discovery
        self.local_cameras_changed.emit(discovery)

    def _camera_ptz_binding(self, camera_source_id: str) -> PtzBinding | None:
        try:
            source = self._documents.document.source(camera_source_id)
        except StopIteration:
            return self._moving_camera_bindings.get(camera_source_id)
        configuration = source.configuration
        if not isinstance(configuration, (LocalCameraConfig, RtspCameraConfig)):
            return None
        return configuration.ptz_binding


def _scene_for_bus(scenes: tuple[tuple[BusId, str], ...], bus_id: BusId) -> str:
    return next(scene_id for candidate, scene_id in scenes if candidate is bus_id)


def _unavailable_local_cameras(error_code: str) -> LocalCameraDiscovery:
    return LocalCameraDiscovery(
        supported=False,
        ready=True,
        generation=0,
        devices=(),
        error_code=error_code,
    )


def _completed_ptz_failure(
    preset_id: str,
    camera_source_id: str,
    error_code: str,
) -> Future[PtzRecallResult]:
    future: Future[PtzRecallResult] = Future()
    future.set_result(
        PtzRecallResult(
            request_id="ptz-unavailable",
            camera_source_id=camera_source_id,
            preset_id=preset_id,
            status=PtzRecallStatus.FAILED,
            error_code=error_code,
        )
    )
    return future


def _ptz_future_succeeded(future: Future[PtzControlResult]) -> bool:
    if future.cancelled():
        return False
    try:
        result = future.result()
    except BaseException:  # noqa: BLE001 - any failure frees what the store held
        return False
    return bool(getattr(result, "succeeded", False))


def _completed_ptz_control_failure(
    camera_source_id: str,
    kind: PtzControlKind,
    error_code: str,
) -> Future[PtzControlResult]:
    future: Future[PtzControlResult] = Future()
    future.set_result(
        PtzControlResult(
            request_id="ptz-unavailable",
            camera_source_id=camera_source_id,
            kind=kind,
            status=PtzRecallStatus.FAILED,
            error_code=error_code,
        )
    )
    return future


def _context_tuple(value: object, size: int, operation: str) -> tuple[object, ...]:
    if not isinstance(value, tuple) or len(value) != size:
        raise RuntimeError(f"Invalid {operation} context")
    return value
