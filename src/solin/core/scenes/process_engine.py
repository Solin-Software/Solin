from __future__ import annotations

import json
import logging
import math
import os
import random
import re
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future, TimeoutError as FutureTimeoutError
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, TypeVar, cast
from uuid import uuid4

from solin.core.scenes.engine import (
    DEFAULT_ENGINE_STARTUP_DEADLINE_MS,
    REMOTE_SCENE_PREVIEWS_CHANNEL,
    SCENE_THUMBNAILS_CHANNEL,
    is_remote_scene_preview_layout,
    is_scene_render_channel,
    remote_scene_preview_atlas_height,
    MAXIMUM_OUTPUT_WINDOW_TARGETS,
    EngineHealthEvent,
    FrameEgressReadyEvent,
    FrameChannelDescriptor,
    LocalCameraDevice,
    LocalCameraDiscovery,
    LocalCameraProbe,
    LocalCameraProbeStatus,
    LocalVideoFormat,
    LocalVideoFrameInterval,
    LocalVideoFrameRateRange,
    LocalVideoResolutionRange,
    LocalCameraModeQuery,
    MAXIMUM_LOCAL_CAMERA_CAPABILITIES,
    MAXIMUM_LOCAL_CAMERA_DEVICES,
    MediaPlaybackEvent,
    MediaPreviewUnavailableEvent,
    MediaPresentationReadyEvent,
    MediaTrackSelectedEvent,
    OutputHealthEvent,
    OutputWindowTarget,
    SceneEngineAck,
    SceneEngineCapabilities,
    SceneEngineEvent,
    SceneEngineHealth,
    SceneEngineMetrics,
    SceneEngineSnapshot,
    SceneEngineStatus,
    ScenePreparation,
    SceneSourcePreview,
    ProgramRecordingEvent,
    MeetingAudioLevelsEvent,
    MeetingOutputEvent,
    MeetingOutputSettings,
    SourceHealthEvent,
    SourceHealthStatus,
    WindowTargetLostEvent,
    require_window_target_id,
    scene_engine_document_record,
)
from solin.core.scenes.idle import IdleScreenState
from solin.core.scenes.output_health import OutputHealth
from solin.core.scenes.media_control import (
    ContentSourceKind,
    MAXIMUM_MEDIA_PATH_LENGTH,
    MediaControlAction,
    MediaPlaybackNativeState,
    MediaPlaybackState,
    normalize_media_slot,
)
from solin.core.scenes.recording import (
    MAXIMUM_AUDIO_DEVICES,
    MAXIMUM_AUDIO_DEVICE_ID_LENGTH,
    MAXIMUM_AUDIO_DEVICE_NAME_LENGTH,
    AudioDevice,
    AudioDeviceDirection,
    AudioDeviceDiscovery,
    AudioDeviceSelection,
    ProgramRecordingNativeState,
    ProgramRecordingRequest,
    ProgramRecordingStatus,
)
from solin.core.scenes.ipc_protocol import (
    PROTOCOL_VERSION,
    SceneIpcEnvelope,
    SceneIpcError,
    SceneIpcFrameError,
    SceneIpcMessageError,
    read_envelope,
    require_bool,
    require_identity,
    require_non_negative_int,
    require_payload_fields,
    require_text,
    require_uint64,
    write_envelope,
)
from solin.core.scenes.model import (
    BusId,
    CameraMediaType,
    SceneLayer,
    TransitionKind,
    TransitionSpec,
)


_SUPERVISOR_TICK_SECONDS = 0.05
_SUPERVISOR_SHUTDOWN_MARGIN_SECONDS = 0.5
_HELLO_FIELDS = frozenset(
    {
        "local_cameras",
        "rtsp_cameras",
        "hardware_compositing",
        "virtual_camera",
        "program_recording",
        "audio_input_capture",
        "system_audio_capture",
    }
)
_ACK_FIELDS = frozenset({"applied", "error_code", "error_message"})
_ERROR_FIELDS = frozenset({"error_code", "error_message"})
_PREPARATION_FIELDS = frozenset(
    {
        "bus_id",
        "scene_id",
        "preparation_token",
        "transition",
        "fallback_applied",
        "fallback_reason",
    }
)
_TRANSITION_FIELDS = frozenset({"kind", "duration_ms"})
_HEARTBEAT_FIELDS = frozenset({"monotonic_ms"})
_SOURCE_HEALTH_FIELDS = frozenset({"source_id", "status", "error_code", "message", "configuration_id"})
_FRAME_EGRESS_READY_FIELDS = frozenset({"channel_id", "generation", "handle_token"})
_LOCAL_CAMERA_LIST_FIELDS = frozenset({"supported", "ready", "generation", "devices", "error_code"})
_LOCAL_CAMERA_FIELDS = frozenset(
    {"device_id", "display_name", "software_device", "formats", "probe", "resolution_ranges", "frame_rate_ranges"}
)
_LOCAL_CAMERA_PROBE_FIELDS = frozenset(
    {"status", "backend", "failure_stage", "error_code", "native_error_code"}
)
_LOCAL_VIDEO_FORMAT_FIELDS = frozenset(
    {
        "media_type",
        "pixel_format",
        "native_format",
        "width",
        "height",
        "fps_numerator",
        "fps_denominator",
    }
)
_AUDIO_DEVICE_LIST_FIELDS = frozenset(
    {"supported", "ready", "generation", "devices", "error_code"}
)
_AUDIO_DEVICE_FIELDS = frozenset(
    {"device_id", "display_name", "direction", "is_default"}
)
_PROGRAM_RECORDING_STATE_FIELDS = frozenset(
    {
        "status",
        "path",
        "error_code",
        "message",
        "microphone_warning",
        "system_audio_warning",
        "dropped_frames",
        "duplicated_frames",
        "frame_feed_p95_ns",
    }
)
_MEDIA_PLAYBACK_STATE_FIELDS = frozenset(
    {"state", "position_ms", "duration_ms", "path", "error_code", "slot", "audio_silent", "source_id"}
)
_T = TypeVar("_T")
log = logging.getLogger(__name__)

# The sidecar's stdout is dup2'd onto its stderr, so every line libobs and its
# plugins print is re-emitted into Solin's rotating log — the log users attach to
# bug reports. Camera and media URLs routinely carry credentials: ffmpeg_source
# dumps its `input` setting on update, media-playback prints the whole URL when a
# stream fails to open, and some camera firmware wants the login inside the path.
# Redact before any of it is written, so this covers plugins Solin does not own.
_USERINFO_IN_URL = re.compile(r"(?P<scheme>\b[a-z][a-z0-9+.-]*://)[^/\s@]*:[^/\s@]*@")
# No leading \b: camera firmware writes the login inside the path as
# "user=admin_password=hunter2", where the character before "password" is an
# underscore — a word character, so a boundary never matches there.
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)(password|passwd|pwd|secret|token|auth)=[^\s&'\"]+"
)


def redact_secrets(message: str) -> str:
    """Mask credentials in a line before it reaches the log file."""
    redacted = _USERINFO_IN_URL.sub(lambda m: m.group("scheme") + "***@", message)
    return _SECRET_ASSIGNMENT.sub(lambda m: m.group(1) + "=***", redacted)



class SceneEngineProcessError(RuntimeError):
    """Base class for failures at the isolated scene-engine boundary."""


class SceneEngineNotReadyError(SceneEngineProcessError):
    """Raised when a command is issued while no engine generation is ready."""


class SceneEngineRequestTimeoutError(SceneEngineProcessError):
    """Raised when the engine does not answer before a command deadline."""


class SceneEngineProtocolError(SceneEngineProcessError):
    """Raised when the child violates the versioned control protocol."""


class _CameraDiscoveryValidationError(SceneIpcMessageError):
    """A camera contract failure with safe, positional diagnostic context."""

    def __init__(
        self,
        error: ValueError,
        *,
        generation: int | None,
        device_index: int | None,
        format_index: int | None,
        raw_format: object,
    ) -> None:
        # Camera validators use fixed field/invariant names, never payload values.
        super().__init__(str(error))
        self.diagnostics = {
            "reason": str(error),
            "validation_error_type": type(error).__name__,
            "camera_generation": generation,
            "device_index": device_index,
            "format_index": format_index,
            "format_values": _camera_format_diagnostics(raw_format),
        }


def _camera_format_diagnostics(raw_format: object) -> dict[str, object]:
    if not isinstance(raw_format, dict):
        return {}
    values: dict[str, object] = {}
    for field in ("width", "height", "fps_numerator", "fps_denominator"):
        value = raw_format.get(field)
        values[field] = (
            value
            if type(value) is int and -(2**63) <= value < 2**63
            else {"type": type(value).__name__}
        )
    return values


def _log_protocol_error(
    error: ValueError,
    *,
    stage: str,
    message_type: str = "",
    expected_message_type: str = "",
) -> None:
    details: dict[str, object] = {
        "stage": stage,
        "message_type": message_type,
        "expected_message_type": expected_message_type,
        "error_type": type(error).__name__,
    }
    if isinstance(error, _CameraDiscoveryValidationError):
        details.update(error.diagnostics)
    elif type(error) in (SceneIpcMessageError, SceneIpcFrameError):
        # The wire validators describe fixed schema rules, not raw payloads.
        details["reason"] = str(error)
    # Keep the failure location even for non-camera errors, without logging raw
    # exception values, payloads, trace source lines, or local filesystem paths.
    frames: list[dict[str, object]] = []
    traceback = (
        error.__cause__.__traceback__
        if isinstance(error, _CameraDiscoveryValidationError) and error.__cause__ is not None
        else error.__traceback__
    )
    while traceback is not None:
        frames.append(
            {
                "file": Path(traceback.tb_frame.f_code.co_filename).name,
                "function": traceback.tb_frame.f_code.co_name,
                "line": traceback.tb_lineno,
            }
        )
        traceback = traceback.tb_next
    details["trace"] = frames[-4:]
    log.warning("scene_engine_protocol_error %s", json.dumps(details, separators=(",", ":")))


class SceneEngineCommandRejectedError(SceneEngineProcessError):
    """Raised when a valid command cannot be performed by the current engine."""

    def __init__(self, error_code: str) -> None:
        super().__init__("Scene engine command was rejected")
        self.error_code = error_code


