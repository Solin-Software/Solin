from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass, field
from enum import StrEnum
from fractions import Fraction
from math import gcd, isfinite
from typing import Protocol, TypeAlias

from solin.core.scenes.model import (
    MAXIMUM_CAMERA_FPS_COMPONENT,
    MAXIMUM_CAMERA_SOURCE_DIMENSION,
    MAXIMUM_CAMERA_SOURCE_FPS,
    MAXIMUM_CAMERA_SOURCE_PIXELS,
    MAXIMUM_CAMERA_SOURCE_SHORT_EDGE,
    MAX_SCENES,
    BusId,
    CameraMediaType,
    SceneDocument,
    SceneLayer,
    TransitionSpec,
    VideoColorRange,
    VideoColorSpace,
    VideoPixelFormat,
)
from solin.core.scenes.media_control import ContentSourceKind, MediaControlAction, MediaPlaybackNativeState
from solin.core.scenes.idle import IdleScreenState
from solin.core.scenes.output_health import OutputHealth
from solin.core.scenes.recording import (
    AudioDeviceDiscovery,
    AudioDeviceSelection,
    ProgramRecordingNativeState,
    ProgramRecordingRequest,
)


MAXIMUM_OUTPUT_WINDOW_TARGETS = 32
DEFAULT_ENGINE_STARTUP_DEADLINE_MS = 15_000
MAXIMUM_LOCAL_CAMERA_CAPABILITIES = 4096
MAXIMUM_LOCAL_CAMERA_DEVICES = 64


def scene_engine_document_record(document: SceneDocument) -> dict[str, object]:
    """Serialize only graph state consumed by the isolated compositor."""

    if not isinstance(document, SceneDocument):
        raise TypeError("Invalid scene document")
    record = document.to_record()
    record.pop("transition_policy", None)
    return record


def scene_engine_graph_signature(document: SceneDocument) -> dict[str, object]:
    """Return revision-independent graph state for hydration invalidation.

    A layer's geometry (``rect``) is applied to the live scene item in place via
    ``preview_layer_geometry`` — it must NOT invalidate the graph, or every
    resize/move would force a full re-hydrate (rebuilding sources, re-opening
    cameras, jumping the program). Strip it from the signature; structural changes
    (sources, layer add/remove, visibility, z-order, source configuration) still
    change the signature and trigger a rebuild. The record sent to the sidecar
    (``scene_engine_document_record``) keeps ``rect`` for the initial layout.
    """

    record = scene_engine_document_record(document)
    # Non-structural fields must NOT invalidate the graph. Timestamps change on
    # every edit (update_scene bumps updated_at); layer geometry (rect/crop) is
    # applied live via preview_layer_geometry. If either invalidated the graph, a
    # simple resize would force a full re-hydrate (rebuilding sources, re-opening
    # cameras). Only structural content (sources, source configs, which layers
    # reference which sources, visibility, z-order, scene topology, outputs,
    # automation) remains and still triggers a rebuild.
    for key in ("revision", "created_at", "updated_at"):
        record.pop(key, None)
    sources = record.get("sources")
    if isinstance(sources, list):
        for source in sources:
            if isinstance(source, dict):
                source.pop("created_at", None)
                source.pop("updated_at", None)
    scenes = record.get("scenes")
    if not isinstance(scenes, list):
        return record
    for scene in scenes:
        if not isinstance(scene, dict):
            continue
        scene.pop("created_at", None)
        scene.pop("updated_at", None)
        layers = scene.get("layers")
        if not isinstance(layers, list):
            continue
        for layer in layers:
            if isinstance(layer, dict):
                # Occurrence labels are UI metadata, independent of capture.
                layer.pop("name", None)
                layer.pop("rect", None)
                layer.pop("crop", None)
                layer.pop("created_at", None)
                layer.pop("updated_at", None)
    return record


class SceneEngineStatus(StrEnum):
    STOPPED = "stopped"
    STARTING = "starting"
    READY = "ready"
    DEGRADED = "degraded"
    FAILED = "failed"


class FrameChannelTransport(StrEnum):
    SHARED_MEMORY_BGRA = "shared_memory_bgra"


class FrameProducerKind(StrEnum):
    SOLIN_OFFSCREEN = "solin_offscreen"
    NATIVE_COMPOSITOR = "native_compositor"


class SourceHealthStatus(StrEnum):
    STARTING = "starting"
    READY = "ready"
    DEGRADED = "degraded"
    FAILED = "failed"
    STOPPED = "stopped"


@dataclass(frozen=True, slots=True)
class SceneEngineCapabilities:
    protocol_version: int
    process_generation: str
    local_cameras: bool
    rtsp_cameras: bool
    hardware_compositing: bool
    virtual_camera: bool
    program_recording: bool
    audio_input_capture: bool
    system_audio_capture: bool

    def __post_init__(self) -> None:
        _positive_int(self.protocol_version, "protocol_version")
        _identity(self.process_generation, "process_generation")
        _booleans(
            self.local_cameras,
            self.rtsp_cameras,
            self.hardware_compositing,
            self.virtual_camera,
            self.program_recording,
            self.audio_input_capture,
            self.system_audio_capture,
        )