@dataclass(frozen=True, slots=True)
class SceneEngineProcessConfig:
    executable: Path
    arguments: tuple[str, ...] = ()
    hello_timeout_ms: int = DEFAULT_ENGINE_STARTUP_DEADLINE_MS
    heartbeat_interval_ms: int = 500
    heartbeat_timeout_ms: int = 2000
    stop_timeout_ms: int = 1500
    maximum_restarts: int = 3
    restart_window_seconds: float = 60.0
    restart_initial_delay_ms: int = 250
    restart_maximum_delay_ms: int = 4000
    restart_jitter_ratio: float = 0.2

    def __post_init__(self) -> None:
        if not isinstance(self.executable, Path):
            raise TypeError("Scene engine executable must be a Path")
        if not isinstance(self.arguments, tuple) or not all(
            isinstance(argument, str) and argument for argument in self.arguments
        ):
            raise ValueError("Scene engine arguments must be a non-empty string tuple")
        for value, field_name in (
            (self.hello_timeout_ms, "hello timeout"),
            (self.heartbeat_interval_ms, "heartbeat interval"),
            (self.heartbeat_timeout_ms, "heartbeat timeout"),
            (self.stop_timeout_ms, "stop timeout"),
            (self.restart_initial_delay_ms, "restart initial delay"),
            (self.restart_maximum_delay_ms, "restart maximum delay"),
        ):
            if type(value) is not int or value <= 0:
                raise ValueError(f"Invalid {field_name}")
        if self.heartbeat_timeout_ms <= self.heartbeat_interval_ms:
            raise ValueError("Heartbeat timeout must exceed its interval")
        if self.restart_maximum_delay_ms < self.restart_initial_delay_ms:
            raise ValueError("Restart maximum delay must not be shorter than its initial delay")
        if type(self.maximum_restarts) is not int or self.maximum_restarts < 0:
            raise ValueError("Invalid maximum restart count")
        if (
            isinstance(self.restart_window_seconds, bool)
            or not isinstance(self.restart_window_seconds, (int, float))
            or not self.restart_window_seconds > 0
        ):
            raise ValueError("Invalid restart window")
        if (
            isinstance(self.restart_jitter_ratio, bool)
            or not isinstance(self.restart_jitter_ratio, (int, float))
            or not 0 <= self.restart_jitter_ratio <= 1
        ):
            raise ValueError("Invalid restart jitter ratio")


@dataclass(slots=True)
class _RequestIdentity:
    session_id: str
    process_generation: str
    sequence: int
    document_revision: int
    deadline_monotonic_ms: int

    def matches(self, envelope: SceneIpcEnvelope) -> bool:
        return (
            envelope.session_id == self.session_id
            and envelope.process_generation == self.process_generation
            and envelope.sequence == self.sequence
            and envelope.document_revision == self.document_revision
            and envelope.deadline_monotonic_ms == self.deadline_monotonic_ms
        )


@dataclass(slots=True)
class _PendingRequest(_RequestIdentity):
    expected_message_type: str
    started_monotonic: float
    is_liveness_probe: bool
    converter: Callable[[SceneIpcEnvelope], object]
    future: Future[object]
    is_background: bool = False
    is_media_open: bool = False

    def accepts(self, envelope: SceneIpcEnvelope) -> bool:
        return envelope.message_type in (self.expected_message_type, "error") and self.matches(envelope)


@dataclass(frozen=True, slots=True)
class _MediaSource:
    process: subprocess.Popen[bytes]
    identity: _RequestIdentity
    source_id: str
    slot: int
    release: Callable[[], None] | None