@dataclass(frozen=True, slots=True)
class LocalVideoFormat:
    media_type: CameraMediaType
    pixel_format: str
    width: int
    height: int
    fps_numerator: int
    fps_denominator: int
    native_format: str = ""

    def __post_init__(self) -> None:
        _bounded_text(self.native_format, 4096, "local video native format")
        if not isinstance(self.media_type, CameraMediaType):
            raise ValueError("Invalid local video media type")
        if not self.pixel_format:
            raise ValueError("Local video pixel format is required")
        _bounded_text(self.pixel_format, 80, "local video pixel format")
        _bounded_int(
            self.width,
            1,
            MAXIMUM_CAMERA_SOURCE_DIMENSION,
            "local video width",
        )
        _bounded_int(
            self.height,
            1,
            MAXIMUM_CAMERA_SOURCE_DIMENSION,
            "local video height",
        )
        if (
            self.width * self.height > MAXIMUM_CAMERA_SOURCE_PIXELS
            or min(self.width, self.height) > MAXIMUM_CAMERA_SOURCE_SHORT_EDGE
        ):
            raise ValueError("Local video dimensions exceed the media budget")
        _bounded_int(
            self.fps_numerator, 1, MAXIMUM_CAMERA_FPS_COMPONENT, "local video FPS numerator"
        )
        _bounded_int(
            self.fps_denominator, 1, MAXIMUM_CAMERA_FPS_COMPONENT, "local video FPS denominator"
        )
        if (
            self.fps_numerator > MAXIMUM_CAMERA_SOURCE_FPS * self.fps_denominator
            or gcd(self.fps_numerator, self.fps_denominator) != 1
        ):
            raise ValueError("Invalid local video frame rate")

    @property
    def frames_per_second(self) -> float:
        return self.fps_numerator / self.fps_denominator


@dataclass(frozen=True, slots=True)
class LocalVideoFrameInterval:
    """An exact, reduced duration in seconds (the reciprocal of FPS)."""

    numerator: int
    denominator: int

    def __post_init__(self) -> None:
        _bounded_int(self.numerator, 1, MAXIMUM_CAMERA_FPS_COMPONENT, "frame interval numerator")
        _bounded_int(self.denominator, 1, MAXIMUM_CAMERA_FPS_COMPONENT, "frame interval denominator")
        if gcd(self.numerator, self.denominator) != 1:
            raise ValueError("Frame interval must be reduced")

    @property
    def seconds(self) -> Fraction:
        return Fraction(self.numerator, self.denominator)


@dataclass(frozen=True, slots=True)
class LocalVideoFrameRateRange:
    """Intervals for one format at one fixed resolution, never a size range."""

    media_type: CameraMediaType
    pixel_format: str
    width: int
    height: int
    min_interval: LocalVideoFrameInterval
    max_interval: LocalVideoFrameInterval
    step_interval: LocalVideoFrameInterval | None = None
    native_format: str = ""

    def __post_init__(self) -> None:
        # Reuse exact-mode validation for the shared format and dimension contract.
        LocalVideoFormat(self.media_type, self.pixel_format, self.width, self.height, 1, 1, self.native_format)
        if not isinstance(self.min_interval, LocalVideoFrameInterval) or not isinstance(
            self.max_interval, LocalVideoFrameInterval
        ):
            raise ValueError("Invalid frame interval bounds")
        if self.min_interval.seconds > self.max_interval.seconds:
            raise ValueError("Reversed frame interval range")
        if self.step_interval is not None and not isinstance(self.step_interval, LocalVideoFrameInterval):
            raise ValueError("Invalid frame interval step")

    def supports(self, fps_numerator: int, fps_denominator: int) -> bool:
        try:
            LocalVideoFormat(
                self.media_type, self.pixel_format, self.width, self.height,
                fps_numerator, fps_denominator,
            )
        except (TypeError, ValueError):
            return False
        interval = Fraction(fps_denominator, fps_numerator)
        if not self.min_interval.seconds <= interval <= self.max_interval.seconds:
            return False
        return self.step_interval is None or (
            (interval - self.min_interval.seconds) / self.step_interval.seconds
        ).denominator == 1


@dataclass(frozen=True, slots=True)
class LocalVideoResolutionRange:
    """A size grid without any implied frame-rate capability."""

    media_type: CameraMediaType
    pixel_format: str
    min_width: int
    max_width: int
    step_width: int
    min_height: int
    max_height: int
    step_height: int

    def __post_init__(self) -> None:
        if not isinstance(self.media_type, CameraMediaType):
            raise ValueError("Invalid resolution range media type")
        if not self.pixel_format:
            raise ValueError("Resolution range pixel format is required")
        _bounded_text(self.pixel_format, 80, "resolution range pixel format")
        for name in ("min_width", "max_width", "step_width", "min_height", "max_height", "step_height"):
            _bounded_int(getattr(self, name), 1, 65535, name)
        if self.min_width > self.max_width or self.min_height > self.max_height:
            raise ValueError("Reversed resolution range")

    def supports(self, width: int, height: int) -> bool:
        try:
            LocalVideoFormat(self.media_type, self.pixel_format, width, height, 1, 1)
        except (TypeError, ValueError):
            return False
        return (
            self.min_width <= width <= self.max_width
            and self.min_height <= height <= self.max_height
            and (width - self.min_width) % self.step_width == 0
            and (height - self.min_height) % self.step_height == 0
        )


class LocalCameraProbeStatus(StrEnum):
    READY = "ready"
    UNVERIFIED = "unverified"


@dataclass(frozen=True, slots=True)
class LocalCameraProbe:
    status: LocalCameraProbeStatus
    backend: str
    failure_stage: str = ""
    error_code: str = ""
    native_error_code: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.status, LocalCameraProbeStatus):
            raise ValueError("Invalid local camera probe status")
        _identity(self.backend, "local camera probe backend")
        _bounded_text(self.failure_stage, 128, "local camera probe failure stage")
        _bounded_text(self.error_code, 128, "local camera probe error code")
        _bounded_text(self.native_error_code, 128, "local camera probe native error code")
        has_failure = bool(self.failure_stage or self.error_code or self.native_error_code)
        if self.status is LocalCameraProbeStatus.READY and has_failure:
            raise ValueError("Ready local camera probe cannot contain a failure")
        if self.status is LocalCameraProbeStatus.UNVERIFIED and (
            not self.failure_stage or not self.error_code
        ):
            raise ValueError("Unverified local camera probe requires a failure stage and code")


@dataclass(frozen=True, slots=True)
class LocalCameraDevice:
    device_id: str
    display_name: str
    software_device: bool
    formats: tuple[LocalVideoFormat, ...]
    probe: LocalCameraProbe
    resolution_ranges: tuple[LocalVideoResolutionRange, ...] = ()
    frame_rate_ranges: tuple[LocalVideoFrameRateRange, ...] = ()

    def __post_init__(self) -> None:
        if not self.device_id:
            raise ValueError("Local camera device id is required")
        _bounded_text(self.device_id, 1024, "local camera device id")
        _bounded_text(self.display_name, 512, "local camera display name")
        if not isinstance(self.software_device, bool):
            raise ValueError("Local camera software-device flag must be a boolean")
        if (
            not isinstance(self.formats, tuple)
            or len(self.formats) > MAXIMUM_LOCAL_CAMERA_CAPABILITIES
            or not all(isinstance(item, LocalVideoFormat) for item in self.formats)
            or len(self.formats) != len(set(self.formats))
        ):
            raise ValueError("Invalid local camera format list")
        for items, kind in (
            (self.resolution_ranges, LocalVideoResolutionRange),
            (self.frame_rate_ranges, LocalVideoFrameRateRange),
        ):
            if (not isinstance(items, tuple) or len(items) > MAXIMUM_LOCAL_CAMERA_CAPABILITIES
                    or not all(isinstance(item, kind) for item in items)
                    or len(items) != len(set(items))):
                raise ValueError("Invalid local camera capability ranges")
        if not isinstance(self.probe, LocalCameraProbe):
            raise ValueError("Invalid local camera probe")
        has_capabilities = bool(self.formats or self.resolution_ranges or self.frame_rate_ranges)
        if self.probe.status is LocalCameraProbeStatus.UNVERIFIED and has_capabilities:
            raise ValueError("Unverified local camera cannot contain verified formats")
        if self.probe.status is LocalCameraProbeStatus.READY and not has_capabilities:
            raise ValueError("Ready local camera requires at least one verified format")


@dataclass(frozen=True, slots=True)
class LocalCameraModeQuery:
    device_id: str
    width: int
    height: int

    def __post_init__(self) -> None:
        if not self.device_id:
            raise ValueError("Local camera mode query requires a device")
        _bounded_text(self.device_id, 1024, "camera mode query device id")
        LocalVideoFormat(CameraMediaType.RAW, "validation", self.width, self.height, 1, 1)


@dataclass(frozen=True, slots=True)
class LocalCameraDiscovery:
    supported: bool
    ready: bool
    generation: int
    devices: tuple[LocalCameraDevice, ...]
    error_code: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.supported, bool) or not isinstance(self.ready, bool):
            raise ValueError("Local camera discovery state must use booleans")
        _non_negative_int(self.generation, "local camera discovery generation")
        if (
            not isinstance(self.devices, tuple)
            or len(self.devices) > MAXIMUM_LOCAL_CAMERA_DEVICES
            or not all(isinstance(item, LocalCameraDevice) for item in self.devices)
        ):
            raise ValueError("Invalid local camera device list")
        device_ids = tuple(device.device_id for device in self.devices)
        if len(device_ids) != len(set(device_ids)):
            raise ValueError("Local camera device ids must be unique")
        _bounded_text(self.error_code, 128, "local camera discovery error code")
        if not self.supported and not self.error_code:
            raise ValueError("Unsupported local camera discovery requires an error code")
        if not self.ready and (self.devices or self.error_code):
            raise ValueError("Pending local camera discovery cannot contain results")


# Scene-render feeds are independent of the graph snapshot.
SCENE_THUMBNAILS_CHANNEL = "scene-thumbnails"
REMOTE_SCENE_PREVIEWS_CHANNEL = "remote-scene-previews"
MAX_REMOTE_SCENE_PREVIEW_WIDTH = 256
MAX_REMOTE_SCENE_PREVIEW_HEIGHT = 144
MAX_REMOTE_SCENE_PREVIEW_BATCH_SIZE = 16
THUMBNAIL_FEED_CLOSING = "thumbnail_feed_closing"
_SCENE_WINDOW_CHANNEL_PREFIX = "scene-window:"
# A camera's own picture, fitted to the frame, for a preset's still image.
_CAMERA_STILL_CHANNEL_PREFIX = "camera-still:"


def scene_window_channel(scene_id: str) -> str:
    """The feed channel of the floating window that shows ``scene_id``."""
    return f"{_SCENE_WINDOW_CHANNEL_PREFIX}{scene_id}"


def camera_still_channel(camera_source_id: str) -> str:
    """The feed channel that renders one camera on its own."""
    return f"{_CAMERA_STILL_CHANNEL_PREFIX}{camera_source_id}"