class SubprocessSceneEngine:
    """Supervised, non-blocking adapter for an isolated scene-engine process."""

    def __init__(
        self,
        config: SceneEngineProcessConfig,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        random_uniform: Callable[[float, float], float] | None = None,
    ) -> None:
        self._config = config
        self._monotonic = monotonic
        self._random_uniform = random_uniform or random.SystemRandom().uniform
        self._lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._listeners: set[Callable[[SceneEngineEvent], None]] = set()
        self._pending: dict[str, _PendingRequest] = {}
        self._media_sources: dict[str, _MediaSource] = {}
        self._latency_samples_ms: deque[float] = deque(maxlen=1024)
        self._request_count = 0
        self._timeout_count = 0
        self._rejected_count = 0
        # Resolves a source credential reference to a login at hydrate time.
        self._credential_resolver: Callable[[str], tuple[str, str] | None] | None = None
        self._protocol_error_count = 0
        self._process: subprocess.Popen[bytes] | None = None
        self._supervisor: threading.Thread | None = None
        self._shutdown_worker: threading.Thread | None = None
        self._stop_deadline: float | None = None
        self._stdout_reader_context = threading.local()
        self._stop_event = threading.Event()
        self._generation_failed = threading.Event()
        self._session_id = "not-started"
        self._process_generation = "not-started"
        self._last_control_progress_monotonic: float | None = None
        self._last_command_timeout_monotonic: float | None = None
        self._document_revision = 0
        self._heartbeat_request_id: str | None = None
        self._restart_count = 0
        self._restart_times: deque[float] = deque()
        self._started = False
        self._ready = False
        self._start_future: Future[SceneEngineCapabilities] | None = None
        self._health = SceneEngineHealth(
            status=SceneEngineStatus.STOPPED,
            session_id=self._session_id,
            process_generation=self._process_generation,
            process_id=None,
            last_heartbeat_monotonic=None,
            restart_count=0,
        )

    @property
    def health(self) -> SceneEngineHealth:
        with self._lock:
            return self._health

    @property
    def metrics(self) -> SceneEngineMetrics:
        with self._lock:
            samples = tuple(self._latency_samples_ms)
            request_count = self._request_count
            timeout_count = self._timeout_count
            rejected_count = self._rejected_count
            protocol_error_count = self._protocol_error_count
            restart_count = self._restart_count
        ordered = sorted(samples)
        return SceneEngineMetrics(
            request_count=request_count,
            timeout_count=timeout_count,
            rejected_count=rejected_count,
            protocol_error_count=protocol_error_count,
            restart_count=restart_count,
            latency_sample_count=len(ordered),
            latency_p50_ms=_percentile(ordered, 0.50),
            latency_p95_ms=_percentile(ordered, 0.95),
            latency_maximum_ms=ordered[-1] if ordered else 0.0,
        )

    def subscribe(
        self,
        listener: Callable[[SceneEngineEvent], None],
    ) -> Callable[[], None]:
        if not callable(listener):
            raise TypeError("Scene engine listener must be callable")
        with self._lock:
            self._listeners.add(listener)

        def unsubscribe() -> None:
            with self._lock:
                self._listeners.discard(listener)

        return unsubscribe

    def start(
        self,
        *,
        session_id: str,
        deadline_ms: int,
    ) -> Future[SceneEngineCapabilities]:
        _validate_identity(session_id, "session id")
        _validate_deadline(deadline_ms)
        with self._lock:
            if self._started:
                return _failed_future(SceneEngineProcessError("Scene engine is already started"))
            if self._supervisor is not None and self._supervisor.is_alive():
                return _failed_future(SceneEngineProcessError("Scene engine is still stopping"))
            self._started = True
            self._session_id = session_id
            self._process_generation = "not-started"
            self._restart_count = 0
            self._restart_times.clear()
            self._document_revision = 0
            self._heartbeat_request_id = None
            self._latency_samples_ms.clear()
            self._request_count = 0
            self._timeout_count = 0
            self._rejected_count = 0
            self._protocol_error_count = 0
            self._stop_deadline = None
            self._stop_event.clear()
            self._generation_failed.clear()
            future: Future[SceneEngineCapabilities] = Future()
            self._start_future = future
            self._supervisor = threading.Thread(
                target=self._supervise,
                args=(min(deadline_ms, self._config.hello_timeout_ms),),
                name="solin-scene-engine-supervisor",
                daemon=True,
            )
            self._supervisor.start()
            return future

    def set_credential_resolver(
        self,
        resolver: Callable[[str], tuple[str, str] | None] | None,
    ) -> None:
        """Supply the reader that turns a credential reference into a login.

        The engine client resolves references itself so the secret never enters the
        document record — that record is persisted to disk and kept in a long-lived
        graph-signature cache. Resolved values travel only on the sidecar's
        anonymous stdin pipe, and only for as long as a hydrate takes.
        """
        self._credential_resolver = resolver

    def _source_credentials_record(self, document: object) -> dict[str, object]:
        resolver = self._credential_resolver
        if resolver is None:
            return {}
        record: dict[str, object] = {}
        for source in getattr(document, "sources", ()) or ():
            reference = getattr(source, "credential_ref", "")
            if not reference:
                continue
            try:
                resolved = resolver(reference)
            except Exception:  # noqa: BLE001 - a vault failure must not block hydrate
                log.warning("Could not resolve a source credential", exc_info=True)
                continue
            if not resolved:
                continue
            username, password = resolved
            record[source.id] = {"username": username, "password": password}
        return record

    def hydrate(
        self,
        snapshot: SceneEngineSnapshot,
        *,
        request_id: str,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]:
        if not isinstance(snapshot, SceneEngineSnapshot):
            return _failed_future(TypeError("Invalid scene engine snapshot"))
        payload: dict[str, object] = {
            "document": scene_engine_document_record(snapshot.document),
            "idle_screen": snapshot.idle_screen.to_record(),
            "active_scenes": {
                bus_id.value: scene_id for bus_id, scene_id in snapshot.active_scenes
            },
            "render_enabled": {
                bus_id.value: enabled for bus_id, enabled in snapshot.render_enabled
            },
            "output_enabled": {
                bus_id.value: enabled for bus_id, enabled in snapshot.output_enabled
            },
            "content_ingress": _frame_channel_record(snapshot.content_ingress),
            "preview_egress": _frame_channel_record(snapshot.preview_egress),
            "program_egress": _frame_channel_record(snapshot.program_egress),
            "window_targets": [
                _window_target_record(target) for target in snapshot.window_targets
            ],
        }
        credentials = self._source_credentials_record(snapshot.document)
        if credentials:
            payload["source_credentials"] = credentials
        return self._request(
            message_type="hydrate",
            expected_message_type="ack",
            request_id=request_id,
            sequence=snapshot.sequence,
            document_revision=snapshot.document.revision,
            deadline_ms=deadline_ms,
            payload=payload,
            converter=lambda envelope: self._hydration_ack_from_envelope(
                envelope,
                snapshot.document.revision,
            ),
        )

    def list_local_cameras(
        self,
        *,
        request_id: str,
        deadline_ms: int,
    ) -> Future[LocalCameraDiscovery]:
        return self._request(
            message_type="list_local_cameras",
            expected_message_type="local_camera_list",
            request_id=request_id,
            sequence=0,
            document_revision=0,
            deadline_ms=deadline_ms,
            payload={},
            converter=_local_camera_discovery_from_envelope,
        )

    def reconcile_local_cameras(
        self, topology_revision: int, *, request_id: str, deadline_ms: int,
    ) -> Future[SceneEngineAck]:
        require_non_negative_int(topology_revision, "camera topology revision")
        return self._request(
            message_type="reconcile_local_cameras", expected_message_type="ack",
            request_id=request_id, sequence=0, document_revision=0,
            deadline_ms=deadline_ms, payload={"topology_revision": topology_revision},
            converter=_ack_from_envelope,
        )

    def query_local_camera_modes(
        self,
        device_id: str,
        width: int,
        height: int,
        *,
        request_id: str,
        deadline_ms: int,
    ) -> Future[LocalCameraDiscovery]:
        query = LocalCameraModeQuery(device_id, width, height)
        return self._request(
            message_type="query_local_camera_modes",
            expected_message_type="local_camera_modes",
            request_id=request_id,
            sequence=0,
            document_revision=0,
            deadline_ms=deadline_ms,
            payload={"device_id": query.device_id, "width": query.width, "height": query.height},
            converter=lambda envelope: _local_camera_modes_from_envelope(envelope, query),
        )

    def list_audio_devices(
        self,
        *,
        request_id: str,
        deadline_ms: int,
    ) -> Future[AudioDeviceDiscovery]:
        return self._request(
            message_type="list_audio_devices",
            expected_message_type="audio_device_list",
            request_id=request_id,
            sequence=0,
            document_revision=0,
            deadline_ms=deadline_ms,
            payload={},
            converter=_audio_device_discovery_from_envelope,
        )

    def _hydration_ack_from_envelope(
        self,
        envelope: SceneIpcEnvelope,
        document_revision: int,
    ) -> SceneEngineAck:
        acknowledgement = _ack_from_envelope(envelope)
        if acknowledgement.applied:
            with self._lock:
                self._document_revision = document_revision
        return acknowledgement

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
        if (
            isinstance(content_media_epoch, bool)
            or not isinstance(content_media_epoch, int)
            or not 0 <= content_media_epoch <= 2**64 - 1
        ):
            return _failed_future(ValueError("Invalid content media epoch"))
        if not isinstance(source_kind, ContentSourceKind):
            return _failed_future(ValueError("Invalid content source kind"))
        return self._request(
            message_type="set_content_presentation",
            expected_message_type="ack",
            request_id=request_id,
            sequence=sequence,
            document_revision=document_revision,
            deadline_ms=deadline_ms,
            payload={
                "content_media_epoch": content_media_epoch,
                "content_source_kind": source_kind.value,
            },
            converter=_ack_from_envelope,
        )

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
        if not isinstance(bus_id, BusId):
            return _failed_future(TypeError("Invalid output bus"))
        if not isinstance(transition, TransitionSpec):
            return _failed_future(TypeError("Invalid scene transition"))
        if not isinstance(content_source_kind, ContentSourceKind):
            return _failed_future(TypeError("Invalid content source kind"))
        if content_media_epoch is not None and (
            isinstance(content_media_epoch, bool)
            or not isinstance(content_media_epoch, int)
            or not 0 <= content_media_epoch <= 2**64 - 1
        ):
            return _failed_future(
                ValueError("Content media epoch must be a non-negative 64-bit integer")
            )
        _validate_identity(scene_id, "scene id")
        return self._request(
            message_type="prepare_scene",
            expected_message_type="scene_prepared",
            request_id=request_id,
            sequence=sequence,
            document_revision=document_revision,
            deadline_ms=deadline_ms,
            payload={
                "bus_id": bus_id.value,
                "scene_id": scene_id,
                "transition": transition.to_record(),
                "content_media_epoch": content_media_epoch,
                "content_source_kind": content_source_kind.value,
            },
            converter=_preparation_from_envelope,
        )

    def take_prepared(
        self,
        preparation: ScenePreparation,
        *,
        request_id: str,
        sequence: int,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]:
        if not isinstance(preparation, ScenePreparation):
            return _failed_future(TypeError("Invalid scene preparation"))
        return self._request(
            message_type="take_prepared",
            expected_message_type="ack",
            request_id=request_id,
            sequence=sequence,
            document_revision=preparation.document_revision,
            deadline_ms=deadline_ms,
            payload={
                "bus_id": preparation.bus_id.value,
                "scene_id": preparation.scene_id,
                "preparation_token": preparation.preparation_token,
            },
            converter=_ack_from_envelope,
        )

    def cancel_preparation(self, request_id: str) -> None:
        _validate_identity(request_id, "request id")
        with self._lock:
            pending = self._pending.pop(request_id, None)
        if pending is not None and not pending.future.done():
            pending.future.cancel()
        self._notify(
            message_type="cancel_preparation",
            payload={"cancelled_request_id": request_id},
        )

    def set_idle_screen(
        self, state: IdleScreenState, *, request_id: str, sequence: int,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]:
        if not isinstance(state, IdleScreenState):
            return _failed_future(TypeError("Invalid idle screen state"))
        return self._request(
            message_type="set_idle_screen", expected_message_type="ack",
            request_id=request_id, sequence=sequence,
            document_revision=self._document_revision, deadline_ms=deadline_ms,
            payload={"idle_screen": state.to_record()}, converter=_ack_from_envelope,
        )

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
    ) -> Future[SceneEngineAck]:
        if not isinstance(bus_id, BusId):
            return _failed_future(TypeError("Invalid preview bus"))
        if not isinstance(layer, SceneLayer):
            return _failed_future(TypeError("Invalid preview layer"))
        try:
            _validate_identity(scene_id, "scene id")
        except (TypeError, ValueError) as exc:
            return _failed_future(exc)
        return self._request(
            message_type="preview_layer_geometry",
            expected_message_type="ack",
            request_id=request_id,
            sequence=sequence,
            document_revision=document_revision,
            deadline_ms=deadline_ms,
            payload={
                "bus_id": bus_id.value,
                "scene_id": scene_id,
                "layer": layer.to_record(),
            },
            converter=_ack_from_envelope,
        )

    def set_editor_source_preview(
        self,
        scene_id: str,
        layer_id: str | None,
        *,
        document_revision: int,
        request_id: str,
        sequence: int,
        deadline_ms: int,
    ) -> Future[SceneSourcePreview]:
        try:
            _validate_identity(scene_id, "scene id")
            if layer_id is not None:
                _validate_identity(layer_id, "layer id")
        except (TypeError, ValueError) as exc:
            return _failed_future(exc)
        return self._request(
            message_type="set_editor_source_preview",
            expected_message_type="editor_source_preview",
            request_id=request_id,
            sequence=sequence,
            document_revision=document_revision,
            deadline_ms=deadline_ms,
            payload={"scene_id": scene_id, "layer_id": layer_id},
            converter=_editor_source_preview_from_envelope,
        )

    def set_output_enabled(
        self,
        bus_id: BusId,
        enabled: bool,
        *,
        request_id: str,
        sequence: int,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]:
        if bus_id is not BusId.VIRTUAL_CAMERA:
            return _failed_future(ValueError("Only the virtual camera can be enabled explicitly"))
        if type(enabled) is not bool:
            return _failed_future(TypeError("Output enabled state must be a boolean"))
        with self._lock:
            document_revision = self._document_revision
        return self._request(
            message_type="set_output_enabled",
            expected_message_type="ack",
            request_id=request_id,
            sequence=sequence,
            document_revision=document_revision,
            deadline_ms=deadline_ms,
            payload={"bus_id": bus_id.value, "enabled": enabled},
            converter=_ack_from_envelope,
        )

    def set_render_enabled(
        self,
        bus_id: BusId,
        enabled: bool,
        *,
        request_id: str,
        sequence: int,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]:
        if not isinstance(bus_id, BusId):
            return _failed_future(TypeError("Invalid render bus"))
        if type(enabled) is not bool:
            return _failed_future(TypeError("Render enabled state must be a boolean"))
        with self._lock:
            document_revision = self._document_revision
        return self._request(
            message_type="set_render_enabled",
            expected_message_type="ack",
            request_id=request_id,
            sequence=sequence,
            document_revision=document_revision,
            deadline_ms=deadline_ms,
            payload={"bus_id": bus_id.value, "enabled": enabled},
            converter=_ack_from_envelope,
        )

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
    ) -> Future[SceneEngineAck]:
        if not is_scene_render_channel(channel_id):
            return _failed_future(TypeError("Invalid thumbnail channel"))
        if descriptor is not None and not isinstance(descriptor, FrameChannelDescriptor):
            return _failed_future(TypeError("Invalid thumbnail egress descriptor"))
        if not isinstance(scene_ids, tuple) or not all(
            isinstance(scene_id, str) and scene_id for scene_id in scene_ids
        ):
            return _failed_future(TypeError("Invalid thumbnail scene ids"))
        if channel_id == REMOTE_SCENE_PREVIEWS_CHANNEL and descriptor is not None and (
            not is_remote_scene_preview_layout(len(scene_ids), cell_width, cell_height)
            or descriptor.channel_id != channel_id
            or descriptor.width != cell_width
            or descriptor.height != remote_scene_preview_atlas_height(len(scene_ids), cell_height)
        ):
            return _failed_future(ValueError("Invalid remote scene preview atlas"))
        with self._lock:
            document_revision = self._document_revision
        return self._request(
            message_type="set_thumbnail_egress",
            expected_message_type="ack",
            request_id=request_id,
            sequence=sequence,
            document_revision=document_revision,
            deadline_ms=deadline_ms,
            payload={
                "channel_id": channel_id,
                "thumbnail_egress": _frame_channel_record(descriptor),
                "scene_ids": list(scene_ids),
                "cell_width": int(cell_width),
                "cell_height": int(cell_height),
            },
            converter=_ack_from_envelope,
        )

    def set_window_targets(
        self,
        targets: tuple[OutputWindowTarget, ...],
        *,
        request_id: str,
        sequence: int,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]:
        if (
            not isinstance(targets, tuple)
            or len(targets) > MAXIMUM_OUTPUT_WINDOW_TARGETS
            or not all(isinstance(target, OutputWindowTarget) for target in targets)
        ):
            return _failed_future(TypeError("Invalid window targets"))
        target_ids = tuple(target.target_id for target in targets)
        if len(target_ids) != len(set(target_ids)):
            return _failed_future(ValueError("Window target ids must be unique"))
        with self._lock:
            document_revision = self._document_revision
        return self._request(
            message_type="set_window_targets",
            expected_message_type="ack",
            request_id=request_id,
            sequence=sequence,
            document_revision=document_revision,
            deadline_ms=deadline_ms,
            payload={
                "window_targets": [
                    _window_target_record(target) for target in targets
                ]
            },
            converter=_ack_from_envelope,
        )

    def start_program_recording(
        self,
        recording: ProgramRecordingRequest,
        *,
        request_id: str,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]:
        if not isinstance(recording, ProgramRecordingRequest):
            return _failed_future(TypeError("Invalid Program recording request"))
        with self._lock:
            document_revision = self._document_revision
        return self._request(
            message_type="start_program_recording",
            expected_message_type="ack",
            request_id=request_id,
            sequence=0,
            document_revision=document_revision,
            deadline_ms=deadline_ms,
            payload={
                "path": str(recording.path),
                "width": recording.width,
                "height": recording.height,
                "fps_numerator": recording.fps_numerator,
                "fps_denominator": recording.fps_denominator,
                "microphone": recording.microphone.to_engine_record(),
                "system_audio": recording.system_audio.to_engine_record(),
            },
            converter=_ack_from_envelope,
        )

    def set_program_recording_audio(
        self,
        microphone: AudioDeviceSelection,
        system_audio: AudioDeviceSelection,
        *,
        request_id: str,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]:
        if not isinstance(microphone, AudioDeviceSelection) or not isinstance(
            system_audio,
            AudioDeviceSelection,
        ):
            return _failed_future(TypeError("Invalid Program recording audio configuration"))
        with self._lock:
            document_revision = self._document_revision
        return self._request(
            message_type="set_program_recording_audio",
            expected_message_type="ack",
            request_id=request_id,
            sequence=0,
            document_revision=document_revision,
            deadline_ms=deadline_ms,
            payload={
                "microphone": microphone.to_engine_record(),
                "system_audio": system_audio.to_engine_record(),
            },
            converter=_ack_from_envelope,
        )

    def stop_program_recording(
        self,
        *,
        request_id: str,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]:
        with self._lock:
            document_revision = self._document_revision
        return self._request(
            message_type="stop_program_recording",
            expected_message_type="ack",
            request_id=request_id,
            sequence=0,
            document_revision=document_revision,
            deadline_ms=deadline_ms,
            payload={},
            converter=_ack_from_envelope,
        )

    def start_meeting_output(
        self,
        settings: MeetingOutputSettings,
        *,
        request_id: str,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]:
        if not isinstance(settings, MeetingOutputSettings):
            return _failed_future(TypeError("Invalid meeting output settings"))
        with self._lock:
            document_revision = self._document_revision
        return self._request(
            message_type="start_meeting_output",
            expected_message_type="ack",
            request_id=request_id,
            sequence=0,
            document_revision=document_revision,
            deadline_ms=deadline_ms,
            payload=settings.to_engine_record(),
            converter=_ack_from_envelope,
        )

    def stop_meeting_output(
        self,
        *,
        request_id: str,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]:
        with self._lock:
            document_revision = self._document_revision
        return self._request(
            message_type="stop_meeting_output",
            expected_message_type="ack",
            request_id=request_id,
            sequence=0,
            document_revision=document_revision,
            deadline_ms=deadline_ms,
            payload={},
            converter=_ack_from_envelope,
        )

    def set_participant_video(
        self,
        slot: int,
        active: bool,
        *,
        request_id: str,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]:
        if isinstance(slot, bool) or not isinstance(slot, int) or not isinstance(active, bool):
            return _failed_future(TypeError("Invalid participant video slot"))
        with self._lock:
            document_revision = self._document_revision
        return self._request(
            message_type="set_participant_video",
            expected_message_type="ack",
            request_id=request_id,
            sequence=0,
            document_revision=document_revision,
            deadline_ms=deadline_ms,
            payload={"slot": slot, "active": active},
            converter=_ack_from_envelope,
        )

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
        source_id = uuid4().hex
        if not isinstance(path, str) or not path:
            if source_released is not None:
                source_released()
            return source_id, _failed_future(ValueError("Media path is required"))
        if content_media_epoch is not None and (
            isinstance(content_media_epoch, bool)
            or not isinstance(content_media_epoch, int)
            or not 0 <= content_media_epoch < 2**64
        ):
            if source_released is not None:
                source_released()
            return source_id, _failed_future(ValueError("Invalid content media epoch"))
        with self._lock:
            document_revision = self._document_revision
        completion = self._request(
            message_type="open_media",
            expected_message_type="ack",
            request_id=request_id,
            sequence=0,
            document_revision=document_revision,
            deadline_ms=deadline_ms,
            payload={
                "path": path,
                "is_local_file": bool(is_local_file),
                "autoplay": bool(autoplay),
                "volume_percent": int(volume_percent),
                "speed_percent": int(speed_percent),
                "trim_start_ms": int(trim_start_ms),
                "trim_end_ms": int(trim_end_ms),
                "monitor_audio_activity": monitor_audio_activity,
                "slot": normalize_media_slot(int(slot)),
                "content_media_epoch": content_media_epoch,
                "source_id": source_id,
            },
            converter=_ack_from_envelope,
            source_released=source_released,
        )
        return source_id, completion

    def control_media(
        self,
        action: MediaControlAction,
        *,
        position_ms: int = 0,
        slot: int = 0,
        source_id: str | None = None,
        request_id: str,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]:
        if not isinstance(action, MediaControlAction):
            return _failed_future(TypeError("Invalid media control action"))
        payload: dict[str, object] = {
            "action": action.value,
            "position_ms": int(position_ms),
            "slot": normalize_media_slot(int(slot)),
        }
        if source_id is not None:
            if action is not MediaControlAction.CLOSE:
                return _failed_future(ValueError("A media source target is supported only for CLOSE"))
            try:
                payload["source_id"] = require_identity(source_id, "media source id")
            except ValueError as error:
                return _failed_future(error)
        with self._lock:
            document_revision = self._document_revision
        return self._request(
            message_type="control_media",
            expected_message_type="ack",
            request_id=request_id,
            sequence=0,
            document_revision=document_revision,
            deadline_ms=deadline_ms,
            payload=payload,
            converter=_ack_from_envelope,
        )

    def set_media_properties(
        self,
        *,
        volume_percent: int,
        speed_percent: int,
        slot: int = 0,
        request_id: str,
        deadline_ms: int,
    ) -> Future[SceneEngineAck]:
        with self._lock:
            document_revision = self._document_revision
        return self._request(
            message_type="set_media_properties",
            expected_message_type="ack",
            request_id=request_id,
            sequence=0,
            document_revision=document_revision,
            deadline_ms=deadline_ms,
            payload={
                "volume_percent": int(volume_percent),
                "speed_percent": int(speed_percent),
                "slot": normalize_media_slot(int(slot)),
            },
            converter=_ack_from_envelope,
        )

    def set_media_audio_activity(
        self, enabled: bool, *, request_id: str, deadline_ms: int,
    ) -> Future[SceneEngineAck]:
        with self._lock:
            document_revision = self._document_revision
        return self._request(
            message_type="set_media_audio_activity",
            expected_message_type="ack",
            request_id=request_id,
            sequence=0,
            document_revision=document_revision,
            deadline_ms=deadline_ms,
            payload={"enabled": enabled},
            converter=_ack_from_envelope,
        )

    def stop(self) -> None:
        with self._lock:
            supervisor = self._supervisor
            if not self._started and (supervisor is None or not supervisor.is_alive()):
                return
            self._started = False
            self._ready = False
            start_future, self._start_future = self._start_future, None
            pending_requests = tuple(self._pending.values())
            self._pending.clear()
            self._stop_event.set()
            if self._stop_deadline is None:
                self._stop_deadline = time.monotonic() + 3 * self._config.stop_timeout_ms / 1000.0
            join_deadline = self._stop_deadline + _SUPERVISOR_SHUTDOWN_MARGIN_SECONDS
            shutdown_worker = self._begin_process_shutdown(graceful=True)
        error = SceneEngineProcessError("Scene engine stopped")
        for pending in pending_requests:
            if pending.future.set_running_or_notify_cancel():
                pending.future.set_exception(error)
        if start_future is not None and not start_future.done():
            start_future.set_exception(error)
        # A callback can request stop from a thread whose progress is needed
        # for shutdown. In particular, the stdout reader must return to drain.
        if (
            supervisor is None
            or threading.current_thread() in (supervisor, shutdown_worker)
            or getattr(self._stdout_reader_context, "active", False)
        ):
            return
        supervisor.join(timeout=max(0.0, join_deadline - time.monotonic()))
        if supervisor.is_alive():
            log.warning("Scene engine supervisor exceeded its shutdown budget")
        else:
            with self._lock:
                if self._supervisor is supervisor:
                    self._supervisor = None

    def _supervise(self, hello_timeout_ms: int) -> None:
        first_generation = True
        restart_attempt = 0
        while not self._stop_event.is_set():
            generation = uuid4().hex
            with self._lock:
                self._process_generation = generation
                self._generation_failed.clear()
                self._last_control_progress_monotonic = None
                self._last_command_timeout_monotonic = None
                self._heartbeat_request_id = None
            self._publish_health(SceneEngineStatus.STARTING, "engine_starting")
            if self._stop_event.is_set():
                break
            try:
                process = self._launch_process(generation)
            except OSError:
                if self._stop_event.is_set():
                    self._publish_health(SceneEngineStatus.STOPPED, "")
                    return
                if not self._recover_or_fail(first_generation, "engine_launch_failed"):
                    return
                first_generation = False
                restart_attempt += 1
                self._wait_before_restart(restart_attempt)
                continue

            reader = threading.Thread(
                target=self._read_stdout,
                args=(process, generation),
                name=f"solin-scene-engine-reader-{generation[:8]}",
                daemon=True,
            )
            stderr_reader = threading.Thread(
                target=self._drain_stderr,
                args=(process,),
                name=f"solin-scene-engine-stderr-{generation[:8]}",
                daemon=True,
            )
            reader.start()
            stderr_reader.start()

            hello = self._request(
                message_type="hello",
                expected_message_type="hello_ack",
                request_id=uuid4().hex,
                sequence=0,
                document_revision=0,
                deadline_ms=hello_timeout_ms,
                payload={"parent_process_id": os.getpid()},
                converter=_capabilities_from_envelope,
                require_ready=False,
            )
            try:
                capabilities = hello.result(timeout=hello_timeout_ms / 1000.0)
            except (FutureTimeoutError, SceneEngineProcessError, SceneIpcError):
                if self._stop_event.is_set():
                    break
                self._await_process_shutdown(graceful=False)
                self._fail_generation(generation, SceneEngineProtocolError("Handshake failed"))
                if self._stop_event.is_set():
                    break
                if not self._recover_or_fail(first_generation, "engine_handshake_failed"):
                    return
                first_generation = False
                restart_attempt += 1
                self._wait_before_restart(restart_attempt)
                continue

            with self._lock:
                if self._stop_event.is_set():
                    break
                self._ready = True
                self._last_control_progress_monotonic = self._monotonic()
                start_future = self._start_future
                if start_future is not None and not start_future.done():
                    start_future.set_result(capabilities)
            if self._stop_event.is_set():
                break
            self._publish_health(SceneEngineStatus.READY, "")
            first_generation = False
            restart_attempt = 0
            next_heartbeat = self._monotonic()

            while not self._stop_event.wait(_SUPERVISOR_TICK_SECONDS):
                now = self._monotonic()
                self._expire_requests(now)
                if process.poll() is not None or self._generation_failed.is_set():
                    break
                with self._lock:
                    last_progress = self._last_control_progress_monotonic
                    command_deadline = self._command_liveness_deadline()
                    heartbeat_timed_out = (
                        last_progress is None
                        or now - last_progress > self._config.heartbeat_timeout_ms / 1000.0
                    )
                    if heartbeat_timed_out and (command_deadline is None or now > command_deadline):
                        self._generation_failed.set()
                        break
                if command_deadline is None and now >= next_heartbeat:
                    self._send_heartbeat()
                    next_heartbeat = now + self._config.heartbeat_interval_ms / 1000.0

            if self._stop_event.is_set():
                break

            with self._lock:
                self._ready = False
            self._publish_health(SceneEngineStatus.FAILED, "engine_connection_lost")
            self._await_process_shutdown(graceful=False)
            self._fail_generation(
                generation,
                SceneEngineProcessError("Scene engine generation ended"),
            )
            if self._stop_event.is_set():
                break
            if not self._permit_restart():
                self._fail_start(SceneEngineProcessError("Scene engine restart limit reached"))
                return
            restart_attempt += 1
            self._wait_before_restart(restart_attempt)

        self._await_process_shutdown(graceful=True)
        self._publish_health(SceneEngineStatus.STOPPED, "")

    def _launch_process(self, generation: str) -> subprocess.Popen[bytes]:
        command = [str(self._config.executable), *self._config.arguments]
        environment = os.environ.copy()
        environment["SOLIN_MEDIA_ENGINE_PROCESS_GENERATION"] = generation
        environment["SOLIN_MEDIA_ENGINE_PARENT_PROCESS_ID"] = str(os.getpid())
        creation_flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        process = subprocess.Popen(  # noqa: S603 - executable is application configuration
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            close_fds=True,
            creationflags=creation_flags,
            env=environment,
        )
        if process.stdin is None or process.stdout is None or process.stderr is None:
            process.kill()
            raise OSError("Scene engine pipes are unavailable")
        with self._lock:
            self._process = process
            self._shutdown_worker = None
        return process

    def _read_stdout(self, process: subprocess.Popen[bytes], generation: str) -> None:
        self._stdout_reader_context.active = True
        stream = cast(BinaryIO, process.stdout)
        try:
            with stream:
                while not self._stop_event.is_set() and self._current_process() is process:
                    try:
                        envelope = read_envelope(stream)
                        if envelope is None:
                            return
                        self._receive(envelope, generation)
                    except (SceneIpcError, ValueError) as exc:
                        with self._lock:
                            if self._stop_event.is_set() or self._process is not process:
                                break
                            self._protocol_error_count += 1
                        _log_protocol_error(exc, stage="read_or_event")
                        return
                # Shutdown can still produce output. Keep the pipe open until
                # EOF without dispatching it or retiring leases ahead of exit.
                while stream.read(64 * 1024):
                    pass
        except OSError:
            pass
        finally:
            self._mark_generation_failed(generation)

    @staticmethod
    def _drain_stderr(process: subprocess.Popen[bytes]) -> None:
        stream = cast(BinaryIO, process.stderr)
        try:
            with stream:
                while raw_line := stream.readline(8192):
                    message = raw_line.decode("utf-8", errors="replace").strip()
                    if message:
                        log.warning("Native scene engine: %s", redact_secrets(message))
        except OSError:
            pass

    def _receive(self, envelope: SceneIpcEnvelope, generation: str) -> None:
        with self._lock:
            if (
                self._stop_event.is_set()
                or generation != self._process_generation
                or envelope.session_id != self._session_id
                or envelope.process_generation != generation
            ):
                return
            process = self._process
            media_source = self._media_sources.get(envelope.request_id)
            if envelope.message_type in {
                "source_health",
                "output_health",
                "frame_egress_ready",
                "program_recording_state",
                "meeting_output_state",
                "media_playback_state",
                "media_preview_unavailable",
                "media_presentation_ready",
                "media_track_selected",
                "window_target_lost",
            }:
                pending = None
            else:
                pending = self._pending.get(envelope.request_id)
                if pending is not None:
                    # A previous request on this pipe can use the same ID and
                    # sequence. It cannot consume a newer media OPEN.
                    if pending.is_media_open and not pending.matches(envelope):
                        return
                    # Only correlated replies from the ordered control loop
                    # prove progress. Frame events and worker replies can
                    # continue while that loop is stalled.
                    if not pending.is_background and pending.accepts(envelope):
                        self._last_control_progress_monotonic = self._monotonic()
                    del self._pending[envelope.request_id]
        if envelope.message_type == "source_health":
            self._emit_event(_source_health_from_envelope(envelope))
            return
        if envelope.message_type == "output_health":
            self._emit_event(_output_health_from_envelope(envelope))
            return
        if envelope.message_type == "frame_egress_ready":
            self._emit_event(_frame_egress_ready_from_envelope(envelope))
            return
        if envelope.message_type == "program_recording_state":
            self._emit_event(_program_recording_event_from_envelope(envelope))
            return
        if envelope.message_type == "meeting_output_state":
            self._emit_event(_meeting_output_event_from_envelope(envelope))
            return
        if envelope.message_type == "meeting_audio_levels":
            self._emit_event(_meeting_audio_levels_from_envelope(envelope))
            return
        if envelope.message_type == "media_playback_state":
            event = _media_playback_event_from_envelope(envelope)
            # A request ID can be reused once its decoder retires. Match the
            # opening itself before releasing a lease on a later decoder.
            if (
                event.state.source_released
                and media_source is not None
                and media_source.process is process
                and event.state.source_id == media_source.source_id
                and event.state.slot == media_source.slot
            ):
                self._release_media_source(envelope.request_id, media_source)
            self._emit_event(event)
            return
        if envelope.message_type == "media_preview_unavailable":
            require_payload_fields(envelope.payload, frozenset(), message_type="Media preview unavailable")
            self._emit_event(MediaPreviewUnavailableEvent(
                envelope.session_id, envelope.process_generation, envelope.sequence,
            ))
            return
        if envelope.message_type in {"media_track_selected", "media_presentation_ready"}:
            self._emit_event(_media_presentation_event_from_envelope(envelope))
            return
        if envelope.message_type == "window_target_lost":
            payload = require_payload_fields(
                envelope.payload, frozenset({"target_id", "surface_endpoint"}), message_type="Window target lost",
            )
            self._emit_event(WindowTargetLostEvent(
                envelope.session_id, envelope.process_generation,
                _window_target_id_from_payload(payload["target_id"]),
                require_text(payload["surface_endpoint"], "window surface endpoint", maximum=120),
                envelope.sequence,
            ))
            return
        if pending is not None and pending.future.done():
            pending = None
        open_response_source = media_source if (
            media_source is not None
            and media_source.process is process
            and envelope.message_type in {"ack", "error"}
            and media_source.identity.matches(envelope)
        ) else None
        if pending is None and open_response_source is None:
            return
        try:
            if pending is not None:
                self._record_request_latency(pending)
                self._validate_response(envelope, pending)
            if envelope.message_type == "error":
                rejection = _command_error_from_envelope(envelope)
                # This error is sent before dispatch, so no decoder can hold the file.
                if open_response_source is not None and rejection.error_code == "deadline_exceeded":
                    self._release_media_source(envelope.request_id, open_response_source)
                if pending is not None and pending.future.set_running_or_notify_cancel():
                    with self._lock:
                        self._rejected_count += 1
                    pending.future.set_exception(rejection)
                return
            if open_response_source is not None:
                ack = _ack_from_envelope(envelope)
                # Only these OPEN replies prove a decoder was never acquired.
                # Keep waiting for native retirement on other failures, even
                # when the caller's future has already expired.
                if not ack.applied and ack.error_code in {"invalid_path", "runtime_unavailable"}:
                    self._release_media_source(envelope.request_id, open_response_source)
                result = ack
            else:
                assert pending is not None
                result = pending.converter(envelope)
        except (SceneIpcError, ValueError) as exc:
            if pending is None:
                return
            with self._lock:
                self._protocol_error_count += 1
            _log_protocol_error(
                exc,
                stage="response",
                message_type=envelope.message_type,
                expected_message_type=pending.expected_message_type,
            )
            error = SceneEngineProtocolError("Invalid engine response")
            error.__cause__ = exc
            if pending.future.set_running_or_notify_cancel():
                pending.future.set_exception(error)
            self._mark_generation_failed(generation)
            return
        # Delivery and cancellation compete independently of source retirement.
        if pending is not None and pending.future.set_running_or_notify_cancel():
            pending.future.set_result(result)

    @staticmethod
    def _validate_response(envelope: SceneIpcEnvelope, pending: _PendingRequest) -> None:
        if not pending.accepts(envelope):
            raise SceneIpcMessageError("Scene IPC response does not match its request")

    def _request(
        self,
        *,
        message_type: str,
        expected_message_type: str,
        request_id: str,
        sequence: int,
        document_revision: int,
        deadline_ms: int,
        payload: dict[str, object],
        converter: Callable[[SceneIpcEnvelope], _T],
        require_ready: bool = True,
        is_liveness_probe: bool = False,
        source_released: Callable[[], None] | None = None,
    ) -> Future[_T]:
        try:
            _validate_identity(request_id, "request id")
            _validate_non_negative_int(sequence, "sequence")
            _validate_non_negative_int(document_revision, "document revision")
            _validate_deadline(deadline_ms)
        except (TypeError, ValueError) as exc:
            if source_released is not None:
                source_released()
            return _failed_future(exc)
        with self._lock:
            if not self._started or (require_ready and not self._ready):
                if source_released is not None:
                    source_released()
                return _failed_future(SceneEngineNotReadyError("Scene engine is not ready"))
            if request_id in self._pending or request_id in self._media_sources:
                if source_released is not None:
                    source_released()
                return _failed_future(SceneEngineProcessError("Duplicate scene engine request id"))
            process = self._process
            if source_released is not None and process is None:
                source_released()
                return _failed_future(SceneEngineNotReadyError("Scene engine is not ready"))
            generation = self._process_generation
            session_id = self._session_id
            started_monotonic = self._monotonic()
            deadline_monotonic_ms = int(started_monotonic * 1000) + deadline_ms
            try:
                envelope = SceneIpcEnvelope(
                    message_type=message_type,
                    request_id=request_id,
                    session_id=session_id,
                    process_generation=generation,
                    sequence=sequence,
                    document_revision=document_revision,
                    deadline_monotonic_ms=deadline_monotonic_ms,
                    payload=payload,
                )
            except SceneIpcError as exc:
                if source_released is not None:
                    source_released()
                return _failed_future(exc)
            result: Future[object] = Future()
            is_media_open = message_type == "open_media"
            if is_media_open and process is not None:
                # Reserve the request ID for response correlation until the
                # opening retires or its process exits.
                self._media_sources[request_id] = _MediaSource(
                    process,
                    _RequestIdentity(session_id, generation, sequence, document_revision, deadline_monotonic_ms),
                    cast(str, payload["source_id"]),
                    cast(int, payload["slot"]),
                    source_released,
                )
            pending = _PendingRequest(
                expected_message_type=expected_message_type,
                session_id=session_id,
                process_generation=generation,
                sequence=sequence,
                document_revision=document_revision,
                deadline_monotonic_ms=deadline_monotonic_ms,
                started_monotonic=started_monotonic,
                is_liveness_probe=is_liveness_probe,
                converter=cast(Callable[[SceneIpcEnvelope], object], converter),
                future=result,
                is_background=message_type in {
                    "list_local_cameras", "query_local_camera_modes", "set_idle_screen",
                },
                is_media_open=is_media_open,
            )
            self._pending[request_id] = pending
            self._request_count += 1
        try:
            self._write(envelope, process)
        except (OSError, SceneIpcError):
            with self._lock:
                still_pending = self._pending.get(request_id) is pending
                if still_pending:
                    del self._pending[request_id]
            self._mark_generation_failed(generation)
            if still_pending and result.set_running_or_notify_cancel():
                result.set_exception(SceneEngineProcessError("Scene engine command write failed"))
        return cast(Future[_T], result)

    def _notify(self, *, message_type: str, payload: dict[str, object]) -> None:
        with self._lock:
            if not self._started or not self._ready:
                return
            process = self._process
            envelope = SceneIpcEnvelope(
                message_type=message_type,
                request_id=uuid4().hex,
                session_id=self._session_id,
                process_generation=self._process_generation,
                sequence=0,
                document_revision=0,
                deadline_monotonic_ms=int(self._monotonic() * 1000) + 1000,
                payload=payload,
            )
        try:
            self._write(envelope, process)
        except (OSError, SceneIpcError):
            self._mark_generation_failed(envelope.process_generation)

    def _write(self, envelope: SceneIpcEnvelope, process: subprocess.Popen[bytes] | None) -> None:
        with self._write_lock:
            with self._lock:
                if self._stop_event.is_set():
                    raise OSError("Scene engine is stopping")
                if (
                    process is not self._process
                    or envelope.process_generation != self._process_generation
                    or envelope.session_id != self._session_id
                ):
                    raise OSError("Scene engine command belongs to a previous process")
            stream = None if process is None else process.stdin
            if stream is None:
                raise OSError("Scene engine stdin is unavailable")
            write_envelope(cast(BinaryIO, stream), envelope)

    def _mark_generation_failed(self, generation: str) -> None:
        with self._lock:
            if generation == self._process_generation and not self._stop_event.is_set():
                self._generation_failed.set()

    def _send_heartbeat(self) -> None:
        with self._lock:
            if self._heartbeat_request_id is not None:
                return
            request_id = f"heartbeat-{uuid4().hex}"
            self._heartbeat_request_id = request_id
            generation = self._process_generation
        future = self._request(
            message_type="ping",
            expected_message_type="heartbeat",
            request_id=request_id,
            sequence=0,
            document_revision=0,
            deadline_ms=self._config.heartbeat_timeout_ms,
            payload={},
            converter=_heartbeat_from_envelope,
            is_liveness_probe=True,
        )

        def completed(result: Future[int]) -> None:
            with self._lock:
                if self._heartbeat_request_id == request_id:
                    self._heartbeat_request_id = None
            try:
                result.result()
            except (SceneEngineProcessError, SceneIpcError):
                command_deadline = self._command_liveness_deadline()
                if command_deadline is None or self._monotonic() > command_deadline:
                    self._mark_generation_failed(generation)

        future.add_done_callback(completed)

    def _expire_requests(self, now: float) -> None:
        now_ms = int(now * 1000)
        with self._lock:
            expired = [
                request_id
                for request_id, pending in self._pending.items()
                if now_ms > pending.deadline_monotonic_ms
            ]
            pending_requests = [self._pending.pop(request_id) for request_id in expired]
            if any(
                not pending.is_liveness_probe and not pending.is_background
                for pending in pending_requests
            ):
                self._last_command_timeout_monotonic = now
        for pending in pending_requests:
            if pending.future.set_running_or_notify_cancel():
                with self._lock:
                    self._timeout_count += 1
                pending.future.set_exception(
                    SceneEngineRequestTimeoutError("Scene engine request timed out")
                )

    def _command_liveness_deadline(self) -> float | None:
        """Let the oldest ordered command deadline stand in for a heartbeat."""

        with self._lock:
            if (
                self._last_command_timeout_monotonic is not None
                and (
                    self._last_control_progress_monotonic is None
                    or self._last_control_progress_monotonic
                    <= self._last_command_timeout_monotonic
                )
            ):
                return None
            pending_commands = (
                pending
                for pending in self._pending.values()
                if (
                    pending.process_generation == self._process_generation
                    and not pending.is_liveness_probe
                    and not pending.is_background
                )
            )
            oldest = min(
                pending_commands,
                key=lambda pending: pending.started_monotonic,
                default=None,
            )
        if oldest is None:
            return None
        return oldest.deadline_monotonic_ms / 1000.0

    def _recover_or_fail(self, initial: bool, message: str) -> bool:
        self._publish_health(SceneEngineStatus.FAILED, message)
        if not self._permit_restart():
            self._fail_start(SceneEngineProcessError("Scene engine could not start"))
            return False
        if initial and self._config.maximum_restarts == 0:
            self._fail_start(SceneEngineProcessError("Scene engine could not start"))
            return False
        return True

    def _record_request_latency(self, pending: _PendingRequest) -> None:
        latency_ms = max(0.0, (self._monotonic() - pending.started_monotonic) * 1000.0)
        with self._lock:
            self._latency_samples_ms.append(latency_ms)

    def _permit_restart(self) -> bool:
        now = self._monotonic()
        cutoff = now - float(self._config.restart_window_seconds)
        while self._restart_times and self._restart_times[0] < cutoff:
            self._restart_times.popleft()
        if len(self._restart_times) >= self._config.maximum_restarts:
            return False
        self._restart_times.append(now)
        self._restart_count += 1
        return True

    def _wait_before_restart(self, attempt: int) -> None:
        base_ms = min(
            self._config.restart_initial_delay_ms * 2 ** max(0, attempt - 1),
            self._config.restart_maximum_delay_ms,
        )
        spread = base_ms * float(self._config.restart_jitter_ratio)
        delay_ms = self._random_uniform(base_ms - spread, base_ms + spread)
        self._stop_event.wait(max(0.0, delay_ms / 1000.0))

    def _begin_process_shutdown(self, *, graceful: bool) -> threading.Thread | None:
        with self._lock:
            process = self._process
            if self._shutdown_worker is None and process is not None:
                timeout = self._config.stop_timeout_ms / 1000.0
                deadline = time.monotonic() + (3 if graceful else 2) * timeout
                if self._stop_deadline is not None:
                    deadline = min(deadline, self._stop_deadline)
                worker = threading.Thread(
                    target=self._shutdown_process,
                    args=(process, graceful, deadline),
                    name=f"solin-scene-engine-shutdown-{process.pid}",
                    daemon=True,
                )
                self._shutdown_worker = worker
                worker.start()
            return self._shutdown_worker

    def _await_process_shutdown(self, *, graceful: bool) -> None:
        worker = self._begin_process_shutdown(graceful=graceful)
        if worker is not None:
            worker.join()

    def _shutdown_process(self, process: subprocess.Popen[bytes], graceful: bool, deadline: float) -> None:
        # A single worker owns EOF, escalation and retirement for this child,
        # even if stop races with the supervisor's recovery path.
        try:
            if graceful:
                self._stop_process_gracefully(process, deadline)
            self._terminate_process(process, deadline)
        finally:
            self._retire_process(process)

    def _terminate_process(self, process: subprocess.Popen[bytes], deadline: float) -> None:
        timeout = self._config.stop_timeout_ms / 1000.0
        for signal in (process.terminate, process.kill):
            if process.poll() is not None:
                break
            try:
                signal()
                process.wait(timeout=max(0.0, min(timeout, deadline - time.monotonic())))
            except subprocess.TimeoutExpired:
                continue
            except OSError:
                log.warning("Could not stop scene engine process %d", process.pid, exc_info=True)
            else:
                break

    def _stop_process_gracefully(self, process: subprocess.Popen[bytes], deadline: float) -> None:
        if process.poll() is None:
            timeout = self._config.stop_timeout_ms / 1000.0
            now = time.monotonic()
            grace_deadline = min(deadline, now + timeout)
            # The sidecar exits its IPC loop on EOF. Share the grace period
            # between finishing any in-flight write and waiting for teardown.
            if self._close_process_input(process, timeout=max(0.0, grace_deadline - now)):
                try:
                    process.wait(timeout=max(0.0, grace_deadline - time.monotonic()))
                except subprocess.TimeoutExpired:
                    pass
                except OSError:
                    log.warning("Could not wait for scene engine process %d", process.pid, exc_info=True)

    def _retire_process(self, process: subprocess.Popen[bytes]) -> None:
        with self._lock:
            self._process = None
        if process.poll() is not None:
            self._finish_process_retirement(process)
            return

        # The child can still be alive after the final timed wait. Keep its
        # leases until confirmed exit while allowing stop or restart to finish.
        log.warning("Scene engine process %d exceeded its shutdown deadline", process.pid)
        threading.Thread(
            target=self._finish_process_retirement,
            args=(process,),
            name=f"solin-scene-engine-reaper-{process.pid}",
            daemon=True,
        ).start()

    def _finish_process_retirement(self, process: subprocess.Popen[bytes]) -> None:
        process.wait()
        with self._lock:
            sources = [
                (request_id, source) for request_id, source in self._media_sources.items()
                if source.process is process
            ]
        for request_id, source in sources:
            self._release_media_source(request_id, source)
        self._close_process_input(process)

    def _close_process_input(self, process: subprocess.Popen[bytes], *, timeout: float = -1) -> bool:
        stream = process.stdin
        if stream is None or stream.closed:
            return True
        if not self._write_lock.acquire(timeout=timeout):
            return False
        try:
            stream.close()
        except OSError:
            log.warning("Could not close scene engine stdin", exc_info=True)
        finally:
            self._write_lock.release()
        return True

    def _release_media_source(self, request_id: str, source: _MediaSource) -> None:
        with self._lock:
            if self._media_sources.get(request_id) is not source:
                return
            release = self._media_sources.pop(request_id).release
        if release is None:
            return
        try:
            release()
        except Exception:  # noqa: BLE001 - consumers cannot own the sidecar lifecycle
            log.warning("Could not release a media source lease", exc_info=True)

    def _fail_generation(self, generation: str, error: BaseException) -> None:
        with self._lock:
            request_ids = [
                request_id
                for request_id, pending in self._pending.items()
                if pending.process_generation == generation
            ]
            pending_requests = [self._pending.pop(request_id) for request_id in request_ids]
        for pending in pending_requests:
            if pending.future.set_running_or_notify_cancel():
                pending.future.set_exception(error)

    def _fail_start(self, error: BaseException) -> None:
        with self._lock:
            self._ready = False
            start_future = self._start_future
            self._started = False
        if start_future is not None and not start_future.done():
            start_future.set_exception(error)

    def _publish_health(self, status: SceneEngineStatus, message: str) -> None:
        with self._lock:
            process = self._process
            health = SceneEngineHealth(
                status=status,
                session_id=self._session_id,
                process_generation=self._process_generation,
                process_id=None if process is None else process.pid,
                last_heartbeat_monotonic=self._last_control_progress_monotonic,
                restart_count=self._restart_count,
                message=message,
            )
            self._health = health
        self._emit_event(EngineHealthEvent(health))

    def _emit_event(self, event: SceneEngineEvent) -> None:
        with self._lock:
            listeners = tuple(self._listeners)
        for listener in listeners:
            try:
                listener(event)
            except Exception:  # noqa: BLE001 - observers cannot own engine lifecycle
                continue

    def _current_process(self) -> subprocess.Popen[bytes] | None:
        with self._lock:
            return self._process