def camera_still_camera_id(channel_id: object) -> str:
    """The camera a ``camera_still_channel`` renders, or empty for any other channel."""
    if not isinstance(channel_id, str):
        return ""
    camera_id = channel_id.removeprefix(_CAMERA_STILL_CHANNEL_PREFIX)
    if camera_id == channel_id or not camera_id or not camera_id.isprintable():
        return ""
    return camera_id


def is_scene_render_channel(channel_id: object) -> bool:
    """Whether ``channel_id`` names a render feed the engine may keep."""
    if not isinstance(channel_id, str) or not 0 < len(channel_id) <= 160:
        return False
    if channel_id in (SCENE_THUMBNAILS_CHANNEL, REMOTE_SCENE_PREVIEWS_CHANNEL) or camera_still_camera_id(channel_id):
        return True
    scene_id = channel_id.removeprefix(_SCENE_WINDOW_CHANNEL_PREFIX)
    return scene_id != channel_id and bool(scene_id) and scene_id.isprintable()


def is_remote_scene_preview_layout(count: int, cell_width: int, cell_height: int) -> bool:
    return (
        type(count) is int and 0 < count <= MAX_SCENES
        and type(cell_width) is int and 0 < cell_width <= MAX_REMOTE_SCENE_PREVIEW_WIDTH
        and type(cell_height) is int and 0 < cell_height <= MAX_REMOTE_SCENE_PREVIEW_HEIGHT
    )


def remote_scene_preview_atlas_height(scene_count: int, cell_height: int) -> int:
    return min(scene_count, MAX_REMOTE_SCENE_PREVIEW_BATCH_SIZE) * cell_height


@dataclass(frozen=True, slots=True)
class FrameChannelDescriptor:
    channel_id: str
    generation: int
    producer_kind: FrameProducerKind
    transport: FrameChannelTransport
    handle_token: str
    width: int
    height: int
    pixel_format: VideoPixelFormat
    color_space: VideoColorSpace
    color_range: VideoColorRange

    def __post_init__(self) -> None:
        _identity(self.channel_id, "channel_id")
        _non_negative_int(self.generation, "channel generation")
        if not isinstance(self.producer_kind, FrameProducerKind):
            raise ValueError("Invalid frame producer kind")
        if not isinstance(self.transport, FrameChannelTransport):
            raise ValueError("Invalid frame channel transport")
        _identity(self.handle_token, "frame handle token")
        _bounded_int(self.width, 1, 7680, "frame width")
        _bounded_int(self.height, 1, 4320, "frame height")
        if not isinstance(self.pixel_format, VideoPixelFormat):
            raise ValueError("Invalid frame pixel format")
        if self.pixel_format is not VideoPixelFormat.BGRA:
            raise ValueError("Shared-memory frame channels require BGRA pixels")
        if not isinstance(self.color_space, VideoColorSpace):
            raise ValueError("Invalid frame color space")
        if not isinstance(self.color_range, VideoColorRange):
            raise ValueError("Invalid frame color range")


class WindowOutputBus(StrEnum):
    """Internal buses available only to native window targets."""

    PREVIEW = "preview"


def require_window_target_id(value: object) -> str:
    return _identity(value, "window target id")


@dataclass(frozen=True, slots=True)
class OutputWindowTarget:
    bus_id: BusId | WindowOutputBus
    target_id: str
    screen_id: str
    native_handle: int
    x: int
    y: int
    width: int
    height: int
    device_pixel_ratio: float
    visible: bool = True
    scene_id: str = ""  # render this scene directly, or use the bus's default source
    surface_endpoint: str = ""  # a native GPU transport endpoint, never a foreign NSView
    surface_binding_id: int = 0  # identifies a live registration across geometry updates

    def __post_init__(self) -> None:
        if not isinstance(self.bus_id, (BusId, WindowOutputBus)):
            raise ValueError("Invalid window render bus")
        require_window_target_id(self.target_id)
        _identity(self.screen_id, "screen id")
        if self.scene_id:
            if self.bus_id is WindowOutputBus.PREVIEW:
                raise ValueError("The player preview has a fixed source")
            _bounded_text(self.scene_id, 256, "window target scene id")
        # Loss and preview failure events carry the binding ID in the envelope sequence.
        _non_negative_int(self.surface_binding_id, "surface binding id")
        if self.surface_endpoint:
            _bounded_text(self.surface_endpoint, 120, "surface endpoint")
            if not self.surface_endpoint.startswith("org.pylibobs.surfaces.") or self.native_handle != 0:
                raise ValueError("Surface targets require a binding endpoint and no native handle")
        else:
            if self.surface_binding_id and self.bus_id is not WindowOutputBus.PREVIEW:
                raise ValueError("A surface binding id requires a surface endpoint")
            _bounded_int(self.native_handle, 1, 2**64 - 1, "window native handle")
        _bounded_int(self.x, -(2**31), 2**31 - 1, "window x")
        _bounded_int(self.y, -(2**31), 2**31 - 1, "window y")
        _bounded_int(self.width, 1, 32_768, "window width")
        _bounded_int(self.height, 1, 32_768, "window height")
        if (
            isinstance(self.device_pixel_ratio, bool)
            or not isinstance(self.device_pixel_ratio, (int, float))
            or not 0.5 <= self.device_pixel_ratio <= 8.0
        ):
            raise ValueError("Invalid window device pixel ratio")
        if not isinstance(self.visible, bool):
            raise ValueError("Window visibility must be a boolean")


@dataclass(frozen=True, slots=True)
class SceneEngineSnapshot:
    session_id: str
    sequence: int
    document: SceneDocument
    active_scenes: tuple[tuple[BusId, str], ...]
    render_enabled: tuple[tuple[BusId, bool], ...]
    output_enabled: tuple[tuple[BusId, bool], ...]
    content_ingress: FrameChannelDescriptor | None = None
    preview_egress: FrameChannelDescriptor | None = None
    program_egress: FrameChannelDescriptor | None = None
    window_targets: tuple[OutputWindowTarget, ...] = ()
    idle_screen: IdleScreenState = IdleScreenState()

    def __post_init__(self) -> None:
        _identity(self.session_id, "engine session id")
        _non_negative_int(self.sequence, "engine sequence")
        if not isinstance(self.document, SceneDocument):
            raise ValueError("Snapshot document must be a SceneDocument")
        if not isinstance(self.idle_screen, IdleScreenState):
            raise ValueError("Invalid idle screen state")
        _validate_bus_pairs(self.active_scenes, value_type=str, field_name="active scenes")
        _validate_bus_pairs(
            self.render_enabled,
            value_type=bool,
            field_name="render enabled state",
        )
        _validate_bus_pairs(
            self.output_enabled,
            value_type=bool,
            field_name="output enabled state",
        )
        scene_ids = {scene.id for scene in self.document.scenes}
        if any(scene_id not in scene_ids for _, scene_id in self.active_scenes):
            raise ValueError("Snapshot references an unknown active scene")
        if self.content_ingress is not None and not isinstance(
            self.content_ingress,
            FrameChannelDescriptor,
        ):
            raise ValueError("Invalid content ingress descriptor")
        for descriptor, field_name in (
            (self.preview_egress, "preview egress"),
            (self.program_egress, "program egress"),
        ):
            if descriptor is not None and not isinstance(
                descriptor,
                FrameChannelDescriptor,
            ):
                raise ValueError(f"Invalid {field_name} descriptor")
        if (
            not isinstance(self.window_targets, tuple)
            or len(self.window_targets) > MAXIMUM_OUTPUT_WINDOW_TARGETS
            or not all(isinstance(target, OutputWindowTarget) for target in self.window_targets)
        ):
            raise ValueError("Window targets must be an immutable target tuple")
        target_ids = [target.target_id for target in self.window_targets]
        if len(target_ids) != len(set(target_ids)):
            raise ValueError("Window target ids must be unique")


@dataclass(frozen=True, slots=True)
class SceneSourcePreview:
    width: int = 0
    height: int = 0
    error_code: str = ""

    def __post_init__(self) -> None:
        _non_negative_int(self.width, "source preview width")
        _non_negative_int(self.height, "source preview height")
        _bounded_text(self.error_code, 128, "source preview error code")
        if bool(self.width) != bool(self.height) or (self.error_code and self.width):
            raise ValueError("Source preview requires paired dimensions or a dimensionless error")


@dataclass(frozen=True, slots=True)
class SceneEngineAck:
    request_id: str
    session_id: str
    process_generation: str
    sequence: int
    document_revision: int
    applied: bool
    error_code: str = ""
    error_message: str = ""
    failed_target_ids: tuple[str, ...] = ()
    unbound_target_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _identity(self.request_id, "request id")
        _identity(self.session_id, "session id")
        _identity(self.process_generation, "process generation")
        _non_negative_int(self.sequence, "ack sequence")
        _non_negative_int(self.document_revision, "ack document revision")
        if not isinstance(self.applied, bool):
            raise ValueError("Ack applied must be a boolean")
        if not isinstance(self.error_code, str) or not isinstance(self.error_message, str):
            raise ValueError("Ack error fields must be strings")
        if self.applied and (self.error_code or self.error_message):
            raise ValueError("A successful ack cannot contain an error")
        if not self.applied and not self.error_code:
            raise ValueError("A rejected ack must contain an error code")
        for targets in (self.failed_target_ids, self.unbound_target_ids):
            if not isinstance(targets, tuple) or len(targets) > MAXIMUM_OUTPUT_WINDOW_TARGETS:
                raise ValueError("Invalid window target failures")
            for target_id in targets:
                require_window_target_id(target_id)
            if len(set(targets)) != len(targets):
                raise ValueError("Duplicate failed window target ids")
        if self.failed_target_ids and self.error_code != "window_targets_failed":
            raise ValueError("Failed window target ids require a window target failure")
        if not set(self.unbound_target_ids).issubset(self.failed_target_ids):
            raise ValueError("Unbound window targets must be among the failed targets")


@dataclass(frozen=True, slots=True)
class ScenePreparation:
    request_id: str
    session_id: str
    process_generation: str
    sequence: int
    document_revision: int
    bus_id: BusId
    scene_id: str
    preparation_token: str
    transition: TransitionSpec
    fallback_applied: bool = False
    fallback_reason: str = ""

    def __post_init__(self) -> None:
        _identity(self.request_id, "request id")
        _identity(self.session_id, "session id")
        _identity(self.process_generation, "process generation")
        _non_negative_int(self.sequence, "preparation sequence")
        _non_negative_int(self.document_revision, "preparation document revision")
        if not isinstance(self.bus_id, BusId):
            raise ValueError("Invalid preparation bus")
        _identity(self.scene_id, "preparation scene id")
        _identity(self.preparation_token, "preparation token")
        if not isinstance(self.transition, TransitionSpec):
            raise ValueError("Invalid prepared transition")
        if not isinstance(self.fallback_applied, bool):
            raise ValueError("Transition fallback state must be a boolean")
        _bounded_text(self.fallback_reason, 256, "transition fallback reason")
        if self.fallback_applied == bool(not self.fallback_reason):
            raise ValueError("Transition fallback state and reason must agree")