def _capabilities_from_envelope(envelope: SceneIpcEnvelope) -> SceneEngineCapabilities:
    payload = require_payload_fields(
        envelope.payload,
        _HELLO_FIELDS,
        message_type="hello acknowledgement",
    )
    return SceneEngineCapabilities(
        protocol_version=PROTOCOL_VERSION,
        process_generation=envelope.process_generation,
        local_cameras=require_bool(payload["local_cameras"], "local camera capability"),
        rtsp_cameras=require_bool(payload["rtsp_cameras"], "RTSP camera capability"),
        hardware_compositing=require_bool(
            payload["hardware_compositing"],
            "hardware composition capability",
        ),
        virtual_camera=require_bool(payload["virtual_camera"], "virtual camera capability"),
        program_recording=require_bool(
            payload["program_recording"],
            "Program recording capability",
        ),
        audio_input_capture=require_bool(
            payload["audio_input_capture"],
            "audio input capture capability",
        ),
        system_audio_capture=require_bool(
            payload["system_audio_capture"],
            "system audio capture capability",
        ),
    )


def _window_target_id_from_payload(value: object) -> str:
    try:
        return require_window_target_id(value)
    except ValueError as exc:
        raise SceneIpcMessageError(str(exc)) from exc


def _ack_from_envelope(envelope: SceneIpcEnvelope) -> SceneEngineAck:
    fields = _ACK_FIELDS | ({"failed_target_ids", "unbound_target_ids"} & envelope.payload.keys())
    payload = require_payload_fields(envelope.payload, fields, message_type="acknowledgement")

    def target_ids(field: str) -> tuple[str, ...]:
        values = payload.get(field, [])
        if not isinstance(values, list) or len(values) > MAXIMUM_OUTPUT_WINDOW_TARGETS:
            raise SceneIpcMessageError("Invalid window target failures")
        return tuple(_window_target_id_from_payload(value) for value in values)

    return SceneEngineAck(
        request_id=envelope.request_id,
        session_id=envelope.session_id,
        process_generation=envelope.process_generation,
        sequence=envelope.sequence,
        document_revision=envelope.document_revision,
        applied=require_bool(payload["applied"], "acknowledgement applied state"),
        error_code=require_text(payload["error_code"], "acknowledgement error code", maximum=128),
        error_message=require_text(
            payload["error_message"],
            "acknowledgement error message",
        ),
        failed_target_ids=target_ids("failed_target_ids"),
        unbound_target_ids=target_ids("unbound_target_ids"),
    )