@dataclass(frozen=True, slots=True)
class SceneEngineHealth:
    status: SceneEngineStatus
    session_id: str
    process_generation: str
    process_id: int | None
    last_heartbeat_monotonic: float | None
    restart_count: int
    message: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.status, SceneEngineStatus):
            raise ValueError("Invalid scene engine status")
        _bounded_text(self.session_id, 256, "health session id")
        _bounded_text(self.process_generation, 256, "health process generation")
        if self.process_id is not None:
            _positive_int(self.process_id, "health process id")
        if self.last_heartbeat_monotonic is not None and (
            isinstance(self.last_heartbeat_monotonic, bool)
            or not isinstance(self.last_heartbeat_monotonic, (int, float))
            or not isfinite(self.last_heartbeat_monotonic)
            or self.last_heartbeat_monotonic < 0
        ):
            raise ValueError("Invalid health heartbeat")
        _non_negative_int(self.restart_count, "health restart count")
        _bounded_text(self.message, 1024, "health message")


@dataclass(frozen=True, slots=True)
class SceneEngineMetrics:
    request_count: int
    timeout_count: int
    rejected_count: int
    protocol_error_count: int
    restart_count: int
    latency_sample_count: int
    latency_p50_ms: float
    latency_p95_ms: float
    latency_maximum_ms: float

    def __post_init__(self) -> None:
        for value, field_name in (
            (self.request_count, "request count"),
            (self.timeout_count, "timeout count"),
            (self.rejected_count, "rejected count"),
            (self.protocol_error_count, "protocol error count"),
            (self.restart_count, "restart count"),
            (self.latency_sample_count, "latency sample count"),
        ):
            _non_negative_int(value, field_name)
        for value, field_name in (
            (self.latency_p50_ms, "P50 request latency"),
            (self.latency_p95_ms, "P95 request latency"),
            (self.latency_maximum_ms, "maximum request latency"),
        ):
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not isfinite(value)
                or value < 0
            ):
                raise ValueError(f"Invalid {field_name}")
        if not self.latency_p50_ms <= self.latency_p95_ms <= self.latency_maximum_ms:
            raise ValueError("Scene engine latency percentiles must be monotonic")
        if self.latency_sample_count > self.request_count:
            raise ValueError("Scene engine latency samples cannot exceed request count")


@dataclass(frozen=True, slots=True)
class SourceHealthEvent:
    source_id: str
    status: SourceHealthStatus
    error_code: str = ""
    message: str = ""
    configuration_id: str = ""
    document_revision: int = 0

    def __post_init__(self) -> None:
        _identity(self.source_id, "source health id")
        if not isinstance(self.status, SourceHealthStatus):
            raise ValueError("Invalid source health status")
        _bounded_text(self.error_code, 128, "source health error code")
        _bounded_text(self.message, 1024, "source health message")
        _bounded_text(self.configuration_id, 64, "source health configuration id")
        _non_negative_int(self.document_revision, "source health document revision")
        if self.status is SourceHealthStatus.FAILED and not self.error_code:
            raise ValueError("A failed source health event requires an error code")
        if self.status is SourceHealthStatus.READY and self.error_code:
            raise ValueError("A ready source health event cannot contain an error code")


@dataclass(frozen=True, slots=True)
class OutputHealthEvent:
    bus_id: BusId
    state: OutputHealth
    session_id: str
    process_generation: str
    sequence: int

    def __post_init__(self) -> None:
        if not isinstance(self.bus_id, BusId):
            raise ValueError("Invalid output health bus")
        if not isinstance(self.state, OutputHealth):
            raise ValueError("Invalid output health state")
        _identity(self.session_id, "output health session id")
        _identity(self.process_generation, "output health process generation")
        _non_negative_int(self.sequence, "output health sequence")


@dataclass(frozen=True, slots=True)
class EngineHealthEvent:
    health: SceneEngineHealth

    def __post_init__(self) -> None:
        if not isinstance(self.health, SceneEngineHealth):
            raise ValueError("Invalid scene engine health event")


@dataclass(frozen=True, slots=True)
class FrameEgressReadyEvent:
    """A frame egress published a frame for one channel generation."""

    channel_id: str
    generation: int
    handle_token: str

    def __post_init__(self) -> None:
        _identity(self.channel_id, "frame egress channel id")
        _non_negative_int(self.generation, "frame egress generation")
        _identity(self.handle_token, "frame egress handle token")


@dataclass(frozen=True, slots=True)
class ProgramRecordingEvent:
    state: ProgramRecordingNativeState

    def __post_init__(self) -> None:
        if not isinstance(self.state, ProgramRecordingNativeState):
            raise ValueError("Invalid Program recording event")


@dataclass(frozen=True, slots=True)
class MeetingOutputSettings:
    """The hosted-meeting program output (see ``libobs_meeting_output``)."""

    bridge: str
    whip_url: str
    token: str
    width: int = 640
    height: int = 360
    video_kbps: int = 450
    audio_only: bool = False
    fec: bool = True
    hall_feed: AudioDeviceSelection = field(default_factory=AudioDeviceSelection)
    hall_feed_delay_ms: int = 0
    hall_level: str = "auto"  # auto | off | a fixed boost in dB
    echo_ref_port: int = 0    # cancel the hall echo of the reference `receive` sends here; 0 = off

    def to_engine_record(self) -> dict[str, object]:
        feed = self.hall_feed.to_record()
        return {
            "bridge": self.bridge, "whip_url": self.whip_url, "token": self.token,
            "width": int(self.width), "height": int(self.height), "video_kbps": int(self.video_kbps),
            "audio_only": bool(self.audio_only), "fec": bool(self.fec),
            "hall_feed_mode": str(feed.get("mode", "system_default")),
            "hall_feed_device": str(feed.get("device_id", "")),
            "hall_feed_delay_ms": max(0, min(5000, int(self.hall_feed_delay_ms))),
            "hall_level": str(self.hall_level),
            "echo_ref_port": int(self.echo_ref_port),
        }