def _editor_source_preview_from_envelope(envelope: SceneIpcEnvelope) -> SceneSourcePreview:
    payload = require_payload_fields(
        envelope.payload,
        frozenset({"width", "height", "error_code"}),
        message_type="editor source preview",
    )
    return SceneSourcePreview(
        width=require_non_negative_int(payload["width"], "source preview width"),
        height=require_non_negative_int(payload["height"], "source preview height"),
        error_code=require_text(payload["error_code"], "source preview error code", maximum=128),
    )


def _command_error_from_envelope(envelope: SceneIpcEnvelope) -> SceneEngineCommandRejectedError:
    payload = require_payload_fields(
        envelope.payload,
        _ERROR_FIELDS,
        message_type="command error",
    )
    error_code = require_text(payload["error_code"], "command error code", maximum=128)
    require_text(payload["error_message"], "command error message")
    if not error_code:
        raise SceneIpcMessageError("Command error requires an error code")
    return SceneEngineCommandRejectedError(error_code)


def _preparation_from_envelope(envelope: SceneIpcEnvelope) -> ScenePreparation:
    payload = require_payload_fields(
        envelope.payload,
        _PREPARATION_FIELDS,
        message_type="scene preparation",
    )
    try:
        bus_id = BusId(require_text(payload["bus_id"], "preparation bus", maximum=64))
    except ValueError as exc:
        raise SceneIpcMessageError("Invalid preparation bus") from exc
    raw_transition = payload["transition"]
    if not isinstance(raw_transition, dict):
        raise SceneIpcMessageError("Prepared transition must be an object")
    transition_record = require_payload_fields(
        raw_transition,
        _TRANSITION_FIELDS,
        message_type="prepared transition",
    )
    try:
        transition = TransitionSpec(
            kind=TransitionKind(
                require_text(
                    transition_record["kind"],
                    "prepared transition kind",
                    maximum=64,
                )
            ),
            duration_ms=require_non_negative_int(
                transition_record["duration_ms"],
                "prepared transition duration",
            ),
        )
    except (TypeError, ValueError) as exc:
        raise SceneIpcMessageError("Invalid prepared transition") from exc
    return ScenePreparation(
        request_id=envelope.request_id,
        session_id=envelope.session_id,
        process_generation=envelope.process_generation,
        sequence=envelope.sequence,
        document_revision=envelope.document_revision,
        bus_id=bus_id,
        scene_id=require_text(payload["scene_id"], "preparation scene id", maximum=256),
        preparation_token=require_text(
            payload["preparation_token"],
            "preparation token",
            maximum=256,
        ),
        transition=transition,
        fallback_applied=require_bool(
            payload["fallback_applied"],
            "transition fallback state",
        ),
        fallback_reason=require_text(
            payload["fallback_reason"],
            "transition fallback reason",
            maximum=256,
        ),
    )


def _heartbeat_from_envelope(envelope: SceneIpcEnvelope) -> int:
    payload = require_payload_fields(
        envelope.payload,
        _HEARTBEAT_FIELDS,
        message_type="heartbeat",
    )
    return require_non_negative_int(payload["monotonic_ms"], "heartbeat timestamp")


def _output_health_from_envelope(envelope: SceneIpcEnvelope) -> OutputHealthEvent:
    payload = require_payload_fields(
        envelope.payload,
        frozenset({"bus_id", "status", "error_code", "generation"}),
        message_type="output health",
    )
    try:
        return OutputHealthEvent(
            bus_id=BusId(payload["bus_id"]),
            state=OutputHealth.from_record({key: payload[key] for key in (
                "status", "error_code", "generation",
            )}),
            session_id=envelope.session_id,
            process_generation=envelope.process_generation,
            sequence=envelope.sequence,
        )
    except (TypeError, ValueError) as exc:
        raise SceneIpcMessageError("Invalid output health event") from exc


def _source_health_from_envelope(envelope: SceneIpcEnvelope) -> SourceHealthEvent:
    payload = require_payload_fields(
        envelope.payload,
        _SOURCE_HEALTH_FIELDS,
        message_type="source health",
    )
    try:
        status = SourceHealthStatus(
            require_text(payload["status"], "source health status", maximum=64)
        )
    except ValueError as exc:
        raise SceneIpcMessageError("Invalid source health status") from exc
    return SourceHealthEvent(
        source_id=require_text(payload["source_id"], "source health id", maximum=256),
        status=status,
        error_code=require_text(payload["error_code"], "source error code", maximum=128),
        message=require_text(payload["message"], "source health message"),
        configuration_id=require_text(payload["configuration_id"], "source health configuration id", maximum=64),
        document_revision=envelope.document_revision,
    )