@dataclass(frozen=True, slots=True)
class MeetingOutputEvent:
    """``state``: idle | starting | live | reconnecting | failed."""

    state: str
    detail: str = ""


@dataclass(frozen=True, slots=True)
class MeetingAudioLevelsEvent:
    """The meeting's sound, a few times a second: the leveled hall feed, the whole mix
    attendees hear (dBFS RMS, -120 for silence) and the hall leveler's gain (dB)."""

    hall_db: float
    program_db: float
    gain_db: float


@dataclass(frozen=True, slots=True)
class MediaPlaybackEvent:
    state: MediaPlaybackNativeState

    def __post_init__(self) -> None:
        if not isinstance(self.state, MediaPlaybackNativeState):
            raise ValueError("Invalid media playback event")


@dataclass(frozen=True, slots=True)
class MediaTrackSelectedEvent:
    """The decoder selected tracks for this epoch. Rendering may still be pending."""

    session_id: str
    process_generation: str
    content_media_epoch: int
    has_video: bool

    def __post_init__(self) -> None:
        _identity(self.session_id, "media track session id")
        _identity(self.process_generation, "media track process generation")
        _bounded_int(self.content_media_epoch, 0, 2**64 - 1, "media track epoch")
        if type(self.has_video) is not bool:
            raise ValueError("Invalid media track video state")


@dataclass(frozen=True, slots=True)
class MediaPresentationReadyEvent:
    """A native video frame or confirmed audio-only presentation is ready.

    `has_video` is true for an uploaded frame and false for acknowledged
    audio-only playback. Both refer to the current presentation epoch.
    """

    session_id: str
    process_generation: str
    content_media_epoch: int
    has_video: bool

    def __post_init__(self) -> None:
        _identity(self.session_id, "media presentation session id")
        _identity(self.process_generation, "media presentation process generation")
        _bounded_int(self.content_media_epoch, 0, 2**64 - 1, "media presentation epoch")
        if type(self.has_video) is not bool:
            raise ValueError("Invalid media presentation video state")


@dataclass(frozen=True, slots=True)
class WindowTargetLostEvent:
    """A bound surface was disconnected after a successful window update."""

    session_id: str
    process_generation: str
    target_id: str
    surface_endpoint: str
    surface_binding_id: int

    def __post_init__(self) -> None:
        _identity(self.session_id, "window target session id")
        _identity(self.process_generation, "window target process generation")
        require_window_target_id(self.target_id)
        _bounded_text(self.surface_endpoint, 120, "window surface endpoint")
        if not self.surface_endpoint.startswith("org.pylibobs.surfaces."):
            raise ValueError("Invalid window surface endpoint")
        _non_negative_int(self.surface_binding_id, "surface binding id")


@dataclass(frozen=True, slots=True)
class MediaPreviewUnavailableEvent:
    """The current player preview binding exhausted its recovery attempts."""

    session_id: str
    process_generation: str
    surface_binding_id: int

    def __post_init__(self) -> None:
        _identity(self.session_id, "media preview session id")
        _identity(self.process_generation, "media preview process generation")
        _non_negative_int(self.surface_binding_id, "preview binding id")


SceneEngineEvent: TypeAlias = (
    SourceHealthEvent
    | OutputHealthEvent
    | EngineHealthEvent
    | FrameEgressReadyEvent
    | ProgramRecordingEvent
    | MeetingOutputEvent
    | MeetingAudioLevelsEvent
    | MediaPlaybackEvent
    | MediaTrackSelectedEvent
    | MediaPresentationReadyEvent
    | WindowTargetLostEvent
    | MediaPreviewUnavailableEvent
)