def _frame_egress_ready_from_envelope(envelope: SceneIpcEnvelope) -> FrameEgressReadyEvent:
    payload = require_payload_fields(
        envelope.payload,
        _FRAME_EGRESS_READY_FIELDS,
        message_type="frame egress ready",
    )
    return FrameEgressReadyEvent(
        channel_id=require_text(payload["channel_id"], "frame egress channel id", maximum=256),
        generation=require_non_negative_int(payload["generation"], "frame egress generation"),
        handle_token=require_text(
            payload["handle_token"], "frame egress handle token", maximum=256
        ),
    )


def _local_camera_discovery_from_envelope(
    envelope: SceneIpcEnvelope,
) -> LocalCameraDiscovery:
    generation: int | None = None
    device_index: int | None = None
    format_index: int | None = None
    raw_format: object = None
    try:
        payload = require_payload_fields(
            envelope.payload,
            _LOCAL_CAMERA_LIST_FIELDS,
            message_type="local camera list",
        )
        generation = require_non_negative_int(
            payload["generation"], "local camera discovery generation"
        )
        raw_devices = payload["devices"]
        if not isinstance(raw_devices, list) or len(raw_devices) > MAXIMUM_LOCAL_CAMERA_DEVICES:
            raise SceneIpcMessageError("Invalid local camera device list")
        devices: list[LocalCameraDevice] = []
        for current_device_index, raw_device in enumerate(raw_devices):
            device_index = current_device_index
            format_index = None
            raw_format = None
            device = require_payload_fields(
                raw_device,
                _LOCAL_CAMERA_FIELDS,
                message_type="local camera",
            )
            raw_formats = device["formats"]
            if not isinstance(raw_formats, list) or len(raw_formats) > MAXIMUM_LOCAL_CAMERA_CAPABILITIES:
                raise SceneIpcMessageError("Invalid local camera format list")
            formats: list[LocalVideoFormat] = []
            for current_format_index, raw_format in enumerate(raw_formats):
                format_index = current_format_index
                video_format = require_payload_fields(
                    raw_format,
                    _LOCAL_VIDEO_FORMAT_FIELDS,
                    message_type="local video format",
                )
                try:
                    media_type = CameraMediaType(
                        require_text(
                            video_format["media_type"], "local video media type", maximum=80
                        )
                    )
                except ValueError as exc:
                    raise SceneIpcMessageError("Invalid local video media type") from exc
                formats.append(
                    LocalVideoFormat(
                        media_type=media_type,
                        pixel_format=require_text(
                            video_format["pixel_format"],
                            "local video pixel format",
                            maximum=80,
                        ),
                        native_format=require_text(video_format["native_format"], "native camera format", maximum=4096),
                        width=require_non_negative_int(video_format["width"], "local video width"),
                        height=require_non_negative_int(
                            video_format["height"], "local video height"
                        ),
                        fps_numerator=require_non_negative_int(
                            video_format["fps_numerator"],
                            "local video FPS numerator",
                        ),
                        fps_denominator=require_non_negative_int(
                            video_format["fps_denominator"],
                            "local video FPS denominator",
                        ),
                    )
                )
            format_index = None
            raw_format = None
            devices.append(
                LocalCameraDevice(
                    device_id=require_text(
                        device["device_id"],
                        "local camera device id",
                        maximum=1024,
                    ),
                    display_name=require_text(
                        device["display_name"],
                        "local camera display name",
                        maximum=512,
                    ),
                    software_device=require_bool(
                        device["software_device"],
                        "local camera software-device flag",
                    ),
                    formats=tuple(formats),
                    probe=_local_camera_probe(device["probe"]),
                    resolution_ranges=_local_resolution_ranges(device["resolution_ranges"]),
                    frame_rate_ranges=_local_frame_rate_ranges(device["frame_rate_ranges"]),
                )
            )
        device_index = None
        return LocalCameraDiscovery(
            supported=require_bool(payload["supported"], "local camera discovery support"),
            ready=require_bool(payload["ready"], "local camera discovery readiness"),
            generation=generation,
            devices=tuple(devices),
            error_code=require_text(
                payload["error_code"],
                "local camera discovery error code",
                maximum=128,
            ),
        )
    except (SceneIpcError, ValueError) as exc:
        raise _CameraDiscoveryValidationError(
            exc,
            generation=generation,
            device_index=device_index,
            format_index=format_index,
            raw_format=raw_format,
        ) from exc


def _local_camera_modes_from_envelope(
    envelope: SceneIpcEnvelope, query: LocalCameraModeQuery,
) -> LocalCameraDiscovery:
    discovery = _local_camera_discovery_from_envelope(envelope)
    if not discovery.devices:
        if not discovery.error_code:
            raise SceneIpcMessageError("Camera mode query returned no result or failure")
        return discovery
    if len(discovery.devices) != 1:
        raise SceneIpcMessageError("Camera mode query returned multiple devices")
    device = discovery.devices[0]
    if device.device_id != query.device_id or device.resolution_ranges:
        raise SceneIpcMessageError("Camera mode query returned mismatching device capabilities")
    if any((mode.width, mode.height) != (query.width, query.height)
           for mode in (*device.formats, *device.frame_rate_ranges)):
        raise SceneIpcMessageError("Camera mode query returned mismatching resolution")
    return discovery


def _local_resolution_ranges(raw: object) -> tuple[LocalVideoResolutionRange, ...]:
    if not isinstance(raw, list) or len(raw) > MAXIMUM_LOCAL_CAMERA_CAPABILITIES:
        raise SceneIpcMessageError("Invalid local camera resolution ranges")
    fields = frozenset({"media_type", "pixel_format", "min_width", "max_width", "step_width",
                        "min_height", "max_height", "step_height"})
    result = []
    for entry in raw:
        item = require_payload_fields(entry, fields, message_type="camera resolution range")
        result.append(LocalVideoResolutionRange(
            CameraMediaType(require_text(item["media_type"], "range media type", maximum=80)),
            require_text(item["pixel_format"], "range pixel format", maximum=80),
            *(require_non_negative_int(item[key], key) for key in (
                "min_width", "max_width", "step_width", "min_height", "max_height", "step_height")),
        ))
    return tuple(result)


def _local_frame_interval(raw: object) -> LocalVideoFrameInterval:
    item = require_payload_fields(
        raw, frozenset({"numerator", "denominator"}), message_type="camera frame interval",
    )
    return LocalVideoFrameInterval(
        require_non_negative_int(item["numerator"], "frame interval numerator"),
        require_non_negative_int(item["denominator"], "frame interval denominator"),
    )


def _local_frame_rate_ranges(raw: object) -> tuple[LocalVideoFrameRateRange, ...]:
    if not isinstance(raw, list) or len(raw) > MAXIMUM_LOCAL_CAMERA_CAPABILITIES:
        raise SceneIpcMessageError("Invalid local camera frame rate ranges")
    fields = frozenset({"media_type", "pixel_format", "width", "height", "min_interval",
                        "max_interval", "step_interval", "native_format"})
    result = []
    for entry in raw:
        item = require_payload_fields(entry, fields, message_type="camera frame rate range")
        result.append(LocalVideoFrameRateRange(
            CameraMediaType(require_text(item["media_type"], "range media type", maximum=80)),
            require_text(item["pixel_format"], "range pixel format", maximum=80),
            require_non_negative_int(item["width"], "range width"),
            require_non_negative_int(item["height"], "range height"),
            _local_frame_interval(item["min_interval"]), _local_frame_interval(item["max_interval"]),
            None if item["step_interval"] is None else _local_frame_interval(item["step_interval"]),
            require_text(item["native_format"], "native camera format", maximum=4096),
        ))
    return tuple(result)


def _local_camera_probe(raw_probe: object) -> LocalCameraProbe:
    probe = require_payload_fields(
        raw_probe,
        _LOCAL_CAMERA_PROBE_FIELDS,
        message_type="local camera probe",
    )
    try:
        status = LocalCameraProbeStatus(
            require_text(probe["status"], "local camera probe status", maximum=64)
        )
    except ValueError as exc:
        raise SceneIpcMessageError("Invalid local camera probe status") from exc
    return LocalCameraProbe(
        status=status,
        backend=require_text(probe["backend"], "local camera probe backend", maximum=256),
        failure_stage=require_text(
            probe["failure_stage"],
            "local camera probe failure stage",
            maximum=128,
        ),
        error_code=require_text(
            probe["error_code"],
            "local camera probe error code",
            maximum=128,
        ),
        native_error_code=require_text(
            probe["native_error_code"],
            "local camera probe native error code",
            maximum=128,
        ),
    )


def _audio_device_discovery_from_envelope(
    envelope: SceneIpcEnvelope,
) -> AudioDeviceDiscovery:
    payload = require_payload_fields(
        envelope.payload,
        _AUDIO_DEVICE_LIST_FIELDS,
        message_type="audio device list",
    )
    raw_devices = payload["devices"]
    if not isinstance(raw_devices, list) or len(raw_devices) > MAXIMUM_AUDIO_DEVICES:
        raise SceneIpcMessageError("Invalid audio device list")
    devices: list[AudioDevice] = []
    for raw_device in raw_devices:
        device = require_payload_fields(
            raw_device,
            _AUDIO_DEVICE_FIELDS,
            message_type="audio device",
        )
        try:
            direction = AudioDeviceDirection(
                require_text(device["direction"], "audio device direction", maximum=64)
            )
        except ValueError as exc:
            raise SceneIpcMessageError("Invalid audio device direction") from exc
        devices.append(
            AudioDevice(
                device_id=require_text(
                    device["device_id"],
                    "audio device id",
                    maximum=MAXIMUM_AUDIO_DEVICE_ID_LENGTH,
                ),
                display_name=require_text(
                    device["display_name"],
                    "audio device display name",
                    maximum=MAXIMUM_AUDIO_DEVICE_NAME_LENGTH,
                ),
                direction=direction,
                is_default=require_bool(
                    device["is_default"],
                    "audio device default state",
                ),
            )
        )
    return AudioDeviceDiscovery(
        supported=require_bool(payload["supported"], "audio discovery support"),
        ready=require_bool(payload["ready"], "audio discovery readiness"),
        generation=require_non_negative_int(
            payload["generation"],
            "audio discovery generation",
        ),
        devices=tuple(devices),
        error_code=require_text(
            payload["error_code"],
            "audio discovery error code",
            maximum=128,
        ),
    )


def _meeting_output_event_from_envelope(envelope: SceneIpcEnvelope) -> MeetingOutputEvent:
    payload = require_payload_fields(
        envelope.payload, frozenset({"state", "detail"}), message_type="meeting output state",
    )
    state = require_text(payload["state"], "meeting output state", maximum=32)
    if state not in {"idle", "starting", "live", "reconnecting", "failed"}:
        raise SceneIpcMessageError("Invalid meeting output state")
    return MeetingOutputEvent(state=state, detail=require_text(payload["detail"], "meeting output detail",
                                                                  maximum=512))


def _meeting_audio_levels_from_envelope(envelope: SceneIpcEnvelope) -> MeetingAudioLevelsEvent:
    payload = require_payload_fields(
        envelope.payload, frozenset({"hall_db", "program_db", "gain_db"}), message_type="meeting audio levels",
    )

    def level(name: str, low: float, high: float) -> float:
        value = payload[name]
        if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
            raise SceneIpcMessageError(f"Invalid meeting audio level {name}")
        return max(low, min(high, float(value)))

    return MeetingAudioLevelsEvent(hall_db=level("hall_db", -120.0, 20.0), program_db=level("program_db", -120.0, 20.0),
                                   gain_db=level("gain_db", -60.0, 60.0))


def _program_recording_event_from_envelope(
    envelope: SceneIpcEnvelope,
) -> ProgramRecordingEvent:
    payload = require_payload_fields(
        envelope.payload,
        _PROGRAM_RECORDING_STATE_FIELDS,
        message_type="Program recording state",
    )
    try:
        status = ProgramRecordingStatus(
            require_text(payload["status"], "Program recording status", maximum=64)
        )
    except ValueError as exc:
        raise SceneIpcMessageError("Invalid Program recording status") from exc
    return ProgramRecordingEvent(
        ProgramRecordingNativeState(
            status=status,
            path=require_text(
                payload["path"],
                "Program recording path",
                maximum=4096,
            ),
            error_code=require_text(
                payload["error_code"],
                "Program recording error code",
                maximum=128,
            ),
            message=require_text(
                payload["message"],
                "Program recording message",
                maximum=2048,
            ),
            microphone_warning=require_text(
                payload["microphone_warning"],
                "Program recording microphone warning",
                maximum=128,
            ),
            system_audio_warning=require_text(
                payload["system_audio_warning"],
                "Program recording system-audio warning",
                maximum=128,
            ),
            dropped_frames=require_non_negative_int(
                payload["dropped_frames"],
                "Program recording dropped-frame count",
            ),
            duplicated_frames=require_non_negative_int(
                payload["duplicated_frames"],
                "Program recording duplicated-frame count",
            ),
            frame_feed_p95_ns=require_non_negative_int(
                payload["frame_feed_p95_ns"],
                "Program recording frame-feed P95",
            ),
        )
    )


def _media_presentation_event_from_envelope(
    envelope: SceneIpcEnvelope,
) -> MediaTrackSelectedEvent | MediaPresentationReadyEvent:
    payload = require_payload_fields(
        envelope.payload, frozenset({"content_media_epoch", "has_video"}), message_type=envelope.message_type,
    )
    event_type = MediaTrackSelectedEvent if envelope.message_type == "media_track_selected" else MediaPresentationReadyEvent
    return event_type(
        envelope.session_id, envelope.process_generation,
        require_uint64(payload["content_media_epoch"], "Media presentation epoch"),
        require_bool(payload["has_video"], "Media presentation video state"),
    )


def _media_playback_event_from_envelope(
    envelope: SceneIpcEnvelope,
) -> MediaPlaybackEvent:
    payload = require_payload_fields(
        envelope.payload,
        _MEDIA_PLAYBACK_STATE_FIELDS,
        message_type="Media playback state",
    )
    raw_state = require_non_negative_int(payload["state"], "Media playback state")
    try:
        state = MediaPlaybackState(raw_state)
    except ValueError as exc:
        raise SceneIpcMessageError("Invalid media playback state") from exc
    slot = payload.get("slot", 0)
    slot = int(slot) if isinstance(slot, int) and not isinstance(slot, bool) else 0
    return MediaPlaybackEvent(
        MediaPlaybackNativeState(
            state=state,
            position_ms=require_non_negative_int(payload["position_ms"], "Media position"),
            duration_ms=require_non_negative_int(payload["duration_ms"], "Media duration"),
            path=require_text(payload["path"], "Media path", maximum=MAXIMUM_MEDIA_PATH_LENGTH),
            error_code=require_text(payload["error_code"], "Media error code", maximum=128),
            slot=slot,
            audio_silent=require_bool(payload["audio_silent"], "Media audio silence state"),
            source_request_id=envelope.request_id,
            source_id=require_identity(payload["source_id"], "media source id"),
        )
    )


def _frame_channel_record(descriptor: FrameChannelDescriptor | None) -> object:
    if descriptor is None:
        return None
    return {
        "channel_id": descriptor.channel_id,
        "generation": descriptor.generation,
        "producer_kind": descriptor.producer_kind.value,
        "transport": descriptor.transport.value,
        "handle_token": descriptor.handle_token,
        "width": descriptor.width,
        "height": descriptor.height,
        "pixel_format": descriptor.pixel_format.value,
        "color_space": descriptor.color_space.value,
        "color_range": descriptor.color_range.value,
    }


def _window_target_record(target: OutputWindowTarget) -> dict[str, object]:
    return {
        "bus_id": target.bus_id.value,
        "target_id": target.target_id,
        "screen_id": target.screen_id,
        "native_handle": target.native_handle,
        "surface_endpoint": target.surface_endpoint,
        "surface_binding_id": target.surface_binding_id,
        "x": target.x,
        "y": target.y,
        "width": target.width,
        "height": target.height,
        "device_pixel_ratio": target.device_pixel_ratio,
        "visible": target.visible,
        "scene_id": target.scene_id,
    }


def _failed_future(error: BaseException) -> Future[_T]:  # pyright: ignore[reportInvalidTypeVarUse]
    future: Future[_T] = Future()
    future.set_exception(error)
    return future


def _percentile(ordered_values: list[float], percentile: float) -> float:
    if not ordered_values:
        return 0.0
    index = max(
        0,
        min(len(ordered_values) - 1, int(len(ordered_values) * percentile + 0.999) - 1),
    )
    return ordered_values[index]


def _validate_identity(value: object, field_name: str) -> None:
    if not isinstance(value, str) or not value or len(value) > 256:
        raise ValueError(f"Invalid {field_name}")


def _validate_non_negative_int(value: object, field_name: str) -> None:
    if type(value) is not int or not 0 <= value <= 2**63 - 1:
        raise ValueError(f"Invalid {field_name}")


def _validate_deadline(value: object) -> None:
    if type(value) is not int or value <= 0:
        raise ValueError("Invalid scene engine deadline")