class SceneEngine(Protocol):
    @property
    def health(self) -> SceneEngineHealth: ...

    @property
    def metrics(self) -> SceneEngineMetrics: ...

    def subscribe(
        self,
        listener: Callable[[SceneEngineEvent], None],
    ) -> Callable[[], None]: ...

    def start(
        self,
        *,
        session_id: str,
        deadline_ms: int,
    ) -> Future[SceneEngineCapabilities]: ...

    def list_local_cameras(
        self,
        *,
        request_id: str,
        deadline_ms: int,
    ) -> Future[LocalCameraDiscovery]: ...

    def reconcile_local_cameras(
        self, topology_revision: int, *, request_id: str, deadline_ms: int,
    ) -> Future[SceneEngineAck]: ...

    def query_local_camera_modes(
        self,
        device_id: str,
        width: int,
        height: int,
        *,
        request_id: str,
        deadline_ms: int,
    ) -> Future[LocalCameraDiscovery]: ...

    def list_audio_devices(
        self,
        *,
        request_id: str,
        deadline_ms: int,
    ) -> Future[AudioDeviceDiscovery]: ...

    def hydrate(
        self,
        snapshot: SceneEngineSnapshot,
        *,
        request_id: str,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]: ...

    def set_content_presentation(
        self,
        content_media_epoch: int,
        *,
        source_kind: ContentSourceKind,
        document_revision: int,
        request_id: str,
        sequence: int,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]:
        """Publish a content presentation without taking a bus to another scene."""
        ...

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
    ) -> Future[ScenePreparation]: ...

    def take_prepared(
        self,
        preparation: ScenePreparation,
        *,
        request_id: str,
        sequence: int,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]: ...

    def cancel_preparation(self, request_id: str) -> None: ...

    def set_idle_screen(
        self, state: IdleScreenState, *, request_id: str, sequence: int,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]: ...

    def preview_layer_geometry(
        self,
        bus_id: BusId,
        scene_id: str,
        layer: SceneLayer,
        *,
        document_revision: int,
        request_id: str,
        sequence: int,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]: ...

    def set_editor_source_preview(
        self,
        scene_id: str,
        layer_id: str | None,
        *,
        document_revision: int,
        request_id: str,
        sequence: int,
        deadline_ms: int,
    ) -> Future[SceneSourcePreview]: ...

    def set_output_enabled(
        self,
        bus_id: BusId,
        enabled: bool,
        *,
        request_id: str,
        sequence: int,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]: ...

    def set_render_enabled(
        self,
        bus_id: BusId,
        enabled: bool,
        *,
        request_id: str,
        sequence: int,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]: ...

    def set_window_targets(
        self,
        targets: tuple[OutputWindowTarget, ...],
        *,
        request_id: str,
        sequence: int,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]: ...

    def set_thumbnail_egress(
        self,
        descriptor: FrameChannelDescriptor | None,
        scene_ids: tuple[str, ...],
        cell_width: int,
        cell_height: int,
        *,
        request_id: str,
        sequence: int,
        deadline_ms: int,
        channel_id: str = SCENE_THUMBNAILS_CHANNEL,
    ) -> Future[SceneEngineAck]: ...

    def start_program_recording(
        self,
        recording: ProgramRecordingRequest,
        *,
        request_id: str,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]: ...

    def set_program_recording_audio(
        self,
        microphone: AudioDeviceSelection,
        system_audio: AudioDeviceSelection,
        *,
        request_id: str,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]: ...

    def stop_program_recording(
        self,
        *,
        request_id: str,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]: ...

    def start_meeting_output(
        self,
        settings: MeetingOutputSettings,
        *,
        request_id: str,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]: ...

    def stop_meeting_output(
        self,
        *,
        request_id: str,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]: ...

    def set_participant_video(
        self,
        slot: int,
        active: bool,
        *,
        request_id: str,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]:
        """Tell the engine whether a remote part-holder holds video ``slot``; an
        inactive slot's sources are cleared instead of freezing on the last frame."""
        ...

    def open_media(
        self,
        path: str,
        *,
        is_local_file: bool,
        autoplay: bool = True,
        volume_percent: int = 100,
        speed_percent: int = 100,
        trim_start_ms: int = 0,
        trim_end_ms: int = 0,
        monitor_audio_activity: bool = False,
        slot: int = 0,
        content_media_epoch: int | None = None,
        request_id: str,
        deadline_ms: int,
        source_released: Callable[[], None] | None = None,
    ) -> tuple[str, Future[SceneEngineAck]]:
        """Return the opening identity immediately alongside its acknowledgement."""
        ...

    def control_media(
        self,
        action: MediaControlAction,
        *,
        position_ms: int = 0,
        slot: int = 0,
        source_id: str | None = None,
        request_id: str,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]: ...

    def set_media_properties(
        self,
        *,
        volume_percent: int,
        speed_percent: int,
        slot: int = 0,
        request_id: str,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]: ...

    def set_media_audio_activity(
        self, enabled: bool, *, request_id: str, deadline_ms: int,
    ) -> Future[SceneEngineAck]: ...

    def stop(self) -> None: ...


def _validate_bus_pairs(
    pairs: object,
    *,
    value_type: type,
    field_name: str,
) -> None:
    if not isinstance(pairs, tuple) or not all(
        isinstance(pair, tuple)
        and len(pair) == 2
        and isinstance(pair[0], BusId)
        and isinstance(pair[1], value_type)
        and (value_type is not bool or type(pair[1]) is bool)
        for pair in pairs
    ):
        raise ValueError(f"{field_name} must be an immutable typed bus tuple")
    buses = tuple(pair[0] for pair in pairs)
    if len(buses) != len(BusId) or set(buses) != set(BusId):
        raise ValueError(f"{field_name} must define every output bus once")


def _identity(value: object, field_name: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 256
        or any(ord(character) < 32 or ord(character) == 127 for character in value)
    ):
        raise ValueError(f"Invalid {field_name}")
    return value


def _bounded_text(value: object, maximum: int, field_name: str) -> None:
    if (
        not isinstance(value, str)
        or len(value) > maximum
        or any(ord(character) < 32 and character not in "\t\n\r" for character in value)
    ):
        raise ValueError(f"Invalid {field_name}")


def _booleans(*values: object) -> None:
    if not all(type(value) is bool for value in values):
        raise ValueError("Capability flags must be booleans")


def _positive_int(value: object, field_name: str) -> None:
    _bounded_int(value, 1, 2**63 - 1, field_name)


def _non_negative_int(value: object, field_name: str) -> None:
    _bounded_int(value, 0, 2**63 - 1, field_name)


def _bounded_int(value: object, minimum: int, maximum: int, field_name: str) -> None:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"Invalid {field_name}")
