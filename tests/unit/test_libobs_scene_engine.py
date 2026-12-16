"""Stage 1a — libobs scene-engine sidecar handshake + factory.

The sidecar's replies are validated with the *real* client-side parsers from
``process_engine`` so the two sides are proven wire-compatible, and one test
spawns the sidecar under the actual ``SubprocessSceneEngine`` supervisor to prove
the full handshake end-to-end.
"""

from __future__ import annotations

from unittest.mock import Mock

import io
import os
import sys
import threading
import time
import types
import weakref
from dataclasses import replace
from concurrent.futures import Future
from pathlib import Path
from uuid import uuid4

import pytest

from solin.core.scenes.engine import (
    FrameEgressReadyEvent, MediaPreviewUnavailableEvent, SceneEngineStatus,
    SceneSourcePreview, WindowTargetLostEvent,
)
from solin.core.scenes.recording import (
    AudioDeviceSelection,
    AudioSelectionMode,
    ProgramRecordingStatus,
)
from solin.core.scenes.idle import IdleScreenState
from solin.core.scenes.ipc_protocol import (
    PROTOCOL_VERSION,
    SceneIpcEnvelope,
    SceneIpcError,
    encode_envelope,
    read_envelope,
)
from solin.core.scenes.libobs_engine import (
    create_libobs_scene_engine,
)
from solin.core.scenes.libobs_sidecar import (
    CAPABILITIES,
    LibobsSidecarEngine,
    build_response,
    serve,
)
from solin.core.scenes.media_control import (
    ContentSourceKind,
    MediaControlAction,
    MediaPlaybackState,
)
from solin.core.scenes.process_engine import (
    SceneEngineProcessConfig,
    SceneEngineProcessError,
    SceneEngineCommandRejectedError,
    SubprocessSceneEngine,
    _ack_from_envelope,
    _audio_device_discovery_from_envelope,
    _capabilities_from_envelope,
    _command_error_from_envelope,
    _frame_egress_ready_from_envelope,
    _editor_source_preview_from_envelope,
    _heartbeat_from_envelope,
    _local_camera_discovery_from_envelope,
    _media_playback_event_from_envelope,
    _media_presentation_event_from_envelope,
    _program_recording_event_from_envelope,
)
from tests._paths import REPO_ROOT

_SIDECAR_MODULE = "solin.core.scenes.libobs_sidecar"
_RECORDING_MP4 = (REPO_ROOT / "tests/fixtures/media_extract/video.mp4").read_bytes()


@pytest.fixture
def recording_path(tmp_path):
    def for_name(name: str) -> str:
        return str(tmp_path / name)

    return for_name


def _request(
    message_type: str,
    payload: dict[str, object] | None = None,
    *,
    request_id: str = "req-1",
    sequence: int = 0,
    document_revision: int = 0,
) -> SceneIpcEnvelope:
    payload = payload or {}
    if message_type == "open_media":
        payload = {"source_id": uuid4().hex, **payload}
    return SceneIpcEnvelope(
        message_type=message_type,
        request_id=request_id,
        session_id="sess-1",
        process_generation="gen-1",
        sequence=sequence,
        document_revision=document_revision,
        deadline_monotonic_ms=int(time.monotonic() * 1000) + 60_000,
        payload=payload,
    )


def _assert_correlation_echoed(response: SceneIpcEnvelope, request: SceneIpcEnvelope) -> None:
    assert response.request_id == request.request_id
    assert response.session_id == request.session_id
    assert response.process_generation == request.process_generation
    assert response.sequence == request.sequence
    assert response.document_revision == request.document_revision
    assert response.deadline_monotonic_ms == request.deadline_monotonic_ms


# ── handshake responses ──────────────────────────────────────────────────────


def test_hello_returns_capabilities_parseable_by_client():
    request = _request("hello", {"parent_process_id": 42})
    response = build_response(request)

    assert response is not None
    assert response.message_type == "hello_ack"
    _assert_correlation_echoed(response, request)

    # The real client parser must accept the payload as valid capabilities.
    capabilities = _capabilities_from_envelope(response)
    assert capabilities.protocol_version == PROTOCOL_VERSION
    assert capabilities.process_generation == "gen-1"
    # Stage 1a advertises nothing composited yet.
    assert capabilities.hardware_compositing is False
    assert capabilities.virtual_camera is False
    assert capabilities.program_recording is False
    assert capabilities.local_cameras is False


def test_capability_keys_match_client_hello_contract():
    # The hello_ack payload keys must be exactly what the client expects, else
    # _capabilities_from_envelope rejects the handshake.
    from solin.core.scenes.process_engine import _HELLO_FIELDS

    assert set(CAPABILITIES) == set(_HELLO_FIELDS)
    assert all(isinstance(value, bool) for value in CAPABILITIES.values())


def test_ping_returns_heartbeat():
    request = _request("ping")
    response = build_response(request)

    assert response is not None
    assert response.message_type == "heartbeat"
    # the payload must satisfy the client's strict heartbeat validation (a
    # non-negative monotonic timestamp) or the supervisor restarts the sidecar
    assert _heartbeat_from_envelope(response) >= 0
    _assert_correlation_echoed(response, request)


def test_cancel_preparation_is_a_silent_notification():
    assert build_response(_request("cancel_preparation", {"cancelled_request_id": "x"})) is None


def test_unknown_message_returns_not_implemented_error():
    request = _request("hydrate", {"document": {}})
    response = build_response(request)

    assert response is not None
    assert response.message_type == "error"
    _assert_correlation_echoed(response, request)

    # The real client parser must turn it into a command rejection, not a crash.
    error = _command_error_from_envelope(response)
    assert isinstance(error, SceneEngineCommandRejectedError)
    assert error.error_code == "not_implemented"


# ── serve loop ───────────────────────────────────────────────────────────────


def test_serve_processes_frames_then_stops_on_eof():
    source = io.BytesIO(
        encode_envelope(_request("hello", {"parent_process_id": 1}))
        + encode_envelope(_request("ping", request_id="req-2"))
    )
    sink = io.BytesIO()

    serve(source, sink)

    replies = io.BytesIO(sink.getvalue())
    first = read_envelope(replies)
    second = read_envelope(replies)
    assert first is not None and first.message_type == "hello_ack"
    assert second is not None and second.message_type == "heartbeat"
    assert read_envelope(replies) is None  # nothing extra, clean stop on EOF


def test_serve_stops_on_a_corrupt_frame():
    # A truncated length-prefixed frame must end the loop rather than hang/raise.
    source = io.BytesIO(b"\x00\x00\x00\x10short")
    sink = io.BytesIO()

    serve(source, sink)

    assert sink.getvalue() == b""


def test_serve_turns_a_handler_crash_into_an_error_not_a_process_exit():
    class _CrashingEngine(LibobsSidecarEngine):
        def handle(self, request):
            if request.message_type == "hydrate":
                raise RuntimeError("boom")
            return super().handle(request)

    source = io.BytesIO(
        encode_envelope(_request("hydrate", {"document": {}}, request_id="req-1"))
        + encode_envelope(_request("ping", request_id="req-2"))
    )
    sink = io.BytesIO()

    serve(source, sink, engine=_CrashingEngine())

    replies = io.BytesIO(sink.getvalue())
    first = read_envelope(replies)
    second = read_envelope(replies)
    # the crash became an error reply, and the loop kept serving the next request
    assert first is not None and first.message_type == "error"
    assert first.payload["error_code"] == "handler_error"
    assert second is not None and second.message_type == "heartbeat"


# ── libobs runtime lifecycle (Stage 1b) ──────────────────────────────────────


class _FakeRuntime:
    """Stand-in for ObsRuntime: records boot/shutdown, can simulate failure."""

    def __init__(self, *, fail_start: bool = False) -> None:
        self.starts = 0
        self.shutdowns = 0
        self._fail_start = fail_start

    def ensure_started(self, **_kwargs) -> None:
        if self._fail_start:
            raise RuntimeError("pylibobs is not installed")
        self.starts += 1

    def shutdown(self) -> None:
        self.shutdowns += 1


def test_hello_boots_the_runtime_and_shutdown_releases_it():
    runtime = _FakeRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)

    response = engine.handle(_request("hello", {"parent_process_id": 1}))

    assert response is not None and response.message_type == "hello_ack"
    assert runtime.starts == 1
    assert engine.runtime_started is True

    engine.shutdown()
    assert runtime.shutdowns == 1
    assert engine.runtime_started is False


def test_runtime_boots_only_once():
    runtime = _FakeRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)

    engine.handle(_request("hello"))
    engine.handle(_request("hello", request_id="req-2"))

    assert runtime.starts == 1


def test_boot_failure_is_non_fatal_to_the_handshake():
    runtime = _FakeRuntime(fail_start=True)
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)

    response = engine.handle(_request("hello"))

    # The handshake still completes so the app degrades gracefully.
    assert response is not None and response.message_type == "hello_ack"
    assert engine.runtime_started is False
    # No runtime was retained, so shutdown is a no-op (never touches a dead ctx).
    engine.shutdown()
    assert runtime.shutdowns == 0


def test_engine_without_a_factory_never_touches_libobs():
    # Protocol-only mode (the serve() default) must not boot a runtime.
    engine = LibobsSidecarEngine()
    response = engine.handle(_request("hello"))
    assert response is not None and response.message_type == "hello_ack"
    assert engine.runtime_started is False


def test_serve_boots_then_shuts_down_the_injected_engine():
    runtime = _FakeRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    source = io.BytesIO(encode_envelope(_request("hello", {"parent_process_id": 1})))
    sink = io.BytesIO()

    serve(source, sink, engine=engine)

    assert runtime.starts == 1
    assert runtime.shutdowns == 1  # released on EOF via the finally block


# ── hydrate → obs_scene compositing (fake libobs runtime) ────────────────────


class _FakeItem:
    def __init__(self, source, scene=None) -> None:
        self.source = source
        self.scene = scene
        self.pos = (0.0, 0.0)
        self.bounds = (0.0, 0.0)
        self.bounds_type = 0
        self.bounds_alignment = 0
        self.order_position = 0
        self.removed = False
        self._crop = (0, 0, 0, 0)
        self.crop_updates = 0
        self.deferred_updates = 0
        self.crop_to_bounds = False
        self.scale = (1.0, 1.0)
        self.rotation = 0.0
        self.alignment = 5

    def set_transform(self, transform) -> None:
        for name, value in vars(transform).items():
            setattr(self, name, value)

    @property
    def crop(self):
        return self._crop

    @crop.setter
    def crop(self, value) -> None:
        self._crop = value
        self.crop_updates += 1

    def defer_update_begin(self) -> None:
        self.deferred_updates += 1

    def defer_update_end(self) -> None:
        self.deferred_updates -= 1

    def remove(self) -> None:
        self.removed = True
        if self.scene is not None and self in self.scene.items:
            self.scene.items.remove(self)


class _FakeSceneSource(str):
    def __new__(cls, name):
        instance = super().__new__(cls, f"scene-source:{name}")
        instance._ptr = object()
        instance.showing = False
        return instance


class _FakeScene:
    def __init__(self, name: str) -> None:
        self.name = name
        self._source = _FakeSceneSource(name)
        self.items: list[_FakeItem] = []
        self.released = 0

    def add(self, source) -> _FakeItem:
        item = _FakeItem(source, scene=self)
        item.order_position = len(self.items)  # appended on top, like obs_scene_add
        self.items.append(item)
        return item

    def as_source(self) -> _FakeSceneSource:
        return self._source

    def release(self) -> None:
        self.released += 1


class _FakeColorSource:
    def __init__(self, kind: str, name: str, settings: dict) -> None:
        self.kind = kind
        self.name = name
        self.settings = dict(settings)
        self.released = 0
        self.width = int(settings.get("width", 1920))
        self.height = int(settings.get("height", 1080))

    def update(self, settings: dict) -> None:
        self.settings = dict(settings)

    def get_properties(self):
        source = self

        class Properties:
            @staticmethod
            def get(name):
                value = source.settings.get(name)
                return types.SimpleNamespace(description=value) if value is not None else None

            def release(self):
                pass

        return Properties()

    def release(self) -> None:
        self.released += 1


class _FakeMediaSource:
    """A fake ffmpeg_source exposing the obs media API LibobsMediaSource drives."""

    def __init__(self, kind: str, name: str, settings: dict) -> None:
        self.kind = kind
        self.name = name
        self.settings = dict(settings)
        self.released = 0
        self.volume = 1.0
        self.media_time = 0
        self._duration = 60_000
        self._state = 5  # STATE_STOPPED
        self.play_pause_calls: list[bool] = []
        self.stops = 0
        self.restarts = 0
        self.showing = True
        self.width = 160
        self.height = 90
        self.readiness = None

    def media_play_pause(self, pause: bool) -> None:
        self.play_pause_calls.append(pause)
        self._state = 4 if pause else 1  # PAUSED / PLAYING

    def media_stop(self) -> None:
        self.stops += 1
        self._state = 5

    def media_restart(self) -> None:
        self.restarts += 1
        self.media_time = self.settings.get("start_offset_ms", 0)
        self._state = 1

    @property
    def media_duration(self) -> int:
        return self._duration

    @property
    def media_state(self) -> int:
        return self._state

    def update(self, settings: dict) -> None:
        self.settings.update(settings)
        if self.readiness is not None and (settings.get("local_file") or settings.get("input")):
            # Model the decoder's successful first native upload explicitly.
            self.media_time = self.settings.get("start_offset_ms", 0)
            self.readiness.ready = True
            self._state = 1  # The native input update starts playback.

    def release(self) -> None:
        self.released += 1


class _FakeListItem:
    def __init__(self, name: str, value: str) -> None:
        self.name = name
        self.value = value


class _FakeProperty:
    def __init__(self, items: list) -> None:
        self.items = list(items)


class _FakeProperties:
    """Mimics pylibobs Properties: .get(name) -> Property(.items), .release()."""

    def __init__(self, items: list) -> None:
        self._items = list(items)
        self.released = 0

    def get(self, name: str):
        return _FakeProperty(self._items) if name == "device_id" else None

    def names(self) -> list[str]:
        return ["device_id"]

    def release(self) -> None:
        self.released += 1


class _FakeEncoder:
    def __init__(self, kind: str, name: str, settings: dict, attach_global: bool = True) -> None:
        self.kind = kind
        self.name = name
        self.settings = dict(settings)
        # True means the encoder binds libobs' global mix — the same composite the
        # virtual camera outputs.
        self.attach_global = attach_global
        self.mixer_idx: int | None = None  # audio encoders only: the mix track encoded
        self.scaled_size: tuple[int, int] | None = None
        self.released = 0

    def release(self) -> None:
        self.released += 1


class _FakeOutput:
    def __init__(self, kind: str, name: str, settings: dict) -> None:
        self.kind = kind
        self.name = name
        self.settings = dict(settings)
        self.media: tuple | None = None
        self.video_encoder = None
        self.audio_encoder = None
        self.started = 0
        self.stopped = 0
        self.released = 0
        self.start_ok = True
        self.failing_encoders: set[str] = set()
        self.active = False
        self.total_frames = 0
        self.stop_code = 0
        self.on_stop = None

    def set_media(self, video, audio) -> None:
        self.media = (video, audio)

    def set_video_encoder(self, encoder) -> None:
        self.video_encoder = encoder

    def set_audio_encoder(self, encoder, idx: int = 0) -> None:
        self.audio_encoder = encoder

    def start(self) -> bool:
        self.started += 1
        if not self.start_ok:
            return False
        # A hardware encoder that creates fine but won't start (no GPU session).
        if getattr(self.video_encoder, "kind", None) in self.failing_encoders:
            return False
        self.active = True
        return True

    def stop(self, *args, **kwargs) -> None:
        self.stopped += 1
        if self.kind in {"mp4_output", "ffmpeg_muxer"}:
            path = Path(self.settings["path"])
            if not path.exists():
                path.write_bytes(_RECORDING_MP4)
        self.finish(self.stop_code)

    def finish(self, code) -> None:
        self.active = False
        if self.on_stop is not None:
            self.on_stop(code)

    def release(self) -> None:
        self.released += 1


class _FakeTransition:
    def __init__(self, kind: str, name: str, settings: dict) -> None:
        self.kind = kind
        self.name = name
        self.settings = dict(settings)
        self.current_source = None
        self.starts: list[tuple] = []
        self.start_modes: list[int] = []
        self.size = None
        self.released = 0

    def set_source(self, source) -> None:
        self.current_source = source

    def clear(self) -> None:
        self.current_source = None

    def start(self, destination, duration_ms=500, mode=0) -> bool:
        self.starts.append((destination, duration_ms))
        self.start_modes.append(mode)
        self.current_source = destination
        return True

    def set_size(self, cx: int, cy: int) -> None:
        self.size = (cx, cy)

    def release(self) -> None:
        self.released += 1


class _FakeCanvas:
    width = 1920
    height = 1080
    fps = 30


class _FakeVideoReadiness:
    def __init__(self, source) -> None:
        self.source = source
        self.updating = False
        self.ready = False
        self.invalidations = 0
        self.closed = False

    def update(self, settings):
        self.source.update(settings)

    def invalidate(self) -> None:
        self.ready = False
        self.invalidations += 1

    def close(self) -> None:
        self.closed = True


class _CompositingRuntime:
    """Fake ObsRuntime with just enough libobs surface for the scene builder."""

    def __init__(self) -> None:
        self.video = _FakeCanvas()
        self.scenes: list[_FakeScene] = []
        self.sources: list[_FakeColorSource] = []
        self.transitions: list[_FakeTransition] = []
        self.outputs: list[_FakeOutput] = []
        self.camera_sources: list[tuple[str, str]] = []
        self.camera_modes: list[dict] = []
        self.rtsp_sources: dict[str, object] = {}
        self.rtsp_requests: list[tuple[str, str]] = []
        self.channels: dict[int, object] = {}
        self.released_channels: list[int] = []
        self.output_types = ["virtualcam_output", "mp4_output", "ffmpeg_muxer"]
        self.output_start_ok = True
        # Encoders the runtime "loaded". Default is CPU-only so existing tests get
        # x264; HW-fallback tests extend this. ``fail_encoder_kinds`` makes
        # VideoEncoder.create raise for a kind; ``failing_video_encoders`` makes an
        # output bound to that encoder fail to start (create-time vs start-time HW
        # failure).
        self.encoder_types = ["obs_x264"]
        self.fail_encoder_kinds: set[str] = set()
        self.failing_video_encoders: set[str] = set()
        self.source_types = [
            "color_source_v3", "ffmpeg_source", "solin_media_source", "solin_frame_source",
            "pulse_input_capture", "pulse_output_capture",
        ]
        # Failure-injection hooks for the audio-mixer tests.
        self.fail_source_kinds: set[str] = set()  # Source.create -> None for these
        self.macos_capture_error = ""
        self.enum_source_types_raises = False     # enum_source_types() raises
        self.fail_set_channel_once = False         # next set_channel_source raises
        # device_id property items per capture kind: (display_name, device_id).
        # The synthetic "default" entry is present, as libobs really returns it.
        self.audio_devices_by_kind = {
            "pulse_input_capture": [
                ("Default", "default"),
                ("USB Microphone", "usb-mic-1"),
                ("Built-in Mic", "builtin-mic"),
            ],
            "pulse_output_capture": [
                ("Default", "default"),
                ("Speakers", "speakers-1"),
            ],
        }
        self.starts = 0
        self.shutdowns = 0
        self._next_channel = 0
        runtime = self

        class _SceneNS:
            @staticmethod
            def create_private(name: str) -> _FakeScene:
                scene = _FakeScene(name)
                runtime.scenes.append(scene)
                return scene

        class _SourceNS:
            @staticmethod
            def create(kind: str, name: str, settings: dict):
                if kind in runtime.fail_source_kinds:
                    return None  # simulate a plugin refusing the device
                if kind == "solin_media_source":
                    source = _FakeMediaSource(kind, name, settings)
                else:
                    source = _FakeColorSource(kind, name, settings)
                    if kind == "solin_macos_output_capture":
                        source.settings["solin_capture_error"] = runtime.macos_capture_error
                runtime.sources.append(source)
                return source

        class _TransitionNS:
            @staticmethod
            def create(kind: str, name: str, settings: dict | None = None) -> _FakeTransition:
                transition = _FakeTransition(kind, name, settings or {})
                runtime.transitions.append(transition)
                return transition

        class _OutputNS:
            @staticmethod
            def create(kind: str, name: str, settings: dict) -> _FakeOutput:
                output = _FakeOutput(kind, name, settings)
                output.start_ok = runtime.output_start_ok
                output.failing_encoders = runtime.failing_video_encoders
                runtime.outputs.append(output)
                return output

        class _VideoEncoderNS:
            @staticmethod
            def create(kind: str, name: str, settings: dict, *, attach_global: bool = True):
                if kind in runtime.fail_encoder_kinds:
                    raise RuntimeError(f"cannot create {kind}")  # HW encoder absent
                encoder = _FakeEncoder(kind, name, settings, attach_global)
                runtime.encoders.append(encoder)
                return encoder

        class _AudioEncoderNS:
            @staticmethod
            def create(kind: str, name: str, settings: dict, mixer_idx: int = 0,
                       *, attach_global: bool = True):
                encoder = _FakeEncoder(kind, name, settings, attach_global)
                encoder.mixer_idx = mixer_idx
                runtime.encoders.append(encoder)
                return encoder

        def _enum_source_types():
            if runtime.enum_source_types_raises:
                raise RuntimeError("enum_source_types failed")
            return list(runtime.source_types)

        class _PropertiesNS:
            @staticmethod
            def from_source_id(kind: str):
                items = [
                    _FakeListItem(name, value)
                    for name, value in runtime.audio_devices_by_kind.get(kind, [])
                ]
                properties = _FakeProperties(items)
                runtime.properties.append(properties)
                return properties

        self.encoders: list[_FakeEncoder] = []
        self.properties: list[_FakeProperties] = []
        self.ob = types.SimpleNamespace(
            Scene=_SceneNS,
            Source=_SourceNS,
            Transition=_TransitionNS,
            Output=_OutputNS,
            VideoEncoder=_VideoEncoderNS,
            AudioEncoder=_AudioEncoderNS,
            Properties=_PropertiesNS,
            enum_output_types=lambda: list(runtime.output_types),
            enum_encoder_types=lambda: list(runtime.encoder_types),
            enum_source_types=_enum_source_types,
            BoundsType=types.SimpleNamespace(SCALE_INNER=2, SCALE_OUTER=3, STRETCH=1),
            Alignment=types.SimpleNamespace(LEFT=1, TOP=4),
            TransformInfo=types.SimpleNamespace,
            add_main_render_callback=self._add_main_render_callback,
            remove_main_render_callback=self._remove_main_render_callback,
        )
        self.render_callbacks = []

    def watch_source_video(self, source):
        readiness = _FakeVideoReadiness(source)
        source.readiness = readiness
        return readiness

    def _add_main_render_callback(self, callback):
        self.render_callbacks.append(callback)
        return callback

    def _remove_main_render_callback(self, callback) -> None:
        self.render_callbacks.remove(callback)

    @property
    def context(self):
        return types.SimpleNamespace(
            get_video=lambda: "main-video",
            get_audio=lambda: "main-audio",
        )

    def atomic_scene_update(self, scene, callback):
        callback()

    # obs_runtime boot contract
    def ensure_started(self, **_kwargs) -> None:
        self.starts += 1

    def shutdown(self) -> None:
        self.shutdowns += 1

    # media source monitoring (best-effort; LibobsMediaSource.open calls this)
    def set_source_monitoring(self, source, monitoring_type: int) -> None:
        self.monitored = getattr(self, "monitored", [])
        self.monitored.append((source, monitoring_type))

    # shared camera source (runtime-owned)
    def camera_source(self, device_id: str, name: str = "", *,
                      pixel_format: str = "", native_format: str = "", width: int = 0, height: int = 0,
                      fps_numerator: int = 0, fps_denominator: int = 1,
                      media_type: str = ""):
        self.camera_sources.append((device_id, name))
        self.camera_modes.append(dict(pixel_format=pixel_format, native_format=native_format, width=width, height=height,
                                      fps_numerator=fps_numerator, fps_denominator=fps_denominator,
                                      media_type=media_type))
        return types.SimpleNamespace(kind="camera", device_id=device_id, name=name)

    # shared remote part-holder slot source (runtime-owned) — one per slot
    def participant_video_source(self, slot: int):
        return self.rtsp_source(f"meeting-video-{slot}", f"slot{slot}.sdp", {"slot": slot})

    # shared IP camera source (runtime-owned) — one per camera, not per layer
    def rtsp_source(self, camera_id: str, uri: str, settings: dict):
        self.rtsp_requests.append((camera_id, uri))
        existing = self.rtsp_sources.get(camera_id)
        if existing is not None:
            existing.settings.update(settings)
            return existing
        source = _FakeColorSource("ffmpeg_source", f"shared-rtsp-{camera_id}", settings)
        self.rtsp_sources[camera_id] = source
        self.sources.append(source)
        return source

    # channel routing
    def acquire_channel(self) -> int:
        channel = self._next_channel
        self._next_channel += 1
        return channel

    def set_channel_source(self, channel: int, source) -> None:
        if source is not None and self.fail_set_channel_once:
            self.fail_set_channel_once = False
            raise RuntimeError("set_channel_source failed")
        if source is None:
            self.channels.pop(channel, None)
        else:
            self.channels[channel] = source

    def scale_video_encoder(self, encoder, *, width: int, height: int) -> None:
        encoder.scaled_size = (width, height)

    def release_channel(self, channel: int) -> None:
        self.released_channels.append(channel)
        self.channels.pop(channel, None)

    def stop_recording_audio_capture(self, source) -> None:
        pass

    def observe_recording_stop(self, output, callback):
        output.on_stop = callback
        return callback


_DOCUMENT = {
    "scenes": [
        {
            "id": "scene-a",
            "layers": [
                {"id": "L1", "source_id": "content", "visible": True,
                 "rect": {"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0}},
                {"id": "L2", "source_id": "cam", "visible": True,
                 "rect": {"x": 0.5, "y": 0.5, "width": 0.5, "height": 0.5}},
                {"id": "L3", "source_id": "hidden", "visible": False,
                 "rect": {"x": 0.0, "y": 0.0, "width": 0.2, "height": 0.2}},
            ],
        },
        {"id": "scene-b", "layers": []},
    ],
}


def test_scene_graph_builds_scenes_and_positions_visible_layers():
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    graph = LibobsSceneGraph(runtime)

    graph.hydrate(_DOCUMENT, {"virtual_camera": "scene-a"})

    assert len(runtime.scenes) == 2
    scene_a = next(s for s in runtime.scenes if s.name == "solin-scene-scene-a")
    # The hidden layer (L3) is skipped; only the two visible layers are added.
    assert len(scene_a.items) == 2
    # Centre anchors preserve the rect and provide the correct rotation pivot.
    assert scene_a.items[0].pos == (960.0, 540.0)
    assert scene_a.items[0].alignment == 0
    assert scene_a.items[0].bounds == (1920.0, 1080.0)
    assert scene_a.items[0].bounds_type == 2  # SCALE_INNER: the default fit
    assert scene_a.items[0].bounds_alignment == 0  # centred in its rect
    assert scene_a.items[0].source.settings["width"] == 1920
    # Bottom-right quadrant PiP: positioned + bounded to that quadrant.
    assert scene_a.items[1].pos == (1440.0, 810.0)
    assert scene_a.items[1].bounds == (960.0, 540.0)
    # A transition sits on the acquired channel, holding the program scene.
    transition = runtime.channels[0]
    assert transition in runtime.transitions
    assert transition.current_source == "scene-source:solin-scene-scene-a"


def test_scene_graph_without_active_program_routes_nothing():
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    LibobsSceneGraph(runtime).hydrate(_DOCUMENT, {})

    assert runtime.channels == {}


def test_scene_graph_rehydrate_releases_the_previous_graph():
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    graph = LibobsSceneGraph(runtime)
    graph.hydrate(_DOCUMENT, {"virtual_camera": "scene-a"})
    first_scene = runtime.scenes[0]
    first_sources = list(runtime.sources)

    graph.hydrate(_DOCUMENT, {"virtual_camera": "scene-a"})

    assert first_scene.released == 1
    assert all(source.released == 1 for source in first_sources)

    graph.shutdown()
    assert runtime.released_channels == [0]


def test_engine_hydrate_builds_and_acks():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))  # boots the runtime + creates the graph

    response = engine.handle(
        _request("hydrate", {"document": _DOCUMENT, "active_scenes": {"virtual_camera": "scene-a"}})
    )

    assert response is not None and response.message_type == "ack"
    assert response.payload["applied"] is True
    assert len(runtime.scenes) == 2
    assert runtime.channels[0].current_source == "scene-source:solin-scene-scene-a"


def test_engine_hydrate_without_runtime_acks_not_applied():
    engine = LibobsSidecarEngine()  # no runtime factory → no libobs
    response = engine.handle(
        _request("hydrate", {"document": _DOCUMENT, "active_scenes": {}})
    )
    assert response is not None and response.message_type == "ack"
    assert response.payload["applied"] is False
    assert response.payload["error_code"] == "runtime_unavailable"


def test_hello_advertises_hardware_compositing_only_when_booted():
    runtime = _CompositingRuntime()
    booted = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    caps = _capabilities_from_envelope(booted.handle(_request("hello")))
    assert caps.hardware_compositing is True

    unbooted = LibobsSidecarEngine()  # no factory
    caps = _capabilities_from_envelope(unbooted.handle(_request("hello")))
    assert caps.hardware_compositing is False


# ── set_window_targets → obs_display binding (fake display factory) ───────────


class _FakeDisplay:
    def __init__(self, handle: int, width: int, height: int, background: int) -> None:
        self.handle = handle
        self.size = (width, height)
        self.background = background
        self.draw_callbacks: list = []
        self.resizes: list[tuple[int, int]] = []
        self.released = 0

    def add_draw_callback(self, fn) -> None:
        self.draw_callbacks.append(fn)

    def resize(self, width: int, height: int) -> None:
        self.resizes.append((width, height))
        self.size = (width, height)

    def release(self) -> None:
        self.released += 1


def _window_target(handle: int, *, width=1280, height=720, dpr=1.0, visible=True,
                   bus_id="virtual_camera") -> dict:
    return {
        "bus_id": bus_id,
        "target_id": f"t{handle}",
        "screen_id": f"s{handle}",
        "native_handle": handle,
        "x": 0,
        "y": 0,
        "width": width,
        "height": height,
        "device_pixel_ratio": dpr,
        "visible": visible,
    }


def _window_output_with_recorder():
    from solin.core.scenes.libobs_window_output import LibobsWindowOutput

    created: list[_FakeDisplay] = []

    def factory(handle, width, height, background):
        display = _FakeDisplay(handle, width, height, background)
        created.append(display)
        return display

    return LibobsWindowOutput(_CompositingRuntime(), display_factory=factory), created


def test_window_output_creates_a_display_per_visible_target_with_physical_size():
    output, created = _window_output_with_recorder()

    output.set_targets([_window_target(101, width=1280, height=720, dpr=1.5)])

    assert len(created) == 1
    display = created[0]
    assert display.handle == 101
    assert display.size == (1920, 1080)  # logical size * dpr
    assert len(display.draw_callbacks) == 1  # renders the main texture
    assert output.handles == (101,)


def test_window_output_skips_invisible_targets():
    output, created = _window_output_with_recorder()
    output.set_targets([_window_target(101, visible=False)])
    assert created == []
    assert output.handles == ()


def test_window_output_releases_targets_that_disappear():
    output, created = _window_output_with_recorder()
    output.set_targets([_window_target(101), _window_target(202)])
    output.set_targets([_window_target(202)])  # 101 gone

    display_101 = next(d for d in created if d.handle == 101)
    assert display_101.released == 1
    assert output.handles == (202,)


def test_window_output_resizes_an_existing_display():
    output, created = _window_output_with_recorder()
    output.set_targets([_window_target(101, width=1280, height=720)])
    output.set_targets([_window_target(101, width=1920, height=1080)])

    assert len(created) == 1  # reused, not recreated
    assert created[0].resizes == [(1920, 1080)]


def test_window_output_shutdown_releases_all():
    output, created = _window_output_with_recorder()
    output.set_targets([_window_target(101), _window_target(202)])
    output.shutdown()
    assert all(d.released == 1 for d in created)
    assert output.handles == ()


def test_window_output_draws_main_texture_for_a_program_window(monkeypatch):
    calls: list = []
    monkeypatch.setattr("pylibobs.display.render_main_texture_letterboxed",
                        lambda cw, ch, ww, wh: calls.append("main"), raising=False)
    output, created = _window_output_with_recorder()
    output.set_targets([_window_target(1)])  # program bus, no scene → main mix
    created[0].draw_callbacks[0](640, 360)
    assert calls == ["main"]


def test_window_output_draws_the_projection_route_not_the_program(monkeypatch):
    # A projection window shows the projection transition, which is independent of
    # the program that feeds the virtual camera and the recording.
    calls: list = []
    monkeypatch.setattr("pylibobs.display.render_source_letterboxed",
                        lambda ptr, cw, ch, ww, wh: calls.append(("source", ptr)), raising=False)
    monkeypatch.setattr("pylibobs.display.render_main_texture_letterboxed",
                        lambda cw, ch, ww, wh: calls.append("main"), raising=False)
    output, created = _window_output_with_recorder()
    output.set_projection_resolver(lambda: "PROJECTION-PTR")
    output.set_targets([_window_target(1, bus_id="media_windows")])
    created[0].draw_callbacks[0](640, 360)
    assert calls == [("source", "PROJECTION-PTR")]


def test_window_output_draws_a_specific_scene_when_scene_id_is_set(monkeypatch):
    calls: list = []
    monkeypatch.setattr("pylibobs.display.render_source_letterboxed",
                        lambda ptr, cw, ch, ww, wh: calls.append(("source", ptr)), raising=False)
    monkeypatch.setattr("pylibobs.display.render_main_texture_letterboxed",
                        lambda cw, ch, ww, wh: calls.append("main"), raising=False)
    output, created = _window_output_with_recorder()
    output.set_scene_resolver(
        lambda sid: types.SimpleNamespace(_ptr="PTR-%s" % sid) if sid == "edit" else None)
    target = _window_target(1)
    target["scene_id"] = "edit"
    output.set_targets([target])
    created[0].draw_callbacks[0](640, 360)
    assert calls == [("source", "PTR-edit")]  # the selected scene, not the main mix


def test_window_output_draws_the_player_preview_beside_projection(monkeypatch):
    rendered: list = []
    monkeypatch.setattr(
        "pylibobs.display.render_source_letterboxed",
        lambda pointer, *size: rendered.append(pointer),
    )
    output, displays = _window_output_with_recorder()
    output.set_projection_resolver(lambda: "projection")
    try:
        output.set_targets([
            _window_target(1, bus_id="media_windows"),
            _window_target(2, bus_id="preview"),
        ])
        output.set_media_preview_resolver(lambda _width, _height: types.SimpleNamespace(_ptr="content"))
        for display in displays:
            display.draw_callbacks[0](640, 360)

        assert rendered == ["projection", "content"]
    finally:
        output.shutdown()


def test_window_output_scene_change_needs_no_new_display(monkeypatch):
    resolved: list = []
    monkeypatch.setattr("pylibobs.display.render_source_letterboxed",
                        lambda ptr, cw, ch, ww, wh: resolved.append(ptr), raising=False)
    output, created = _window_output_with_recorder()
    output.set_scene_resolver(lambda sid: types.SimpleNamespace(_ptr=sid))
    first = _window_target(1); first["scene_id"] = "a"
    output.set_targets([first])
    second = _window_target(1); second["scene_id"] = "b"
    output.set_targets([second])  # same handle+size, only the scene changed
    assert len(created) == 1  # display reused, not recreated
    created[0].draw_callbacks[0](640, 360)
    assert resolved == ["b"]  # renders the newly-selected scene live


def test_window_output_draw_never_blocks_on_the_reconcile_lock(monkeypatch):
    """Regression for the editing-crash deadlock.

    The draw callback runs on libobs' graphics thread while it holds the graphics
    mutex; the reconcile/hydrate thread holds ``self._lock`` while creating or
    destroying a display (which needs that same graphics mutex). If the draw
    callback *blocked* on ``self._lock`` the two would deadlock (AB–BA) the moment
    an edit changed a window handle or re-hydrated — freezing the whole engine.
    So the callback must take the lock non-blockingly and, when it can't, fall
    back to the always-valid main texture instead of blocking or touching a
    borrowed scene source it isn't holding the lock for.
    """
    import threading

    calls: list = []
    monkeypatch.setattr("pylibobs.display.render_source_letterboxed",
                        lambda ptr, cw, ch, ww, wh: calls.append("source"), raising=False)
    monkeypatch.setattr("pylibobs.display.render_main_texture_letterboxed",
                        lambda cw, ch, ww, wh: calls.append("main"), raising=False)
    output, created = _window_output_with_recorder()
    output.set_scene_resolver(lambda sid: types.SimpleNamespace(_ptr="P"))
    target = _window_target(1); target["scene_id"] = "edit"
    output.set_targets([target])
    draw = created[0].draw_callbacks[0]

    held = threading.Event()
    release = threading.Event()

    def _hold_lock() -> None:
        with output.hydrate_lock:  # simulate a reconcile/hydrate in flight
            held.set()
            release.wait(2.0)

    holder = threading.Thread(target=_hold_lock)
    holder.start()
    assert held.wait(2.0)

    # Draw while another thread holds the lock: must return promptly (no deadlock)
    # and must render NOTHING. Falling back to the main texture here would flash
    # the program — camera and all — onto a screen showing something else.
    finished = threading.Event()
    threading.Thread(target=lambda: (draw(640, 360), finished.set())).start()
    assert finished.wait(2.0), "draw callback blocked on the held lock (deadlock)"
    assert calls == []

    release.set()
    holder.join(2.0)
    # Once the lock is free again the callback renders the selected scene as usual.
    calls.clear()
    draw(640, 360)
    assert calls == ["source"]


class _RecordingWindowOutput:
    render_targets = ()
    preview_bindings = frozenset()

    def __init__(self) -> None:
        import threading

        self.calls: list[list] = []
        self.shutdowns = 0
        self.hydrate_lock = threading.RLock()  # the sidecar guards rebuilds with it

    def set_targets(self, targets) -> None:
        self.calls.append(list(targets))

    def shutdown(self) -> None:
        self.shutdowns += 1


def test_engine_set_window_targets_routes_to_the_window_output_and_acks():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))  # boot → creates the runtime-backed output
    # Swap in a recorder so the routing is tested without touching real libobs
    # displays (LibobsWindowOutput itself is unit-tested above).
    recorder = _RecordingWindowOutput()
    engine._window_output = recorder

    response = engine.handle(
        _request("set_window_targets", {"window_targets": [_window_target(101)]})
    )

    assert response is not None and response.message_type == "ack"
    assert response.payload["applied"] is True
    assert recorder.calls == [[_window_target(101)]]


def test_engine_failed_window_connection_is_not_acknowledged_as_applied():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    recorder = _RecordingWindowOutput()
    engine._window_output = recorder
    recorder.set_targets = Mock(side_effect=RuntimeError("Cannot connect surface targets: projection"))

    response = engine.handle(_request("set_window_targets", {"window_targets": [_window_target(101)]}))

    assert response is not None and response.message_type == "ack"
    assert response.payload["applied"] is False
    assert response.payload["error_code"] == "window_targets_failed"


def test_window_target_failure_ack_identifies_the_failed_window():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)

    def bind(handle, width, height, background):
        if handle == 2:
            raise OSError("Presenter unavailable")
        return _FakeDisplay(handle, width, height, background)

    try:
        engine.handle(_request("hello"))
        output = engine._window_output
        assert output is not None
        output._display_factory = bind
        ack = _ack_from_envelope(engine.handle(_request("set_window_targets", {"window_targets": [
            _window_target(1, bus_id="media_windows"), _window_target(2, bus_id="preview"),
        ]})))

        assert not ack.applied and ack.failed_target_ids == ack.unbound_target_ids == ("t2",)
        assert output.handles == (1,)
    finally:
        engine.shutdown()


def test_window_resize_failure_ack_preserves_display_and_allows_retry():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    try:
        engine.handle(_request("hello"))
        output = engine._window_output
        assert output is not None
        factory = Mock(side_effect=_FakeDisplay)
        output._display_factory = factory
        targets = [_window_target(1, bus_id="media_windows"), _window_target(2, bus_id="preview")]
        engine.handle(_request("set_window_targets", {"window_targets": targets}))
        preview = output._displays[2]
        resize = Mock(side_effect=[OSError("resize unavailable"), None])
        preview.resize = resize
        targets[1]["width"] += 100

        rejected = _ack_from_envelope(engine.handle(_request("set_window_targets", {"window_targets": targets})))
        assert not rejected.applied and rejected.failed_target_ids == ("t2",)
        assert not rejected.unbound_target_ids
        assert engine.handle(_request("set_window_targets", {"window_targets": targets})).payload["applied"]
        assert output._displays[2] is preview
        assert factory.call_count == resize.call_count == 2
    finally:
        engine.shutdown()


def test_surface_disconnect_reaches_the_engine_client_without_a_window_update(monkeypatch):
    runtime = _CompositingRuntime()
    sidecar = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    client = create_libobs_scene_engine()
    client._session_id, client._process_generation = "sess-1", "gen-1"
    events = []
    unsubscribe = client.subscribe(events.append)
    sidecar.set_event_sink(lambda envelope: client._receive(envelope, "gen-1"))
    endpoint = "org.pylibobs.surfaces.preview"
    try:
        sidecar.handle(_request("hello"))
        monkeypatch.setattr(sidecar._window_output, "poll", Mock(side_effect=[(("operator", endpoint, 7),), ()]))
        sidecar.poll_outputs()
        sidecar.poll_outputs()

        assert events == [WindowTargetLostEvent("sess-1", "gen-1", "operator", endpoint, 7)]
    finally:
        unsubscribe()
        sidecar.shutdown()


@pytest.mark.parametrize("reconcile", ["on_control_loop", "on_same_publication", "exhausted", "exhausted_resize", "closed"])
def test_preview_rebind_failure_keeps_previous_scene_and_retries_committed_content(monkeypatch, reconcile):
    runtime = _CompositingRuntime()
    monkeypatch.setattr(runtime, "retain_source_showing", Mock(return_value=Mock()), raising=False)
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    client = create_libobs_scene_engine()
    client._session_id, client._process_generation = "sess-1", "gen-1"
    events = []
    target = {**_window_target(1, bus_id="preview"), "surface_binding_id": 7}
    unsubscribe = client.subscribe(events.append)
    engine.set_event_sink(lambda envelope: client._receive(envelope, "gen-1"))
    try:
        engine.handle(_request("hello"))
        graph, output = engine._scene_graph, engine._window_output
        assert graph is not None and output is not None
        output._display_factory = _FakeDisplay
        assert _ack_from_envelope(engine.handle(_request("hydrate", {
            "document": {"scenes": [{"id": "camera", "layers": []}]},
            "active_scenes": {"media_windows": "camera", "virtual_camera": "camera"},
            "window_targets": [target],
        }))).applied
        media = {epoch: runtime.ob.Source.create("color_source_v3", str(epoch), {})
                 for epoch in (1, 2)}
        monkeypatch.setattr(engine, "_resolve_content_source", lambda binding, **_: media[binding[1]])
        monkeypatch.setattr(engine, "_current_content_source", lambda binding: media[binding[1]])

        def publish(epoch):
            return _ack_from_envelope(engine.handle(_request("set_content_presentation", {
                "content_media_epoch": epoch, "content_source_kind": "native_media",
            })))

        assert publish(1).applied
        previous = graph.media_preview_source
        assert previous is not None
        now = time.monotonic()
        with monkeypatch.context() as failing:
            failing.setattr("solin.core.scenes.libobs_sidecar.time.monotonic", lambda: now)
            allocation = Mock(side_effect=OSError("busy"))
            failing.setattr(runtime.ob.Scene, "create_private", allocation)
            assert publish(2).applied
            if reconcile == "closed":
                assert _ack_from_envelope(engine.handle(_request("set_window_targets", {
                    "window_targets": [],
                }))).applied
                now += 10
                engine.poll_outputs()
                assert allocation.call_count == 1
                assert graph.media_preview_source is None
                assert events == []
                return
            if reconcile != "on_same_publication":
                engine.poll_outputs()
                assert allocation.call_count == 1
                now += 2
                engine.poll_outputs()
                if reconcile in {"exhausted", "exhausted_resize"}:
                    for _ in range(3):
                        now += 2
                        engine.poll_outputs()
                    assert graph.media_preview_source is None
                    attempts = allocation.call_count
                    now += 10
                    engine.poll_outputs()
                    assert allocation.call_count == attempts
                    assert events == [MediaPreviewUnavailableEvent("sess-1", "gen-1", 7)]
        assert graph.media_only_source is media[2]
        if reconcile not in {"exhausted", "exhausted_resize"}:
            assert graph.media_preview_source is previous

        if reconcile == "on_control_loop":
            now += 2
            monkeypatch.setattr("solin.core.scenes.libobs_sidecar.time.monotonic", lambda: now)
            engine.poll_outputs()
        elif reconcile == "exhausted_resize":
            assert _ack_from_envelope(engine.handle(_request("set_window_targets", {
                "window_targets": [target, _window_target(2, bus_id="media_windows")],
            }))).applied
            assert graph.media_preview_source is None
            resize_request = _request("set_window_targets", {
                "window_targets": [{**target, "width": target["width"] + 200}],
            })
            with monkeypatch.context() as failing:
                failing.setattr(_FakeDisplay, "resize", Mock(side_effect=OSError("busy")))
                ack = _ack_from_envelope(engine.handle(resize_request))
                assert ack.failed_target_ids == (target["target_id"],)
                assert graph.media_preview_source is None
            assert _ack_from_envelope(engine.handle(resize_request)).applied
        else:
            assert publish(2).applied
        assert graph.media_preview_source is not None and graph.media_preview_source is not previous
    finally:
        unsubscribe()
        engine.shutdown()


def test_engine_set_window_targets_without_runtime_acks_not_applied():
    engine = LibobsSidecarEngine()
    response = engine.handle(_request("set_window_targets", {"window_targets": []}))
    assert response is not None and response.message_type == "ack"
    assert response.payload["applied"] is False
    assert response.payload["error_code"] == "runtime_unavailable"


# ── camera / color / rtsp sources from the document ──────────────────────────


def test_camera_layer_uses_the_shared_runtime_source_and_is_not_released():
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    graph = LibobsSceneGraph(runtime)
    document = {
        "sources": [
            {"id": "cam1", "type": "local_camera", "name": "Logitech",
             "configuration": {"device_id": "/dev/video0"}}
        ],
        "scenes": [
            {"id": "s", "layers": [
                {"id": "L", "source_id": "cam1", "visible": True,
                 "rect": {"x": 0.25, "y": 0.25, "width": 0.5, "height": 0.5}}]}
        ],
    }

    graph.hydrate(document, {"virtual_camera": "s"})

    # Resolved through the runtime's shared camera cache (not a placeholder).
    assert runtime.camera_sources == [("/dev/video0", "Logitech")]
    assert runtime.sources == []  # no color placeholder created for it

    graph.clear()  # must not try to release the runtime-owned camera source


@pytest.mark.parametrize("mode", [
    {"width": 1920, "height": 1080, "fps_numerator": 30000, "fps_denominator": 1001,
     "media_type": "image/jpeg", "pixel_format": "400", "native_format": ""},
    {"width": 0, "height": 0, "fps_numerator": 0, "fps_denominator": 1,
     "media_type": "", "pixel_format": "", "native_format": ""},
])
def test_camera_document_forwards_full_capture_mode_to_runtime(mode):
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    graph = LibobsSceneGraph(runtime)
    document = {
        "sources": [{"id": "cam", "type": "local_camera", "name": "Camera",
                     "configuration": {"device_id": "device", **mode}}],
        "scenes": [{"id": "s", "layers": [{"id": "L", "source_id": "cam", "visible": True,
                    "rect": {"x": 0, "y": 0, "width": 1, "height": 1}}]}],
    }
    try:
        graph.hydrate(document, {"virtual_camera": "s"})
        assert runtime.camera_modes == [mode]
    finally:
        graph.clear()


@pytest.mark.parametrize("reason", [
    "device_unavailable", "permission_denied", "capability_query_failed",
    "format_unavailable", "ambiguous_format",
])
def test_saved_macos_camera_failure_is_local_and_arrival_rebinds_existing_scenes(monkeypatch, reason):
    import base64

    from solin.core.media.obs_camera_capture import CameraCaptureState
    from solin.core.media.obs_runtime import ObsRuntime
    from solin.core.scenes import avfoundation_camera_discovery as discovery

    runtime = _CompositingRuntime()
    capture = ObsRuntime()
    capture._pylibobs = runtime.ob
    monkeypatch.setattr(capture, "ensure_started", lambda: None)
    monkeypatch.setattr(capture, "watch_camera_video", lambda _source, **values:
        types.SimpleNamespace(state=CameraCaptureState(values["initial_generation"], "starting"), close=lambda: None))
    monkeypatch.setattr(runtime, "camera_source", capture.camera_source)
    monkeypatch.setattr(runtime, "camera_capture_state", capture.camera_capture_state, raising=False)
    monkeypatch.setattr(sys, "platform", "darwin")

    def unavailable(*_args):
        raise discovery.AVFoundationDiscoveryError(reason)

    monkeypatch.setattr(discovery, "resolve_avfoundation_format", unavailable)
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    document = {
        "sources": [
            {"id": "camera", "type": "local_camera", "configuration": {
                "device_id": "saved-camera", "width": 1920, "height": 1080,
                "fps_numerator": 30, "fps_denominator": 1,
                "media_type": "video/x-raw", "pixel_format": "420v", "native_format": "",
            }},
            {"id": "color", "type": "color", "configuration": {"color": "#123456"}},
        ],
        "scenes": [{"id": scene, "layers": [
            {"id": "camera-layer", "source_id": "camera", "visible": True,
             "rect": {"x": 0.25, "y": 0.25, "width": 0.5, "height": 0.5},
             "rotation_degrees": 45, "mirror_x": True, "crop": {"left": 0.1}},
            {"id": "color-layer", "source_id": "color", "visible": True},
        ]} for scene in ("active", "inactive")],
    }
    try:
        ack = engine.handle(_request("hydrate", {
            "document": document, "active_scenes": {"virtual_camera": "active"},
        }))
        assert ack.payload["applied"] and not ack.payload.get("error_code")
        graph = engine._scene_graph
        scenes = tuple(graph._scenes.values())
        placeholders = [graph._layer_items[(scene, "camera-layer")]["item"]
                        for scene in ("active", "inactive")]
        colors = [graph._layer_items[(scene, "color-layer")]["item"]
                  for scene in ("active", "inactive")]
        failed = capture.camera_capture_state("saved-camera")
        assert failed.status == "failed"
        # No unrelated device or stale generation may activate this source.
        assert not engine._reconnect_local_camera("other-device", failed.generation)
        assert not engine._reconnect_local_camera("saved-camera", failed.generation - 1)
        assert all(not item.removed for item in placeholders)
        identity = base64.b64encode(b"1920x1080 30.000-30.000 2 875704438").decode()
        monkeypatch.setattr(discovery, "resolve_avfoundation_format", lambda *_: identity)
        assert engine._reconnect_local_camera("saved-camera", failed.generation)
        assert tuple(graph._scenes.values()) == scenes
        source = capture.camera_source("saved-camera", **{
            key: value for key, value in document["sources"][0]["configuration"].items()
            if key != "device_id"
        })
        for scene, old, color in zip(("active", "inactive"), placeholders, colors, strict=True):
            item = graph._layer_items[(scene, "camera-layer")]["item"]
            assert item.source is source and item is not old and old.removed
            assert item.order_position == old.order_position
            assert item.pos == old.pos and item.bounds == old.bounds
            assert item.rotation == 45 and item.scale == (-1.0, 1.0)
            assert item.crop == (192, 0, 0, 0)
            assert not color.removed
            assert id(old) not in graph._cropped_items
        recovered = capture.camera_capture_state("saved-camera")
        assert recovered.status == "starting" and recovered.generation > failed.generation
        assert not engine._reconnect_local_camera("saved-camera", failed.generation)
    finally:
        engine.shutdown()
        capture._release_camera_sources()


@pytest.fixture
def unavailable_camera_content_graph(monkeypatch):
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    monkeypatch.setattr(runtime, "camera_source", Mock(return_value=None))
    graph = LibobsSceneGraph(runtime)
    document = {
        "sources": [
            {"id": "camera", "type": "local_camera", "configuration": {"device_id": "device"}},
            {"id": "content", "type": "solin_content", "configuration": {}},
        ],
        "scenes": [{"id": "scene", "layers": [
            {"id": "camera-layer", "source_id": "camera",
             "rect": {"x": 0.1, "y": 0.2, "width": 0.5, "height": 0.5},
             "rotation_degrees": 45, "mirror_x": True, "crop": {"left": 0.1}},
            {"id": "content-layer", "source_id": "content"},
        ]}],
    }
    try:
        graph.hydrate(document, {"virtual_camera": "scene"}, object())
        yield graph, runtime
    finally:
        graph.shutdown()


def test_camera_arrival_recovers_retained_output_compositions_and_retires_their_crops(
    unavailable_camera_content_graph,
):
    graph, runtime = unavailable_camera_content_graph
    origin = graph._scenes["scene"]
    original_content = origin.items[1].source
    replacement_content = object()
    with graph.content_presentation(replacement_content) as presentation:
        presentation.commit()
    current = graph._scenes["scene"]
    placeholders = [scene.items[0] for scene in (origin, current)]
    camera = _FakeColorSource("camera", "shared-camera", {"width": 0, "height": 0})
    runtime.camera_source.reset_mock()
    runtime.camera_source.return_value = camera

    assert graph.retry_unavailable_camera("device")
    assert graph.active_scene_source is origin.as_source()
    assert origin.items[1].source is camera
    assert current.items[1].source is camera
    assert origin.items[0].source is original_content
    assert current.items[0].source is replacement_content
    assert runtime.camera_source.call_count == 1
    assert not graph.has_unavailable_camera("device")
    for scene, placeholder in zip((origin, current), placeholders, strict=True):
        item = scene.items[1]
        assert placeholder.removed
        assert item.pos == placeholder.pos and item.bounds == placeholder.bounds
        assert item.rotation == placeholder.rotation and item.scale == placeholder.scale
        assert item.order_position == placeholder.order_position
        assert id(placeholder) not in graph._cropped_items

    camera.width, camera.height = 1920, 1080
    assert graph.refresh_source_crops()
    assert origin.items[1].crop == current.items[1].crop == (192, 0, 0, 0)
    graph.collect_retired_scenes((origin.as_source(),))
    assert origin.released == 0
    retired_item = origin.items[1]
    prepared = graph.prepare("scene", "cut", 0)
    assert graph.take(prepared["token"])
    assert graph.active_scene_source is current.as_source()
    graph.collect_retired_scenes(())
    assert origin.released == 1 and current.released == 0
    assert id(retired_item) not in graph._cropped_items
    assert id(current.items[1]) in graph._cropped_items
    assert graph.refresh_source_crops()


@pytest.mark.parametrize("fault", ["add", "geometry"])
def test_camera_install_failure_recovers_retired_placeholder_after_capture_is_ready(
    unavailable_camera_content_graph, monkeypatch, fault,
):
    from solin.core.media.obs_camera_capture import CameraCaptureState

    graph, runtime = unavailable_camera_content_graph
    origin = graph._scenes["scene"]
    placeholder = origin.items[0]
    with graph.content_presentation(object()) as presentation:
        presentation.commit()
    current = graph._scenes["scene"]
    camera = _FakeColorSource("camera", "shared-camera", {})
    state = [CameraCaptureState(1, "failed", "camera_create_failed")]

    def resolve_camera(*_args, **_kwargs):
        if state[0].generation == 1:
            state[0] = CameraCaptureState(2, "starting")
        return camera

    runtime.camera_source.side_effect = resolve_camera
    monkeypatch.setattr(runtime, "camera_capture_state", lambda _device: state[0], raising=False)
    reconnect = Mock(return_value=False)
    monkeypatch.setattr(runtime, "reconnect_camera", reconnect, raising=False)
    engine = LibobsSidecarEngine()
    engine._runtime = runtime
    engine._scene_graph = graph
    apply_geometry = graph._apply_item_geometry

    def reject_retired_geometry(item, *args):
        apply_geometry(item, *args)
        if item.scene is origin:
            raise RuntimeError("native camera installation failed")

    with monkeypatch.context() as failure:
        if fault == "add":
            failure.setattr(origin, "add", Mock(side_effect=RuntimeError("native camera installation failed")))
        else:
            failure.setattr(graph, "_apply_item_geometry", reject_retired_geometry)
        with pytest.raises(RuntimeError, match="native camera installation failed"):
            engine._reconnect_local_camera("device", 1)
    assert current.items[1].source is camera
    assert origin.items[0] is placeholder and not placeholder.removed
    assert len(origin.items) == 2
    assert graph.has_unavailable_camera("device")
    assert not graph.has_unavailable_camera("other-device")
    assert all(not item.removed for item, _crop, _size in graph._cropped_items.values())

    state[0] = CameraCaptureState(2, "ready", width=1920, height=1080, frame_sequence=1)
    assert engine._reconnect_local_camera("device", 2)
    assert placeholder.removed and origin.items[1].source is camera
    assert state[0].status == "ready"
    reconnect.assert_not_called()
    assert not graph.has_unavailable_camera("device")
    assert not graph.retry_unavailable_camera("device")


def test_color_source_uses_the_configured_color():
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    graph = LibobsSceneGraph(runtime)
    document = {
        "sources": [
            {"id": "c1", "type": "color", "name": "Red", "configuration": {"color": "#FF0000"}}
        ],
        "scenes": [
            {"id": "s", "layers": [
                {"id": "L", "source_id": "c1", "visible": True,
                 "rect": {"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0}}]}
        ],
    }

    graph.hydrate(document, {"virtual_camera": "s"})

    source = runtime.sources[-1]
    assert source.kind == "color_source_v3"
    assert source.settings["color"] == 0xFF0000FF  # 0xAABBGGRR: red in the low byte

    graph.clear()
    assert source.released == 1  # owned → released


def test_rtsp_layer_creates_an_ffmpeg_source():
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    graph = LibobsSceneGraph(runtime)
    document = {
        "sources": [
            {"id": "r1", "type": "rtsp_camera", "name": "Cam",
             "configuration": {"uri": "rtsp://host/stream"}}
        ],
        "scenes": [
            {"id": "s", "layers": [
                {"id": "L", "source_id": "r1", "visible": True,
                 "rect": {"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0}}]}
        ],
    }

    graph.hydrate(document, {"virtual_camera": "s"})

    source = runtime.sources[-1]
    assert source.kind == "ffmpeg_source"
    assert source.settings["is_local_file"] is False
    assert source.settings["input"] == "rtsp://host/stream"
    # The model's defaults: TCP, 200 ms buffer.
    assert source.settings["ffmpeg_options"] == "rtsp_transport=tcp max_delay=200000 allowed_media_types=video"
    # Shown in the preview or a projection without being on an output channel,
    # the camera must still play: activation never comes there.
    assert source.settings["restart_on_activate"] is False
    # No network buffer: the probe-time backlog would trail the room's audio.
    assert source.settings["buffering_mb"] == 0
    assert source.settings["live_video_only"] is True


def test_remote_participant_layers_share_one_source_per_slot():
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    graph = LibobsSceneGraph(runtime)
    layer = {"visible": True, "rect": {"x": 0.0, "y": 0.0, "width": 0.5, "height": 0.5}}
    graph.hydrate({
        "sources": [
            {"id": "p1", "type": "remote_participant", "name": "Remote participant 1",
             "configuration": {"slot": 1}},
            {"id": "p2", "type": "remote_participant", "name": "Remote participant 2",
             "configuration": {"slot": 2}},
        ],
        "scenes": [
            {"id": "solo", "layers": [{"id": "A", "source_id": "p1", **layer}]},
            {"id": "pair", "layers": [{"id": "B", "source_id": "p1", **layer},
                                      {"id": "C", "source_id": "p2", **layer}]},
        ],
    }, {"virtual_camera": "pair"})

    assert [request[0] for request in runtime.rtsp_requests] == ["meeting-video-1", "meeting-video-1", "meeting-video-2"]
    assert set(runtime.rtsp_sources) == {"meeting-video-1", "meeting-video-2"}
    graph.clear()
    assert all(source.released == 0 for source in runtime.rtsp_sources.values())  # runtime-owned


@pytest.mark.parametrize(
    ("configuration", "options"),
    [
        ({"transport": "tcp", "latency_ms": 500}, "rtsp_transport=tcp max_delay=500000 allowed_media_types=video"),
        ({"transport": "udp", "latency_ms": 0}, "rtsp_transport=udp max_delay=0 allowed_media_types=video"),
        ({"transport": "bogus", "latency_ms": "x"}, "rtsp_transport=tcp max_delay=200000 allowed_media_types=video"),
    ],
)
def test_rtsp_layer_forwards_transport_and_network_buffer(configuration, options):
    """An RTSP camera left on FFmpeg's UDP default shows nothing over Wi-Fi."""
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    graph = LibobsSceneGraph(runtime)
    graph.hydrate({
        "sources": [
            {"id": "r1", "type": "rtsp_camera", "name": "Cam",
             "configuration": {"uri": "rtsp://host/stream", **configuration}}
        ],
        "scenes": [
            {"id": "s", "layers": [
                {"id": "L", "source_id": "r1", "visible": True,
                 "rect": {"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0}}]}
        ],
    }, {"virtual_camera": "s"})

    assert runtime.sources[-1].settings["ffmpeg_options"] == options


# Shared idle source is borrowed, rather than recreated per layer/hydrate.
_IDLE_DOC = {
    "sources": [
        {"id": "idle", "type": "solin_content", "name": "Idle screen", "configuration": {}}
    ],
    "scenes": [
        {"id": "default", "layers": [{"id": "l1", "source_id": "idle", "visible": True}]},
        {"id": "custom", "layers": [{"id": "l2", "source_id": "idle", "visible": True}]},
    ],
}


def test_idle_layers_borrow_one_stable_source_across_hydration():
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    shared = _FakeColorSource("scene", "shared-idle", {"width": 1920, "height": 1080})
    graph = LibobsSceneGraph(runtime)
    graph.hydrate(_IDLE_DOC, {"virtual_camera": "default"}, shared)
    assert graph.scene_uses_presentation_source("default")
    assert graph.scene_uses_presentation_source("custom")
    assert all(scene.items[0].source is shared for scene in runtime.scenes)
    graph.hydrate(_IDLE_DOC, {"virtual_camera": "custom"}, shared)
    assert not shared.released
    graph.clear()
    assert not shared.released


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("visible", [True, False])
def test_idle_demand_index_follows_composed_visible_layers_and_nested_references(enabled, visible):
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    shared = _FakeColorSource("scene", "shared-idle", {"width": 1920, "height": 1080})
    graph = LibobsSceneGraph(runtime)
    document = {
        "sources": [
            {"id": "idle", "type": "solin_content", "enabled": enabled, "configuration": {}},
            {
                "id": "nested",
                "type": "scene_reference",
                "enabled": enabled,
                "configuration": {"target_scene_id": "child"},
            },
        ],
        "scenes": [
            {
                "id": "child",
                "layers": [{"id": "idle-layer", "source_id": "idle", "visible": visible}],
            },
            {"id": "parent", "layers": [{"id": "reference", "source_id": "nested"}]},
            {
                "id": "hidden-parent",
                "layers": [{"id": "hidden-reference", "source_id": "nested", "visible": False}],
            },
        ],
    }
    try:
        graph.hydrate(document, {"virtual_camera": "parent"}, shared)
        assert graph.scene_uses_presentation_source("child") is visible
        assert graph.scene_uses_presentation_source("parent") is visible
        assert not graph.scene_uses_presentation_source("hidden-parent")
        assert bool(runtime.scenes[0].items) is visible
        if visible:
            assert runtime.scenes[0].items[0].source is shared
            assert runtime.scenes[1].items[0].source == runtime.scenes[0].as_source()
    finally:
        graph.clear()
    assert not shared.released


def test_idle_demand_index_ignores_unavailable_idle_producer_and_its_ancestors():
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    graph = LibobsSceneGraph(runtime)
    try:
        graph.hydrate(
            {
                "sources": [
                    {"id": "idle", "type": "solin_content", "configuration": {}},
                    {
                        "id": "reference",
                        "type": "scene_reference",
                        "configuration": {"target_scene_id": "child"},
                    },
                ],
                "scenes": [
                    {"id": "child", "layers": [{"id": "idle-layer", "source_id": "idle"}]},
                    {"id": "parent", "layers": [{"id": "nested-layer", "source_id": "reference"}]},
                ],
            },
            {"virtual_camera": "parent"},
        )
        assert runtime.scenes[0].items  # unavailable idle has a visible placeholder
        assert not graph.scene_uses_presentation_source("child")
        assert not graph.scene_uses_presentation_source("parent")
    finally:
        graph.clear()


def test_idle_updates_are_acknowledged_independently_of_the_scene_graph():
    from solin.core.scenes.idle import IdleScreenState
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    updates = []
    engine._idle_source = types.SimpleNamespace(
        admit=lambda _state: None,
        apply=lambda state, deadline: updates.append(state), set_demand=lambda _demand: None,
    )
    state = IdleScreenState(revision=1, media_path="idle.mp4")
    request = replace(
        _request("set_idle_screen", {"idle_screen": state.to_record()}),
        deadline_monotonic_ms=int(time.monotonic() * 1000) + 1000,
    )
    response = engine.handle(request)
    assert _ack_from_envelope(response).applied
    assert updates == [state]
    assert runtime.scenes == []
    engine._idle_source = None
    engine.shutdown()


# ── live layer geometry (preview_layer_geometry, no re-hydrate) ──────────────


def test_crop_survives_hydration_live_edit_and_content_replacement():
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    graph = LibobsSceneGraph(runtime)
    layer = {
        "id": "L", "source_id": "solin.content.current", "fit_mode": "cover",
        "rect": {"x": 0.2, "y": 0.1, "width": 0.5, "height": 0.5},
        "crop": {"left": 0.1, "top": 0.2, "right": 0.3, "bottom": 0.1},
    }
    source = _FakeColorSource("content", "first", {"width": 1280, "height": 720})
    graph.hydrate(
        {
            "sources": [{"id": "solin.content.current", "type": "solin_content"}],
            "scenes": [{"id": "s", "layers": [layer]}],
        },
        {},
        source,
    )
    scene = runtime.scenes[0]
    assert scene.items[0].crop == (128, 144, 384, 72)
    assert scene.items[0].crop_to_bounds is True

    updated = dict(layer, rect={"x": 0.1, "y": 0.2, "width": 0.7, "height": 0.6},
                   crop={"left": 0.25, "top": 0.0, "right": 0.0, "bottom": 0.25})
    assert graph.apply_layer_geometry("s", "L", updated)
    assert scene.items[0].crop == (320, 0, 0, 180)
    replacement = _FakeColorSource("content", "second", {"width": 1920, "height": 1080})
    with graph.content_presentation(replacement) as prepared:
        prepared.commit()
    item = graph._scenes["s"].items[0]
    assert item.crop == (480, 0, 0, 270)
    assert item.pos == pytest.approx((864, 540))
    assert item.bounds == pytest.approx((1344, 648))
    assert graph.apply_layer_geometry("s", "L", dict(updated, crop={}))
    assert item.crop == (0, 0, 0, 0)
    graph.shutdown()


def test_sidecar_does_not_discard_crop_in_live_geometry_request():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    engine.handle(_request("hydrate", {"document": _GEOMETRY_DOC, "active_scenes": {}}))
    item = runtime.scenes[0].items[0]
    ack = _ack_from_envelope(engine.handle(_request("preview_layer_geometry", {
        "scene_id": "s1", "layer": {"id": "L1", "rect": {}, "crop": {"left": 0.25}},
    })))
    assert ack.applied
    assert item.crop == (240, 0, 0, 0)
    engine.shutdown()


@pytest.mark.parametrize("geometry", [
    {"crop": {"left": 0.6, "right": 0.5}},
    {"crop": {"top": float("nan")}},
    {"rect": {"x": 0, "y": 0, "width": 0, "height": 1}},
])
def test_invalid_live_crop_or_rect_is_rejected_without_mutating_the_item(geometry):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    engine.handle(_request("hydrate", {"document": _GEOMETRY_DOC, "active_scenes": {}}))
    item = runtime.scenes[0].items[0]
    before = (item.pos, item.bounds, item.crop)
    ack = _ack_from_envelope(engine.handle(_request("preview_layer_geometry", {
        "scene_id": "s1", "layer": {"id": "L1", **geometry},
    })))
    assert not ack.applied
    assert ack.error_code == "invalid_layer_geometry"
    assert (item.pos, item.bounds, item.crop) == before
    engine.shutdown()


def test_normalized_crop_tracks_late_and_changed_source_dimensions():
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    graph = LibobsSceneGraph(runtime)
    source = _FakeColorSource("content", "loading", {"width": 0, "height": 0})
    layer = {"id": "L", "source_id": "solin.content.current", "crop": {"left": 0.25}}
    graph.hydrate(
        {
            "sources": [{"id": "solin.content.current", "type": "solin_content"}],
            "scenes": [{"id": "s", "layers": [layer]}],
        },
        {},
        source,
    )
    item = runtime.scenes[0].items[0]
    source.width, source.height = 1280, 720
    for callback in runtime.render_callbacks:
        callback(1920, 1080)
    assert item.crop == (320, 0, 0, 0)
    source.width, source.height = 640, 480
    for callback in runtime.render_callbacks:
        callback(1920, 1080)
    assert item.crop == (160, 0, 0, 0)
    updates = item.crop_updates
    for callback in runtime.render_callbacks:
        callback(1920, 1080)
    assert item.crop_updates == updates
    assert item.deferred_updates == 0
    graph.shutdown()
    assert runtime.render_callbacks == []


@pytest.mark.parametrize("rotation", [0.0, 90.0, -45.0])
def test_geometry_keeps_the_center_pivot_and_resets_mirror_and_cover(rotation):
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    graph = LibobsSceneGraph(runtime)
    layer = {
        "id": "L", "rect": {"x": 0.2, "y": 0.1, "width": 0.4, "height": 0.6},
        "rotation_degrees": rotation, "mirror_x": True, "mirror_y": True,
        "crop": {"left": 0.1, "right": 0.2}, "fit_mode": "cover",
    }
    graph.hydrate(
        {
            "sources": [{"id": "solin.content.current", "type": "solin_content"}],
            "scenes": [{"id": "s", "layers": [layer]}],
        },
        {},
    )
    item = runtime.scenes[0].items[0]
    assert item.pos == pytest.approx((768, 432))
    assert item.alignment == 0
    assert item.rotation == rotation
    assert item.scale == (-1, -1)
    assert item.crop == (77, 0, 154, 0)
    assert item.crop_to_bounds is True
    assert graph.apply_layer_geometry("s", "L", dict(
        layer, mirror_x=False, mirror_y=False, rotation_degrees=0, fit_mode="contain", crop={},
    ))
    assert item.scale == (1, 1)
    assert item.rotation == 0
    assert item.crop == (0, 0, 0, 0)
    assert item.crop_to_bounds is False
    graph.shutdown()


def test_crop_rounding_leaves_a_visible_pixel_and_clear_drops_old_items():
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    graph = LibobsSceneGraph(runtime)
    source = _FakeColorSource("content", "tiny", {"width": 2, "height": 2})
    layer = {"id": "L", "source_id": "solin.content.current",
             "crop": {"left": 0.49, "right": 0.49, "top": 0.49, "bottom": 0.49}}
    document = {
        "sources": [{"id": "solin.content.current", "type": "solin_content"}],
        "scenes": [{"id": "s", "layers": [layer]}],
    }
    graph.hydrate(document, {}, source)
    item = runtime.scenes[0].items[0]
    assert item.crop == (1, 1, 0, 0)
    graph.clear()
    updates = item.crop_updates
    source.width, source.height = 1920, 1080
    for callback in runtime.render_callbacks:
        callback(1920, 1080)
    assert item.crop_updates == updates
    graph.hydrate(document, {}, source)
    assert len(runtime.render_callbacks) == 1
    graph.shutdown()


@pytest.mark.parametrize("prepared", [True, False])
def test_readback_prepares_geometry_inside_the_graphics_context(monkeypatch, prepared):
    from solin.core.media import obs_source_render

    calls = []

    def prepare():
        assert calls == ["enter"]
        calls.append("prepare")
        return prepared

    def fail_allocation(*_args):
        calls.append("allocate")
        raise RuntimeError("synthetic allocation failure")

    library = types.SimpleNamespace(
        obs_enter_graphics=lambda: calls.append("enter"),
        obs_leave_graphics=lambda: calls.append("leave"),
        gs_texrender_create=fail_allocation,
    )
    monkeypatch.setattr(obs_source_render, "_bind", lambda: (None, library))
    monkeypatch.setattr(obs_source_render, "_texrender", None)
    render = obs_source_render.resolve_render_source_to_bgra(before_render=prepare)
    assert render(types.SimpleNamespace(_ptr=object()), 640, 360,
                  canvas_width=1920, canvas_height=1080) is None
    assert calls == (["enter", "prepare", "allocate", "leave"] if prepared
                     else ["enter", "prepare", "leave"])


def test_readback_cannot_invert_a_native_callback_and_competing_graphics_owner():
    import subprocess
    import textwrap

    # A subprocess bounds a broken lock order without leaving blocked threads in
    # the test runner. libobs's graphics mutex is recursive on its owning thread.
    script = textwrap.dedent("""
        import threading
        from types import SimpleNamespace
        from solin.core.media import obs_source_render as rendering

        graphics = threading.RLock()
        held = threading.Event()
        contender = threading.Event()
        callback_done = threading.Event()
        worker_done = threading.Event()

        def enter():
            if threading.current_thread().name == 'competing-readback':
                contender.set()
            graphics.acquire()

        library = SimpleNamespace(obs_enter_graphics=enter, obs_leave_graphics=graphics.release,
                                  gs_texrender_create=lambda *_args: None)
        rendering._bind = lambda: (None, library)
        rendering._texrender = None
        source = SimpleNamespace(_ptr=object())

        def render():
            rendering.render_source_to_bgra(source, 16, 16, canvas_width=16, canvas_height=16)

        def callback():
            with graphics:
                held.set()
                assert contender.wait(2)
                render()
            callback_done.set()

        def worker():
            assert held.wait(2)
            render()
            worker_done.set()

        threading.Thread(target=callback, daemon=True, name='native-render-callback').start()
        threading.Thread(target=worker, daemon=True, name='competing-readback').start()
        assert callback_done.wait(2), 'Readback lock inverts native graphics ownership'
        assert worker_done.wait(2)
    """)
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[2],
        capture_output=True, text=True, timeout=10, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_crop_refresh_reports_contention_and_retries_without_blocking_graphics():
    from threading import Thread

    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    graph = LibobsSceneGraph(runtime)
    source = _FakeColorSource("content", "loading", {"width": 0, "height": 0})
    layer = {"id": "L", "source_id": "solin.content.current", "crop": {"left": 0.25}}
    graph.hydrate(
        {
            "sources": [{"id": "solin.content.current", "type": "solin_content"}],
            "scenes": [{"id": "s", "layers": [layer]}],
        },
        {},
        source,
    )
    try:
        source.width, source.height = 1280, 720
        results = []
        with graph._crop_lock:
            worker = Thread(target=lambda: results.append(graph.refresh_source_crops()), daemon=True)
            worker.start()
            worker.join(timeout=1)
            assert not worker.is_alive()
            assert results == [False]
            assert runtime.scenes[0].items[0].crop == (0, 0, 0, 0)
        assert graph.refresh_source_crops() is True
        assert runtime.scenes[0].items[0].crop == (320, 0, 0, 0)
    finally:
        graph.shutdown()


_GEOMETRY_DOC = {
    "scenes": [
        {"id": "s1", "layers": [
            {"id": "L1", "source_id": "", "visible": True,
             "rect": {"x": 0.0, "y": 0.0, "width": 0.5, "height": 0.5}},
        ]},
    ],
}


def test_apply_layer_geometry_updates_the_live_item_without_rebuild():
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    graph = LibobsSceneGraph(runtime)
    graph.hydrate(_GEOMETRY_DOC, {"virtual_camera": "s1"})
    scene = next(s for s in runtime.scenes if s.name == "solin-scene-s1")
    item = scene.items[0]
    before = (item.pos, item.bounds)

    assert graph.apply_layer_geometry(
        "s1", "L1", {"rect": {"x": 0.25, "y": 0.25, "width": 1.0, "height": 1.0}}
    ) is True
    assert (item.pos, item.bounds) != before  # transformed in place
    assert scene.items[0] is item  # same item — not rebuilt

    assert graph.apply_layer_geometry("s1", "missing", {}) is False


def test_engine_preview_layer_geometry_applies_live_and_acks():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    engine.handle(_request("hydrate", {
        "document": _GEOMETRY_DOC, "active_scenes": {"virtual_camera": "s1"},
    }))
    scene = next(s for s in runtime.scenes if s.name == "solin-scene-s1")
    item = scene.items[0]
    before = item.pos

    ack = _ack_from_envelope(engine.handle(_request("preview_layer_geometry", {
        "scene_id": "s1",
        "layer": {"id": "L1", "source_id": "",
                  "rect": {"x": 0.5, "y": 0.5, "width": 0.4, "height": 0.4}},
    })))
    assert ack.applied is True
    assert item.pos != before  # applied live, no new item
    assert scene.items[0] is item


def test_engine_preview_layer_geometry_rejects_an_unbuilt_layer():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    engine.handle(_request("hydrate", {
        "document": _GEOMETRY_DOC, "active_scenes": {"virtual_camera": "s1"},
    }))
    ack = _ack_from_envelope(engine.handle(_request("preview_layer_geometry", {
        "scene_id": "s1", "layer": {"id": "missing", "rect": {}},
    })))
    assert ack.applied is False and ack.error_code == "unknown_layer"


# ── transitions (prepare_scene / take_prepared) ──────────────────────────────


_TWO_SCENE_DOC = {"scenes": [{"id": "a", "layers": []}, {"id": "b", "layers": []}]}


@pytest.fixture
def two_scene_wire_document():
    from solin.core.scenes.engine import scene_engine_document_record
    from solin.core.scenes.model import (
        CONTENT_SOURCE_ID,
        DELIVERY_BUSES,
        NO_SIGNAL_SOURCE_ID,
        AutomationMap,
        ColorSourceConfig,
        OutputRoute,
        SceneDefinition,
        SceneDocument,
        SolinContentConfig,
        SourceDefinition,
        SourceKind,
    )

    document = SceneDocument(
        document_id="transition-test",
        revision=0,
        sources=(
            SourceDefinition(
                CONTENT_SOURCE_ID, SourceKind.SOLIN_CONTENT, "Content", SolinContentConfig()
            ),
            SourceDefinition(
                NO_SIGNAL_SOURCE_ID, SourceKind.COLOR, "No signal", ColorSourceConfig()
            ),
        ),
        scenes=(SceneDefinition("a", "A"), SceneDefinition("b", "B")),
        outputs=tuple(OutputRoute(bus_id) for bus_id in DELIVERY_BUSES),
        automation=tuple(AutomationMap(bus_id, ()) for bus_id in DELIVERY_BUSES),
    )
    record = scene_engine_document_record(document)
    assert "transition_policy" not in record
    return record


def _graph_on_scene_a():
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    graph = LibobsSceneGraph(runtime)
    graph.hydrate(_TWO_SCENE_DOC, {"virtual_camera": "a"})
    return runtime, graph


def test_prepare_and_take_dissolve_swaps_transition_and_animates():
    runtime, graph = _graph_on_scene_a()
    assert runtime.channels[0].current_source == "scene-source:solin-scene-a"

    result = graph.prepare("b", "dissolve", 500)
    assert result is not None and result["fallback_applied"] is False
    assert graph.take(result["token"]) is True

    transition = runtime.channels[0]  # dissolve != cut → swapped
    assert transition.kind == "fade_transition"
    assert transition.starts[-1] == ("scene-source:solin-scene-b", 500)


@pytest.mark.parametrize("bus_id", ["virtual_camera", "media_windows"])
@pytest.mark.parametrize("kind", ["cut", "dissolve", "fade_to_black"])
def test_live_prepare_and_take_borrow_preprimed_transition_resources(
    monkeypatch,
    bus_id,
    kind,
    two_scene_wire_document,
):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    engine.handle(
        _request(
            "hydrate",
            {
                "document": two_scene_wire_document,
                "active_scenes": {"virtual_camera": "a", "media_windows": "a"},
            },
        )
    )
    route = engine._projection_route
    live_program = runtime.channels[0]
    live_projection = route._transition
    resources = tuple(runtime.transitions)
    assert len(resources) == 8

    def unexpected_creation(*_args, **_kwargs):
        raise AssertionError("Live Prepare and Take must not allocate a native transition")

    monkeypatch.setattr(runtime.ob.Transition, "create", unexpected_creation)
    monkeypatch.setattr(_FakeTransition, "set_size", unexpected_creation)

    prepared = engine.handle(
        _request(
            "prepare_scene",
            {
                "bus_id": bus_id,
                "scene_id": "b",
                "transition": {"kind": kind, "duration_ms": 0 if kind == "cut" else 350},
            },
        )
    )

    assert prepared.message_type == "scene_prepared"
    assert tuple(runtime.transitions) == resources
    assert runtime.channels[0] is live_program
    assert route._transition is live_projection
    assert live_program.current_source == "scene-source:solin-scene-a"
    assert live_projection.current_source == "scene-source:solin-scene-a"

    taken = engine.handle(
        _request(
            "take_prepared",
            {
                "bus_id": bus_id,
                "scene_id": "b",
                "preparation_token": prepared.payload["preparation_token"],
            },
        )
    )
    assert _ack_from_envelope(taken).applied
    assert tuple(runtime.transitions) == resources
    if bus_id == "virtual_camera":
        assert runtime.channels[0].current_source == "scene-source:solin-scene-b"
        assert route._transition is live_projection
        assert live_projection.current_source == "scene-source:solin-scene-a"
    else:
        assert route._transition.current_source == "scene-source:solin-scene-b"
        assert runtime.channels[0] is live_program
        assert live_program.current_source == "scene-source:solin-scene-a"
    assert all(transition.released == 0 for transition in runtime.transitions)
    selected = runtime.channels[0] if bus_id == "virtual_camera" else route._transition
    assert selected.kind == {
        "cut": "cut_transition", "dissolve": "fade_transition",
        "fade_to_black": "fade_to_color_transition",
    }[kind]
    assert selected.starts[-1] == ("scene-source:solin-scene-b", 0 if kind == "cut" else 350)
    assert selected.start_modes[-1] == 0  # OBS_TRANSITION_MODE_AUTO
    engine.shutdown()
    assert all(transition.released == 1 for transition in runtime.transitions)


def test_hydration_primes_both_outputs_before_program_activation(
    monkeypatch, two_scene_wire_document,
):
    from solin.core.scenes.libobs_transitions import TRANSITION_SOURCE_IDS

    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    set_channel = runtime.set_channel_source
    primed = []

    def observe_activation(channel, source):
        if source is not None:
            primed.append({transition.name: transition.size for transition in runtime.transitions})
        set_channel(channel, source)

    monkeypatch.setattr(runtime, "set_channel_source", observe_activation)
    ack = engine.handle(
        _request(
            "hydrate",
            {
                "document": two_scene_wire_document,
                "active_scenes": {"virtual_camera": "a", "media_windows": "a"},
            },
        )
    )
    assert _ack_from_envelope(ack).applied
    assert primed == [{
        f"{prefix}-{kind}": (runtime.video.width, runtime.video.height)
        for prefix in ("solin-transition", "solin-projection")
        for kind in TRANSITION_SOURCE_IDS
    }]
    engine.shutdown()


@pytest.mark.parametrize("bus_id", ["virtual_camera", "media_windows"])
@pytest.mark.parametrize("failure_stage", ["create", "size"])
@pytest.mark.parametrize("retry", [False, True])
def test_transition_priming_failure_aborts_activation_cleans_up_and_allows_retry(
    request,
    monkeypatch,
    bus_id,
    failure_stage,
    retry,
    two_scene_wire_document,
):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)

    def close_engine():
        engine.shutdown()
        engine.shutdown()
        assert all(transition.released == 1 for transition in runtime.transitions)
        assert all(scene.released == 1 for scene in runtime.scenes)

    request.addfinalizer(close_engine)
    engine.handle(_request("hello"))
    hydrate_payload = {
        "document": two_scene_wire_document,
        "active_scenes": {"virtual_camera": "a", "media_windows": "a"},
    }
    payload = {
        "bus_id": bus_id,
        "scene_id": "b",
        "transition": {"kind": "dissolve", "duration_ms": 350},
    }

    prefix = "solin-transition" if bus_id == "virtual_camera" else "solin-projection"
    failed_name = f"{prefix}-dissolve"
    create = runtime.ob.Transition.create
    set_size = _FakeTransition.set_size

    def fail_creation(kind, name, settings):
        if name == failed_name:
            raise RuntimeError("Synthetic native creation failure")
        return create(kind, name, settings)

    def fail_size(transition, width, height):
        if transition.name == failed_name:
            raise RuntimeError("Synthetic native sizing failure")
        set_size(transition, width, height)

    with monkeypatch.context() as patch:
        if failure_stage == "create":
            patch.setattr(runtime.ob.Transition, "create", fail_creation)
        else:
            patch.setattr(_FakeTransition, "set_size", fail_size)
        ack = _ack_from_envelope(engine.handle(_request("hydrate", hydrate_payload)))

    assert not ack.applied and ack.error_code == "hydrate_failed"
    assert engine._scene_graph._pending == {}
    assert runtime.channels == {}
    assert engine._projection_route._transition is None
    retained = tuple(transition for transition in runtime.transitions if transition.released == 0)
    assert len(retained) == (1 if bus_id == "virtual_camera" else 5)
    if failure_stage == "size":
        assert runtime.transitions[-1].released == 1

    native_calls = []

    def unexpected_creation(*_args, **_kwargs):
        native_calls.append("create")
        raise AssertionError("Live Prepare must not retry failed native priming")

    def unexpected_sizing(*_args, **_kwargs):
        native_calls.append("set_size")
        raise AssertionError("Live Prepare must not resize a native transition")

    with monkeypatch.context() as patch:
        patch.setattr(runtime.ob.Transition, "create", unexpected_creation)
        patch.setattr(_FakeTransition, "set_size", unexpected_sizing)
        rejected = engine.handle(_request("prepare_scene", payload))
    assert native_calls == []
    assert rejected.message_type == "error"
    assert rejected.payload["error_code"] == "transition_unavailable"
    assert engine._scene_graph._pending == {}
    assert runtime.channels == {}
    assert engine._projection_route._transition is None

    if retry:
        assert _ack_from_envelope(engine.handle(_request("hydrate", hydrate_payload))).applied
        ready = tuple(transition for transition in runtime.transitions if transition.released == 0)
        assert len(ready) == 8
        assert all(transition in ready for transition in retained)
        assert runtime.channels[0].current_source == "scene-source:solin-scene-a"
        assert engine._projection_route._transition.current_source == "scene-source:solin-scene-a"
        assert engine.handle(_request("prepare_scene", payload)).message_type == "scene_prepared"


def test_repeated_transition_kinds_reuse_resources_and_rehydrate_drops_scene_refs(
    monkeypatch, two_scene_wire_document,
):
    from solin.core.scenes.libobs_transitions import TRANSITION_SOURCE_IDS

    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    payload = {
        "document": two_scene_wire_document,
        "active_scenes": {"virtual_camera": "a", "media_windows": "a"},
    }
    assert _ack_from_envelope(engine.handle(_request("hydrate", payload))).applied
    resources = tuple(runtime.transitions)
    assert len(resources) == 8

    def unexpected_creation(*_args, **_kwargs):
        raise AssertionError("Prepared transitions must remain reusable until shutdown")

    monkeypatch.setattr(runtime.ob.Transition, "create", unexpected_creation)
    monkeypatch.setattr(_FakeTransition, "set_size", unexpected_creation)
    for index, kind in enumerate(tuple(TRANSITION_SOURCE_IDS) * 3):
        for bus_id in ("virtual_camera", "media_windows"):
            scene_id = "b" if index % 2 == 0 else "a"
            prepared = engine.handle(
                _request(
                    "prepare_scene",
                    {
                        "bus_id": bus_id,
                        "scene_id": scene_id,
                        "transition": {"kind": kind, "duration_ms": 0 if kind == "cut" else 350},
                    },
                )
            )
            taken = engine.handle(
                _request(
                    "take_prepared",
                    {
                        "bus_id": bus_id,
                        "scene_id": scene_id,
                        "preparation_token": prepared.payload["preparation_token"],
                    },
                )
            )
            assert _ack_from_envelope(taken).applied
    assert tuple(runtime.transitions) == resources
    assert all(transition.released == 0 for transition in resources)

    assert _ack_from_envelope(engine.handle(_request("hydrate", payload))).applied

    assert tuple(runtime.transitions) == resources
    assert all(
        transition.current_source is None
        for transition in resources
        if transition.kind != "cut_transition"
    )
    engine.shutdown()
    engine.shutdown()
    assert all(transition.released == 1 for transition in resources)


def test_cut_take_reuses_the_cut_transition():
    runtime, graph = _graph_on_scene_a()
    result = graph.prepare("b", "cut", 0)
    assert graph.take(result["token"]) is True
    transition = runtime.channels[0]
    assert transition.kind == "cut_transition"  # same kind → not swapped
    assert transition.starts[-1] == ("scene-source:solin-scene-b", 0)


def test_prepare_unknown_scene_returns_none():
    _runtime, graph = _graph_on_scene_a()
    assert graph.prepare("missing", "cut", 0) is None


def test_prepare_unknown_kind_falls_back_to_cut():
    _runtime, graph = _graph_on_scene_a()
    result = graph.prepare("b", "sparkle", 0)
    assert result is not None
    assert result["fallback_applied"] is True
    assert result["kind"] == "cut"


def test_take_unknown_token_returns_false():
    _runtime, graph = _graph_on_scene_a()
    assert graph.take("prep-999") is False


def test_discard_drops_pending_without_moving_the_program():
    runtime, graph = _graph_on_scene_a()
    assert graph._active_scene_id == "a"
    result = graph.prepare("b", "cut", 0)
    assert graph.discard(result["token"]) is True
    # the program channel is untouched — discard does not animate a take
    assert graph._active_scene_id == "a"
    assert runtime.channels[0].current_source == "scene-source:solin-scene-a"
    # the token is consumed, so a later take of it is a no-op
    assert graph.take(result["token"]) is False


def test_discard_unknown_token_returns_false():
    _runtime, graph = _graph_on_scene_a()
    assert graph.discard("prep-999") is False


def test_cancel_all_drops_pending_preparations():
    _runtime, graph = _graph_on_scene_a()
    result = graph.prepare("b", "cut", 0)
    graph.cancel_all()
    assert graph.take(result["token"]) is False


def test_engine_prepare_then_take_scene():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    engine.handle(_request("hydrate", {"document": _TWO_SCENE_DOC,
                                       "active_scenes": {"virtual_camera": "a"}}))

    prepared = engine.handle(_request("prepare_scene", {
        "bus_id": "virtual_camera", "scene_id": "b",
        "transition": {"kind": "dissolve", "duration_ms": 300},
        "content_media_epoch": None,
    }))
    assert prepared is not None and prepared.message_type == "scene_prepared"
    assert prepared.payload["fallback_applied"] is False
    token = prepared.payload["preparation_token"]

    taken = engine.handle(_request("take_prepared", {
        "bus_id": "virtual_camera", "scene_id": "b", "preparation_token": token,
    }))
    assert taken is not None and taken.message_type == "ack"
    assert taken.payload["applied"] is True
    assert runtime.channels[0].starts[-1] == ("scene-source:solin-scene-b", 300)


def _engine_hydrated_on_a_with_fake_preview():
    """Engine hydrated with all buses on scene 'a' and a recording preview egress."""
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    fake = _FakePreviewEgress()
    engine._preview_egress = fake
    engine.handle(_request("hydrate", {
        "document": _TWO_SCENE_DOC,
        "active_scenes": {"media_windows": "a", "virtual_camera": "a", "editor": "a"},
    }))
    return runtime, engine, fake


def test_engine_editor_take_repoints_preview_without_moving_program():
    # Selecting a scene in the editor takes the EDITOR channel. That must move the
    # editor preview to the new scene while leaving the program (and thus the
    # virtual camera) on its own scene. The editor has its own channel precisely so
    # it can never move a delivery output.
    runtime, engine, fake = _engine_hydrated_on_a_with_fake_preview()
    assert engine._scene_graph._active_scene_id == "a"

    prepared = engine.handle(_request("prepare_scene", {
        "bus_id": "editor", "scene_id": "b",
        "transition": {"kind": "cut", "duration_ms": 0},
    }))
    token = prepared.payload["preparation_token"]
    taken = engine.handle(_request("take_prepared", {
        "bus_id": "editor", "scene_id": "b", "preparation_token": token,
    }))
    assert _ack_from_envelope(taken).applied is True
    # the editor preview now renders scene b …
    assert fake.sources[-1] == "scene-source:solin-scene-b"
    # … but the program channel is untouched (still scene a) and no take animated
    assert engine._scene_graph._active_scene_id == "a"
    assert runtime.channels[0].current_source == "scene-source:solin-scene-a"
    assert token not in engine._scene_graph._pending


def test_engine_program_take_moves_program_and_leaves_preview_untouched():
    runtime, engine, fake = _engine_hydrated_on_a_with_fake_preview()
    fake.sources.clear()

    prepared = engine.handle(_request("prepare_scene", {
        "bus_id": "virtual_camera", "scene_id": "b",
        "transition": {"kind": "cut", "duration_ms": 0},
    }))
    token = prepared.payload["preparation_token"]
    taken = engine.handle(_request("take_prepared", {
        "bus_id": "virtual_camera", "scene_id": "b", "preparation_token": token,
    }))
    assert _ack_from_envelope(taken).applied is True
    # the program moved …
    assert engine._scene_graph._active_scene_id == "b"
    assert runtime.channels[0].starts[-1] == ("scene-source:solin-scene-b", 0)
    # … and a program take does not re-point the editor preview egress
    assert fake.sources == []


def test_engine_media_windows_take_unknown_token_errors_and_keeps_preview():
    _runtime, engine, fake = _engine_hydrated_on_a_with_fake_preview()
    fake.sources.clear()
    ack = _ack_from_envelope(engine.handle(_request("take_prepared", {
        "bus_id": "editor", "scene_id": "b", "preparation_token": "prep-999",
    })))
    assert ack.applied is False and ack.error_code == "unknown_preparation"
    assert fake.sources == []  # nothing re-pointed on an unknown token


def test_engine_prepare_unknown_scene_errors():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    engine.handle(_request("hydrate", {"document": _TWO_SCENE_DOC,
                                       "active_scenes": {"virtual_camera": "a"}}))
    response = engine.handle(_request("prepare_scene", {
        "bus_id": "virtual_camera", "scene_id": "nope",
        "transition": {"kind": "cut", "duration_ms": 0},
    }))
    assert response is not None and response.message_type == "error"
    assert response.payload["error_code"] == "unknown_scene"


def test_engine_cancel_preparation_is_a_silent_notification():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    engine.handle(_request("hydrate", {"document": _TWO_SCENE_DOC,
                                       "active_scenes": {"virtual_camera": "a"}}))
    assert engine.handle(_request("cancel_preparation", {"cancelled_request_id": "x"})) is None


# ── virtual camera (virtual_camera bus output) ───────────────────────────────


def test_virtual_camera_starts_and_stops_the_output(monkeypatch):
    # These assertions describe the v4l2 backend (an obs "virtualcam_output"). On
    # Windows start() dispatches to the DirectShow broker instead and creates no obs
    # output, so pin the platform to keep this covering one backend on every host.
    monkeypatch.setattr(sys, "platform", "linux")
    from solin.core.scenes.libobs_virtual_camera import LibobsVirtualCamera

    runtime = _CompositingRuntime()
    vcam = LibobsVirtualCamera(runtime)

    assert vcam.start() is True
    assert vcam.active is True
    output = runtime.outputs[-1]
    assert output.kind == "virtualcam_output"
    assert output.name == "Solin Virtual Camera"
    assert output.media == ("main-video", "main-audio")  # mirrors the main mix
    assert output.started == 1

    assert vcam.start() is True  # idempotent
    assert output.started == 1

    vcam.stop()
    assert output.stopped == 1 and output.released == 1
    assert vcam.active is False


def test_virtual_camera_unavailable_when_output_kind_missing():
    from solin.core.scenes.libobs_virtual_camera import LibobsVirtualCamera

    runtime = _CompositingRuntime()
    runtime.output_types = []  # e.g. Windows with the bundled plugins only

    vcam = LibobsVirtualCamera(runtime)
    assert vcam.start() is False
    assert vcam.active is False
    assert runtime.outputs == []


def test_engine_set_output_enabled_toggles_the_virtual_camera(monkeypatch):
    # These assertions describe the v4l2 backend (an obs "virtualcam_output"). On
    # Windows start() dispatches to the DirectShow broker instead and creates no obs
    # output, so pin the platform to keep this covering one backend on every host.
    monkeypatch.setattr(sys, "platform", "linux")
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))

    on = engine.handle(_request("set_output_enabled", {"bus_id": "virtual_camera", "enabled": True}))
    assert on is not None and on.message_type == "ack" and on.payload["applied"] is True
    assert runtime.outputs[-1].started == 1

    off = engine.handle(_request("set_output_enabled", {"bus_id": "virtual_camera", "enabled": False}))
    assert off is not None and off.payload["applied"] is True
    assert runtime.outputs[-1].stopped == 1


def test_engine_hydrate_restores_the_virtual_camera_output(monkeypatch):
    # These assertions describe the v4l2 backend (an obs "virtualcam_output"). On
    # Windows start() dispatches to the DirectShow broker instead and creates no obs
    # output, so pin the platform to keep this covering one backend on every host.
    monkeypatch.setattr(sys, "platform", "linux")
    # A restart brings up a fresh sidecar with the vcam stopped, while the app's
    # output cache still reads "enabled" so it never re-sends set_output_enabled.
    # Hydrate carries output_enabled, so it must restart the vcam itself — the
    # meeting's program output comes back on its own after a restart.
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))

    engine.handle(_request("hydrate", {
        "document": _MEDIA_DOC,
        "active_scenes": {"media_windows": "s1", "virtual_camera": "s1"},
        "output_enabled": {"virtual_camera": True},
    }))
    assert runtime.outputs[-1].started == 1

    # Idempotent: a structural-edit re-hydrate with the vcam already on must not
    # restart it (no flicker mid-meeting).
    before = len(runtime.outputs)
    engine.handle(_request("hydrate", {
        "document": _MEDIA_DOC,
        "active_scenes": {"media_windows": "s1", "virtual_camera": "s1"},
        "output_enabled": {"virtual_camera": True},
    }))
    assert len(runtime.outputs) == before  # no second output created
    assert runtime.outputs[-1].started == 1


def test_hydrate_reports_output_failure_without_rejecting_the_applied_graph(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    runtime = _CompositingRuntime()
    runtime.output_start_ok = False
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    events = []
    engine.set_event_sink(events.append)
    try:
        engine.handle(_request("hello"))
        response = engine.handle(_request("hydrate", {
            "document": _MEDIA_DOC,
            "active_scenes": {"media_windows": "s1", "virtual_camera": "s1"},
            "output_enabled": {"virtual_camera": True},
        }, sequence=7))
        assert response.payload["applied"]
        output_events = [event for event in events if event.message_type == "output_health"]
        assert len(output_events) == 1
        assert output_events[0].payload["status"] == "recovering"
        assert output_events[0].payload["error_code"] == "virtual_camera_unavailable"
        assert output_events[0].sequence == 7
        assert engine._scene_graph.program_source is not None
    finally:
        engine.shutdown()


def test_output_enable_accepts_supervised_recovery_and_reports_readiness_separately(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    runtime = _CompositingRuntime()
    runtime.output_start_ok = False
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    events = []
    engine.set_event_sink(events.append)
    try:
        engine.handle(_request("hello"))
        response = engine.handle(_request("set_output_enabled", {
            "bus_id": "virtual_camera", "enabled": True,
        }, sequence=4))
        assert response.payload["applied"]
        state = next(event for event in events if event.message_type == "output_health")
        assert state.payload["status"] == "recovering"
        assert state.payload["error_code"] == "virtual_camera_unavailable"
        assert state.sequence == 4
    finally:
        engine.shutdown()


def test_control_traffic_recovers_output_even_when_no_heartbeat_is_sent(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    clock = [time.monotonic()]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    runtime = _CompositingRuntime()

    class Engine(LibobsSidecarEngine):
        def handle(self, request):
            clock[0] += 0.25
            response = super().handle(request)
            if len(runtime.outputs) > 1:
                runtime.outputs[-1].total_frames += 1
            return response

    requests = [_request("hello"), _request("set_output_enabled", {
        "bus_id": "virtual_camera", "enabled": True,
    }, sequence=2)]
    requests.extend(_request("set_window_targets", {
        "window_targets": [],
    }, sequence=sequence) for sequence in range(3, 25))
    source = io.BytesIO(b"".join(encode_envelope(request) for request in requests))
    sink = io.BytesIO()
    engine = Engine(runtime_factory=lambda: runtime)
    serve(source, sink, engine=engine)
    sink.seek(0)
    events = []
    while (event := read_envelope(sink)) is not None:
        events.append(event)
    states = [event.payload["status"] for event in events if event.message_type == "output_health"]
    assert "recovering" in states
    assert states[-1] == "ready"
    assert len(runtime.outputs) == 2
    assert not any(event.message_type == "heartbeat" for event in events)


def test_heartbeat_reports_output_progress_recovery_and_disable(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    clock = [time.monotonic()]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    events = []
    engine.set_event_sink(events.append)

    def health():
        return [event for event in events if event.message_type == "output_health"]

    try:
        engine.handle(_request("hello"))
        engine.handle(_request("set_output_enabled", {
            "bus_id": "virtual_camera", "enabled": True,
        }, sequence=4))
        assert health()[-1].payload["status"] == "starting"
        runtime.outputs[-1].total_frames = 1
        engine.handle(_request("ping"))
        assert health()[-1].payload["status"] == "ready"
        before = len(health())
        engine.handle(_request("ping"))
        assert len(health()) == before
        clock[0] += 3
        engine.handle(_request("ping"))
        assert health()[-1].payload["status"] == "recovering"
        assert runtime.outputs[-1].released == 1
        clock[0] += 1
        engine.handle(_request("ping"))
        assert health()[-1].payload["status"] == "starting"
        runtime.outputs[-1].total_frames = 1
        engine.handle(_request("ping"))
        assert health()[-1].payload["status"] == "ready"
        assert health()[-1].sequence == 4
        engine.handle(_request("set_output_enabled", {
            "bus_id": "virtual_camera", "enabled": False,
        }, sequence=8))
        assert health()[-1].payload["status"] == "stopped"
        assert health()[-1].sequence == 8
    finally:
        engine.shutdown()


def test_hydrate_keeps_graph_ack_independent_of_output_exceptions(monkeypatch):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    events = []
    engine.set_event_sink(events.append)

    def fail():
        raise RuntimeError("injected native output exception")

    try:
        engine.handle(_request("hello"))
        monkeypatch.setattr(engine._virtual_camera, "start", fail)
        response = engine.handle(_request("hydrate", {
            "document": _MEDIA_DOC,
            "active_scenes": {"virtual_camera": "s1"},
            "output_enabled": {"virtual_camera": True},
        }, sequence=7))
        assert response.payload["applied"]
        state = next(event for event in events if event.message_type == "output_health")
        assert state.payload["status"] == "failed"
        assert state.payload["error_code"] == "output_restore_failed"
        assert state.sequence == 7
        assert engine._scene_graph.program_source is not None
    finally:
        engine.shutdown()


def test_output_health_delivery_failure_is_retried_without_failing_ping(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    events = []
    rejected = []

    def sink(event):
        if event.message_type == "output_health" and not rejected:
            rejected.append(event)
            raise OSError("injected event delivery failure")
        events.append(event)

    engine.set_event_sink(sink)
    try:
        engine.handle(_request("hello"))
        response = engine.handle(_request("set_output_enabled", {
            "bus_id": "virtual_camera", "enabled": True,
        }, sequence=4))
        assert response.payload["applied"]
        assert rejected and not any(event.message_type == "output_health" for event in events)
        assert engine.handle(_request("ping")).message_type == "heartbeat"
        delivered = next(event for event in events if event.message_type == "output_health")
        assert delivered.sequence == 4
        assert delivered.payload["status"] == "starting"
    finally:
        engine.shutdown()


def test_engine_rejects_explicit_activation_of_media_windows():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))

    response = engine.handle(_request("set_output_enabled", {"bus_id": "media_windows", "enabled": True}))
    assert response is not None and response.payload["applied"] is False
    assert runtime.outputs == []


def test_hello_advertises_virtual_camera_when_booted():
    runtime = _CompositingRuntime()
    booted = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    caps = _capabilities_from_envelope(booted.handle(_request("hello")))
    assert caps.virtual_camera is True

    caps = _capabilities_from_envelope(LibobsSidecarEngine().handle(_request("hello")))
    assert caps.virtual_camera is False


# ── program recording: libobs ffmpeg_muxer + encoders ────────────────────────


def test_recorder_start_creates_muxer_and_encoders_then_stops(recording_path, monkeypatch):
    from solin.core.scenes.libobs_recorder import LibobsRecorder

    runtime = _CompositingRuntime()
    recorder = LibobsRecorder(runtime)

    assert recorder.start(recording_path("solin-test.mp4")) is True
    assert recorder.active is True and recorder.path == recording_path("solin-test.mp4")
    output = runtime.outputs[-1]
    assert output.kind == "mp4_output"  # the in-process muxer is preferred
    assert not Path(recorder.path).exists()
    assert output.video_encoder is not None and output.audio_encoder is not None
    assert output.started == 1
    # a video + an audio encoder were attached to the global mix
    assert len(runtime.encoders) == 2

    staging = Path(output.settings["path"])
    staging.touch()
    release = output.release

    def flush_on_release():
        staging.write_bytes(_RECORDING_MP4)
        release()

    monkeypatch.setattr(output, "release", flush_on_release)
    recorder.stop()
    assert Path(recording_path("solin-test.mp4")).read_bytes() == _RECORDING_MP4
    assert output.stopped == 1 and output.released == 1
    assert recorder.active is False and recorder.path == ""
    assert all(encoder.released == 1 for encoder in runtime.encoders)


def test_recording_preserves_an_existing_destination_before_start(tmp_path):
    from solin.core.scenes.libobs_recorder import LibobsRecorder

    destination = tmp_path / "existing.mp4"
    destination.write_bytes(b"existing recording")
    runtime = _CompositingRuntime()
    recorder = LibobsRecorder(runtime)

    assert not recorder.start(str(destination))
    assert not runtime.outputs
    assert destination.read_bytes() == b"existing recording"


@pytest.mark.parametrize("stop_code", [0, -4], ids=["success", "muxer-error"])
def test_recording_observes_the_muxer_result_from_native_release(tmp_path, monkeypatch, stop_code):
    from solin.core.scenes import libobs_recorder

    monkeypatch.setattr(libobs_recorder, "_MUXER_STOP_TIMEOUT", 0.01)
    destination = tmp_path / "late-stop.mp4"
    runtime = _CompositingRuntime()
    recorder = libobs_recorder.LibobsRecorder(runtime)
    assert recorder.start(str(destination))
    output = runtime.outputs[-1]
    staging = Path(output.settings["path"])
    release = output.release

    def force_stop_on_release():
        assert output.active
        staging.write_bytes(_RECORDING_MP4)
        output.finish(stop_code)
        release()

    monkeypatch.setattr(output, "stop", lambda **kwargs: None)
    monkeypatch.setattr(output, "release", force_stop_on_release)
    if stop_code == 0:
        recorder.stop()
        assert destination.read_bytes() == _RECORDING_MP4
        assert not staging.exists()
    else:
        with pytest.raises(OSError):
            recorder.stop()
        assert not destination.exists()
        assert staging.read_bytes() == _RECORDING_MP4
    assert output.released == 1


def test_recording_preserves_both_files_when_destination_appears_during_capture(tmp_path):
    destination = tmp_path / "collision.mp4"
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    try:
        response = engine.handle(_request("start_program_recording", {
            "path": str(destination), "width": 1280, "height": 720,
        }))
        assert response.payload["applied"]
        muxer_path = Path(runtime.outputs[-1].settings["path"])
        muxer_path.write_bytes(_RECORDING_MP4)
        destination.write_bytes(b"existing recording")

        response = engine.handle(_request("stop_program_recording"))

        assert not response.payload["applied"]
        assert muxer_path != destination
        assert destination.read_bytes() == b"existing recording"
        assert muxer_path.read_bytes() == _RECORDING_MP4
        assert runtime.outputs[-1].released == 1
    finally:
        engine.shutdown()


@pytest.mark.parametrize(("code", "emits_stop"), [(-4, True), (None, True), (None, False)])
def test_recording_keeps_partial_if_muxer_never_confirms_success(recording_path, code, emits_stop, monkeypatch):
    from solin.core.scenes import libobs_recorder

    monkeypatch.setattr(libobs_recorder, "_MUXER_STOP_TIMEOUT", 0.01)
    destination = Path(recording_path("failed.mp4"))
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    try:
        response = engine.handle(_request("start_program_recording", {
            "path": str(destination), "width": 1280, "height": 720,
        }))
        assert response.payload["applied"]
        output = runtime.outputs[-1]
        output.stop_code = code
        if not emits_stop:
            output.on_stop = None
        partial = Path(output.settings["path"])

        response = engine.handle(_request("stop_program_recording"))

        assert not response.payload["applied"]
        assert not destination.exists()
        assert partial.read_bytes() == _RECORDING_MP4
        assert output.released == 1
    finally:
        engine.shutdown()


@pytest.mark.parametrize(
    "payload", [b"", _RECORDING_MP4[:-1], _RECORDING_MP4 + b"\0\0\0\x08moof"],
    ids=["empty", "truncated", "still-fragmented"],
)
def test_recording_keeps_unfinished_mp4_even_after_muxer_success(tmp_path, payload):
    from solin.core.scenes.libobs_recorder import LibobsRecorder

    destination = tmp_path / "flush-failed.mp4"
    runtime = _CompositingRuntime()
    recorder = LibobsRecorder(runtime)
    assert recorder.start(str(destination))
    output = runtime.outputs[-1]
    partial = Path(output.settings["path"])
    partial.write_bytes(payload)

    with pytest.raises(OSError):
        recorder.stop()

    assert output.released == 1
    assert not destination.exists()
    assert partial.read_bytes() == payload


def test_muxer_failure_is_reported_and_audio_released_without_a_stop_request(recording_path):
    destination = Path(recording_path("interrupted.mp4"))
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    events = []
    engine.set_event_sink(events.append)
    engine.handle(_request("hello"))
    try:
        response = engine.handle(_request("start_program_recording", {
            "path": str(destination), "width": 1280, "height": 720,
        }))
        assert response.payload["applied"]
        output = runtime.outputs[-1]
        partial = Path(output.settings["path"])
        partial.write_bytes(b"partial frames")
        assert len(runtime.channels) == 2
        output.finish(-4)

        engine.poll_outputs()

        event = _program_recording_event_from_envelope(events[-1])
        assert event.state.status is ProgramRecordingStatus.FAILED
        assert not runtime.channels
        assert output.stopped == 0 and output.released == 1
        assert not destination.exists()
        assert partial.read_bytes() == b"partial frames"
    finally:
        engine.shutdown()


def test_recorder_encodes_the_recording_track_not_the_meeting_track(recording_path):
    from solin.core.media.obs_runtime import RECORDING_MIX_INDEX
    from solin.core.scenes.libobs_recorder import LibobsRecorder

    runtime = _CompositingRuntime()
    assert LibobsRecorder(runtime).start(recording_path("solin-test.mp4")) is True

    audio = runtime.outputs[-1].audio_encoder
    assert audio.mixer_idx == RECORDING_MIX_INDEX == 0
    assert audio.mixer_idx != 5  # track 6 carries the hosted-meeting mix


def test_recorder_uses_bounded_quality_instead_of_fixed_streaming_bitrate(recording_path):
    from solin.core.scenes.libobs_recorder import LibobsRecorder

    runtime = _CompositingRuntime()
    recorder = LibobsRecorder(runtime)
    assert recorder.start(recording_path("compact.mp4"))
    settings = runtime.outputs[-1].video_encoder.settings
    assert settings["rate_control"] == "CRF"
    assert 20 <= settings["crf"] <= 23
    assert "vbv-maxrate=" in settings["x264opts"]
    assert "vbv-bufsize=" in settings["x264opts"]
    assert runtime.outputs[-1].audio_encoder.settings["bitrate"] <= 160


@pytest.mark.parametrize("height", [360, 540, 720, 1080])
def test_engine_applies_recording_resolution_without_changing_program_canvas(recording_path, height):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    width = height * 16 // 9
    response = engine.handle(_request("start_program_recording", {
        "path": recording_path("scaled.mp4"), "width": width, "height": height,
        "fps_numerator": 30, "fps_denominator": 1,
        "microphone": {}, "system_audio": {},
    }))
    assert _ack_from_envelope(response).applied
    assert runtime.outputs[-1].video_encoder.scaled_size == (width, height)
    assert (runtime.video.width, runtime.video.height) == (1920, 1080)


@pytest.mark.parametrize("width,height", [
    (None, None), (True, 360), (1280, "720"), (1280, 720.0),
    (1920, 720), (640, 0), (3840, 2160),
])
def test_engine_rejects_invalid_recording_size_before_opening_audio(recording_path, width, height):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    response = engine.handle(_request("start_program_recording", {
        "path": recording_path("invalid.mp4"), "width": width, "height": height,
        "microphone": {"mode": "system_default"},
        "system_audio": {"mode": "system_default"},
    }))
    ack = _ack_from_envelope(response)
    assert not ack.applied and ack.error_code == "recording_video_format_unsupported"
    assert not runtime.outputs and not runtime.encoders
    assert not _audio_sources(runtime, "pulse_input_capture")


@pytest.mark.parametrize("encoder_id", [
    "obs_nvenc_h264_tex", "jim_nvenc", "obs_qsv11", "h264_texture_amf", "ffmpeg_vaapi",
])
@pytest.mark.parametrize("height", [360, 540, 720, 1080])
def test_hardware_recording_profiles_have_bounded_variable_bitrate(recording_path, encoder_id, height):
    from solin.core.scenes.libobs_recorder import LibobsRecorder

    runtime = _CompositingRuntime()
    runtime.encoder_types = [encoder_id, "obs_x264"]
    recorder = LibobsRecorder(runtime)
    assert recorder.start(recording_path("hw.mp4"), width=height * 16 // 9, height=height)
    encoder = runtime.outputs[-1].video_encoder
    assert encoder.kind == encoder_id
    assert encoder.scaled_size == (height * 16 // 9, height)
    settings = encoder.settings
    assert settings["rate_control"] == "VBR"
    if encoder_id == "h264_texture_amf":
        maximum = settings["bitrate"] * 1.5
    else:
        maximum = settings["maxrate" if encoder_id == "ffmpeg_vaapi" else "max_bitrate"]
    assert 0 < settings["bitrate"] <= maximum < 6000


def test_recording_scaling_failure_releases_encoder_before_software_fallback(recording_path):
    from solin.core.scenes.libobs_recorder import LibobsRecorder

    runtime = _CompositingRuntime()
    runtime.encoder_types = ["obs_nvenc_h264_tex", "obs_x264"]
    scale = runtime.scale_video_encoder

    def scale_software_only(encoder, *, width, height):
        if encoder.kind == "obs_nvenc_h264_tex":
            raise RuntimeError("hardware scaling unavailable")
        scale(encoder, width=width, height=height)

    runtime.scale_video_encoder = scale_software_only
    recorder = LibobsRecorder(runtime)
    assert recorder.start(recording_path("fallback.mp4"), width=960, height=540)
    assert runtime.encoders[0].released == 1
    assert runtime.outputs[-1].video_encoder.kind == "obs_x264"
    assert runtime.outputs[-1].video_encoder.scaled_size == (960, 540)


def test_recording_bitrate_budget_scales_with_frame_rate(recording_path):
    from solin.core.scenes.libobs_recorder import LibobsRecorder

    settings = []
    for fps in (30, 60):
        runtime = _CompositingRuntime()
        runtime.video.fps = fps
        runtime.encoder_types = ["obs_nvenc_h264_tex", "obs_x264"]
        recorder = LibobsRecorder(runtime)
        assert recorder.start(recording_path(f"{fps}fps.mp4"))
        settings.append(runtime.outputs[-1].video_encoder.settings)
    assert settings[1]["bitrate"] == settings[0]["bitrate"] * 2
    assert settings[1]["max_bitrate"] == settings[0]["max_bitrate"] * 2


def test_duplicate_recording_start_preserves_live_output_and_audio(recording_path):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    payload = {
        "path": recording_path("active.mp4"), "width": 1280, "height": 720,
        "microphone": {"mode": "system_default"}, "system_audio": {"mode": "none"},
    }
    assert _ack_from_envelope(engine.handle(_request("start_program_recording", payload))).applied
    microphone = _audio_sources(runtime, "pulse_input_capture")[0]
    response = engine.handle(_request("start_program_recording", payload))
    assert not _ack_from_envelope(response).applied
    assert microphone.released == 0
    assert runtime.outputs[-1].active


def test_recorder_double_start_is_rejected(recording_path):
    from solin.core.scenes.libobs_recorder import LibobsRecorder

    runtime = _CompositingRuntime()
    recorder = LibobsRecorder(runtime)
    assert recorder.start(recording_path("a.mp4")) is True
    assert recorder.start(recording_path("b.mp4")) is False  # already recording
    assert len(runtime.outputs) == 1  # no second output created


def test_recorder_start_failure_releases_everything(recording_path):
    from solin.core.scenes.libobs_recorder import LibobsRecorder

    runtime = _CompositingRuntime()
    runtime.output_start_ok = False  # output.start() returns False
    recorder = LibobsRecorder(runtime)

    assert recorder.start(recording_path("nope.mp4")) is False
    assert recorder.active is False
    # the output and both encoders were released on the failed path
    assert runtime.outputs[-1].released == 1
    assert all(encoder.released == 1 for encoder in runtime.encoders)


def test_recorder_unavailable_when_muxer_missing(recording_path):
    from solin.core.scenes.libobs_recorder import LibobsRecorder

    runtime = _CompositingRuntime()
    runtime.output_types = ["virtualcam_output"]  # no ffmpeg_muxer
    recorder = LibobsRecorder(runtime)

    assert recorder.start(recording_path("x.mp4")) is False
    assert runtime.outputs == [] and runtime.encoders == []


def test_recorder_prefers_a_hardware_encoder_when_available(recording_path):
    from solin.core.scenes.libobs_recorder import LibobsRecorder

    runtime = _CompositingRuntime()
    runtime.encoder_types = ["obs_x264", "obs_qsv11", "obs_nvenc_h264_tex"]
    recorder = LibobsRecorder(runtime)

    assert recorder.start(recording_path("hw.mp4")) is True
    # NVENC outranks QSV outranks x264, so the NVENC encoder is chosen.
    assert runtime.outputs[-1].video_encoder.kind == "obs_nvenc_h264_tex"


def test_recorder_falls_back_to_software_when_hardware_fails_to_start(recording_path):
    from solin.core.scenes.libobs_recorder import LibobsRecorder

    runtime = _CompositingRuntime()
    runtime.encoder_types = ["obs_x264", "obs_nvenc_h264_tex"]
    runtime.failing_video_encoders = {"obs_nvenc_h264_tex"}  # creates, won't start
    recorder = LibobsRecorder(runtime)

    assert recorder.start(recording_path("fallback.mp4")) is True
    assert recorder.active is True
    # Two outputs were attempted: the NVENC one failed+released, x264 records.
    assert len(runtime.outputs) == 2
    assert runtime.outputs[0].video_encoder.kind == "obs_nvenc_h264_tex"
    assert runtime.outputs[0].released == 1
    assert runtime.outputs[1].video_encoder.kind == "obs_x264"
    assert recorder._video_encoder.kind == "obs_x264"


def test_recorder_falls_back_when_hardware_encoder_cannot_be_created(recording_path):
    from solin.core.scenes.libobs_recorder import LibobsRecorder

    runtime = _CompositingRuntime()
    runtime.encoder_types = ["obs_x264", "obs_nvenc_h264_tex"]
    runtime.fail_encoder_kinds = {"obs_nvenc_h264_tex"}  # create() raises
    recorder = LibobsRecorder(runtime)

    assert recorder.start(recording_path("fallback2.mp4")) is True
    assert recorder._video_encoder.kind == "obs_x264"


def test_recorder_hardware_encode_can_be_disabled_by_env(recording_path, monkeypatch):
    from solin.core.scenes.libobs_recorder import LibobsRecorder

    monkeypatch.setenv("SOLIN_RECORD_HW_ENCODE", "0")
    runtime = _CompositingRuntime()
    runtime.encoder_types = ["obs_x264", "obs_nvenc_h264_tex"]
    recorder = LibobsRecorder(runtime)

    assert recorder.start(recording_path("sw.mp4")) is True
    assert recorder._video_encoder.kind == "obs_x264"
    # the hardware encoder was never even created
    assert all(enc.kind != "obs_nvenc_h264_tex" for enc in runtime.encoders)


def test_engine_start_and_stop_recording_acks_and_emits_state(recording_path):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    events: list[SceneIpcEnvelope] = []
    engine.set_event_sink(events.append)
    engine.handle(_request("hello"))

    start = engine.handle(_request("start_program_recording", {
        "path": recording_path("rec.mp4"), "width": 1920, "height": 1080,
        "fps_numerator": 30, "fps_denominator": 1,
        "microphone": {}, "system_audio": {},
    }))
    assert _ack_from_envelope(start).applied is True
    assert runtime.outputs[-1].kind == "mp4_output"
    assert runtime.outputs[-1].started == 1
    # the sidecar emitted a "recording" state the client can parse
    recording_event = _program_recording_event_from_envelope(events[-1])
    assert recording_event.state.status is ProgramRecordingStatus.RECORDING
    assert recording_event.state.path == recording_path("rec.mp4")

    stop = engine.handle(_request("stop_program_recording", {}))
    assert _ack_from_envelope(stop).applied is True
    assert runtime.outputs[-1].stopped == 1
    idle_event = _program_recording_event_from_envelope(events[-1])
    assert idle_event.state.status is ProgramRecordingStatus.IDLE


def test_engine_start_recording_without_a_path_fails():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))

    response = engine.handle(_request("start_program_recording", {"path": ""}))
    ack = _ack_from_envelope(response)
    assert ack.applied is False and ack.error_code == "invalid_path"
    assert runtime.outputs == []


def test_engine_start_recording_failure_emits_failed_state(recording_path):
    runtime = _CompositingRuntime()
    runtime.output_start_ok = False
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    events: list[SceneIpcEnvelope] = []
    engine.set_event_sink(events.append)
    engine.handle(_request("hello"))

    response = engine.handle(_request("start_program_recording", {"path": recording_path("r.mp4"), "width": 1280, "height": 720}))
    assert _ack_from_envelope(response).applied is False
    failed = _program_recording_event_from_envelope(events[-1])
    assert failed.state.status is ProgramRecordingStatus.FAILED
    assert failed.state.error_code == "recording_start_failed"


def test_engine_start_recording_without_runtime_fails(recording_path):
    engine = LibobsSidecarEngine()  # protocol-only, no runtime
    engine.handle(_request("hello"))
    response = engine.handle(_request("start_program_recording", {"path": recording_path("r.mp4"), "width": 1280, "height": 720}))
    ack = _ack_from_envelope(response)
    assert ack.applied is False and ack.error_code == "runtime_unavailable"


def test_engine_set_program_recording_audio_acks():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    response = engine.handle(_request("set_program_recording_audio", {
        "microphone": {}, "system_audio": {},
    }))
    assert _ack_from_envelope(response).applied is True


def test_engine_list_audio_devices_reports_real_devices():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    discovery = _audio_device_discovery_from_envelope(
        engine.handle(_request("list_audio_devices"))
    )
    assert discovery.supported is True and discovery.ready is True
    ids = {(d.direction.value, d.device_id) for d in discovery.devices}
    # real devices are listed; the synthetic "default" pseudo-entry is dropped
    assert ("input", "usb-mic-1") in ids
    assert ("input", "builtin-mic") in ids
    assert ("output", "speakers-1") in ids
    assert all(d.device_id != "default" for d in discovery.devices)


def test_engine_list_local_cameras_returns_discovered_devices(monkeypatch):
    from solin.core.scenes.engine import (
        LocalCameraDevice,
        LocalCameraProbe,
        LocalCameraProbeStatus,
    )

    fake_devices = [
        LocalCameraDevice(
            device_id="/dev/video1", display_name="Brio 105", software_device=False,
            formats=(),
            probe=LocalCameraProbe(
                status=LocalCameraProbeStatus.UNVERIFIED, backend="v4l2",
                failure_stage="format_probe", error_code="no_formats")),
    ]
    # Native enumeration belongs to a disposable helper. Exercise the handler's
    # catalog boundary without depending on this host's cameras or drivers.
    monkeypatch.setattr(
        "solin.core.scenes.camera_catalog.camera_catalog",
        lambda: types.SimpleNamespace(devices=lambda **_kwargs: fake_devices),
    )
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    discovery = _local_camera_discovery_from_envelope(
        engine.handle(_request("list_local_cameras"))
    )
    assert discovery.supported and discovery.ready and discovery.error_code == ""
    assert [device.device_id for device in discovery.devices] == ["/dev/video1"]


def test_hello_advertises_program_recording_when_booted():
    runtime = _CompositingRuntime()
    booted = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    caps = _capabilities_from_envelope(booted.handle(_request("hello")))
    assert caps.program_recording is True

    caps = _capabilities_from_envelope(LibobsSidecarEngine().handle(_request("hello")))
    assert caps.program_recording is False


def test_shutdown_stops_an_active_recording(recording_path):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    engine.handle(_request("start_program_recording", {"path": recording_path("r.mp4"), "width": 1280, "height": 720}))
    output = runtime.outputs[-1]

    engine.shutdown()
    assert output.stopped == 1 and output.released == 1


# ── audio device selection: mic + system-audio capture into the main mix ─────


def _audio_sources(runtime, kind: str) -> list:
    return [s for s in runtime.sources if s.kind == kind]


@pytest.mark.parametrize("select_output", [False, True])
def test_macos_audio_capture_uses_registered_native_sources(monkeypatch, select_output):
    from solin.core.scenes import libobs_audio_sources

    monkeypatch.setattr(libobs_audio_sources, "microphone_access", lambda: "granted")
    runtime = _CompositingRuntime()
    runtime.source_types = ["coreaudio_input_capture", "solin_macos_output_capture"]
    runtime.audio_devices_by_kind = {
        "coreaudio_input_capture": [("USB Microphone", "mac-mic-1")],
        "solin_macos_output_capture": [("USB Output", "mac-output-1")] if select_output else [],
    }
    mixer = libobs_audio_sources.LibobsAudioMixer(runtime)

    assert mixer.available() == (True, True)
    devices = mixer.list_devices()["devices"]
    assert {device["device_id"] for device in devices} == (
        {"mac-mic-1", "mac-output-1"} if select_output else {"mac-mic-1"}
    )
    output = (
        {"mode": "device", "device_id": "mac-output-1"} if select_output
        else {"mode": "system_default"}
    )
    assert mixer.apply({"mode": "device", "device_id": "mac-mic-1"}, output) == {
        "microphone": "", "system_audio": "",
    }
    assert len(runtime.channels) == 2
    system, = _audio_sources(runtime, "solin_macos_output_capture")
    assert system.settings["device_id"] == ("mac-output-1" if select_output else "default")


def test_macos_audio_permission_warnings_do_not_interrupt_recording(recording_path, monkeypatch):
    from solin.core.scenes import libobs_audio_sources

    monkeypatch.setattr(libobs_audio_sources, "microphone_access", lambda: "denied")
    runtime = _CompositingRuntime()
    runtime.source_types = ["coreaudio_input_capture", "solin_macos_output_capture"]
    runtime.macos_capture_error = "permission_denied"
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    events: list[SceneIpcEnvelope] = []
    engine.set_event_sink(events.append)
    engine.handle(_request("hello"))

    response = engine.handle(_request("start_program_recording", {
        "path": recording_path("rec.mp4"), "width": 1280, "height": 720,
    }))

    assert _ack_from_envelope(response).applied
    state = _program_recording_event_from_envelope(events[-1]).state
    assert (state.microphone_warning, state.system_audio_warning) == (
        "permission_denied", "permission_denied",
    )
    assert not _audio_sources(runtime, "coreaudio_input_capture")
    system, = _audio_sources(runtime, "solin_macos_output_capture")
    assert system.released == 1 and system not in runtime.channels.values()


@pytest.mark.parametrize("new_warning", ["", "permission_denied", "device_unavailable", "capture_stopped"])
def test_macos_system_audio_reports_changes_while_recording(recording_path, new_warning):
    runtime = _CompositingRuntime()
    runtime.source_types = ["solin_macos_output_capture"]
    runtime.macos_capture_error = "capture_pending"
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    events: list[SceneIpcEnvelope] = []
    engine.set_event_sink(events.append)
    engine.handle(_request("hello"))
    engine.handle(_request("start_program_recording", {
        "path": recording_path("rec.mp4"), "width": 1280, "height": 720,
        "microphone": {"mode": "none"},
    }))
    system, = _audio_sources(runtime, "solin_macos_output_capture")
    assert system in runtime.channels.values()
    assert _program_recording_event_from_envelope(events[-1]).state.system_audio_warning == (
        "capture_pending"
    )

    system.settings["solin_capture_error"] = new_warning
    engine.poll_outputs()

    state = _program_recording_event_from_envelope(events[-1]).state
    assert state.status is ProgramRecordingStatus.RECORDING
    assert state.system_audio_warning == new_warning
    engine.shutdown()


def test_macos_system_audio_keeps_a_disconnected_output_bound_for_recovery():
    from solin.core.scenes.libobs_audio_sources import LibobsAudioMixer

    runtime = _CompositingRuntime()
    runtime.source_types = ["solin_macos_output_capture"]
    runtime.macos_capture_error = "device_recovering"
    mixer = LibobsAudioMixer(runtime)
    microphone = {"mode": "none"}
    output = {"mode": "device", "device_id": "usb-output"}

    try:
        assert mixer.apply(microphone, output)["system_audio"] == "device_unavailable"
        source, = _audio_sources(runtime, "solin_macos_output_capture")
        assert source in runtime.channels.values()
        assert mixer.system_audio_warning() == "device_unavailable"

        source.settings["solin_capture_error"] = ""
        assert mixer.system_audio_warning() == ""
        assert mixer.apply(microphone, output)["system_audio"] == ""
        assert _audio_sources(runtime, "solin_macos_output_capture") == [source]
    finally:
        mixer.clear()


def test_macos_system_audio_stops_submitting_before_releasing_the_source(monkeypatch):
    from solin.core.scenes.libobs_audio_sources import LibobsAudioMixer

    runtime = _CompositingRuntime()
    runtime.source_types = ["solin_macos_output_capture"]
    mixer = LibobsAudioMixer(runtime)
    mixer.apply({"mode": "none"}, {"mode": "system_default"})
    source, = _audio_sources(runtime, "solin_macos_output_capture")
    stopped = []

    def stop(capture):
        assert capture in runtime.channels.values()
        assert not capture.released
        stopped.append(capture)

    monkeypatch.setattr(runtime, "stop_recording_audio_capture", stop)
    mixer.clear()

    assert stopped == [source]
    assert source.released == 1 and source not in runtime.channels.values()


def test_audio_mixer_lists_input_and_output_devices():
    from solin.core.scenes.libobs_audio_sources import LibobsAudioMixer

    runtime = _CompositingRuntime()
    payload = LibobsAudioMixer(runtime).list_devices()

    assert payload["supported"] is True and payload["ready"] is True
    assert payload["generation"] >= 1 and payload["error_code"] == ""
    by_id = {d["device_id"]: d for d in payload["devices"]}
    assert "default" not in by_id  # synthetic entry dropped
    assert by_id["usb-mic-1"]["direction"] == "input"
    assert by_id["usb-mic-1"]["display_name"] == "USB Microphone"
    assert by_id["speakers-1"]["direction"] == "output"
    assert all(d["is_default"] is False for d in payload["devices"])
    # the enumerated Properties objects are released
    assert all(p.released == 1 for p in runtime.properties)


def test_audio_mixer_generation_increments_per_enumeration():
    from solin.core.scenes.libobs_audio_sources import LibobsAudioMixer

    mixer = LibobsAudioMixer(_CompositingRuntime())
    first = mixer.list_devices()["generation"]
    second = mixer.list_devices()["generation"]
    assert second > first


def test_audio_mixer_apply_device_creates_capture_source_on_a_channel():
    from solin.core.scenes.libobs_audio_sources import LibobsAudioMixer

    runtime = _CompositingRuntime()
    mixer = LibobsAudioMixer(runtime)
    mixer.apply({"mode": "device", "device_id": "usb-mic-1"}, {"mode": "none"})

    mics = _audio_sources(runtime, "pulse_input_capture")
    assert len(mics) == 1
    assert mics[0].settings == {"device_id": "usb-mic-1"}
    assert mics[0] in runtime.channels.values()  # routed onto an output channel
    assert _audio_sources(runtime, "pulse_output_capture") == []  # system = none


def test_audio_mixer_apply_system_default_uses_default_device_id():
    from solin.core.scenes.libobs_audio_sources import LibobsAudioMixer

    runtime = _CompositingRuntime()
    mixer = LibobsAudioMixer(runtime)
    mixer.apply({"mode": "system_default", "device_id": ""},
                {"mode": "system_default", "device_id": ""})

    mic = _audio_sources(runtime, "pulse_input_capture")[0]
    system = _audio_sources(runtime, "pulse_output_capture")[0]
    assert mic.settings["device_id"] == "default"
    assert system.settings["device_id"] == "default"
    assert mic in runtime.channels.values() and system in runtime.channels.values()


def test_audio_mixer_puts_captures_on_the_recording_track_only():
    from solin.core.media.obs_runtime import RECORDING_AUDIO_MIXERS
    from solin.core.scenes.libobs_audio_sources import LibobsAudioMixer

    runtime = _CompositingRuntime()
    LibobsAudioMixer(runtime).apply({"mode": "system_default"}, {"mode": "system_default"})

    mic = _audio_sources(runtime, "pulse_input_capture")[0]
    system = _audio_sources(runtime, "pulse_output_capture")[0]
    assert mic.audio_mixers == system.audio_mixers == RECORDING_AUDIO_MIXERS == 0b1
    # Off track 6 (mix index 5), which the hosted-meeting mix owns.
    assert not system.audio_mixers & (1 << 5)


def test_audio_mixer_apply_none_creates_no_source():
    from solin.core.scenes.libobs_audio_sources import LibobsAudioMixer

    runtime = _CompositingRuntime()
    LibobsAudioMixer(runtime).apply({"mode": "none"}, {"mode": "none"})
    assert _audio_sources(runtime, "pulse_input_capture") == []
    assert _audio_sources(runtime, "pulse_output_capture") == []


def test_audio_mixer_reapply_same_selection_is_stable():
    from solin.core.scenes.libobs_audio_sources import LibobsAudioMixer

    runtime = _CompositingRuntime()
    mixer = LibobsAudioMixer(runtime)
    selection = {"mode": "device", "device_id": "usb-mic-1"}
    mixer.apply(selection, {"mode": "none"})
    mixer.apply(dict(selection), {"mode": "none"})  # identical re-apply

    mics = _audio_sources(runtime, "pulse_input_capture")
    assert len(mics) == 1 and mics[0].released == 0  # no churn


def test_audio_mixer_switching_device_replaces_the_source():
    from solin.core.scenes.libobs_audio_sources import LibobsAudioMixer

    runtime = _CompositingRuntime()
    mixer = LibobsAudioMixer(runtime)
    mixer.apply({"mode": "device", "device_id": "usb-mic-1"}, {"mode": "none"})
    first = _audio_sources(runtime, "pulse_input_capture")[0]
    mixer.apply({"mode": "device", "device_id": "builtin-mic"}, {"mode": "none"})

    mics = _audio_sources(runtime, "pulse_input_capture")
    assert len(mics) == 2
    assert first.released == 1  # old source torn down
    assert mics[1].settings["device_id"] == "builtin-mic"
    assert first not in runtime.channels.values()
    assert mics[1] in runtime.channels.values()


def test_audio_mixer_clear_releases_sources_and_channels():
    from solin.core.scenes.libobs_audio_sources import LibobsAudioMixer

    runtime = _CompositingRuntime()
    mixer = LibobsAudioMixer(runtime)
    mixer.apply({"mode": "system_default"}, {"mode": "system_default"})
    channels_used = [c for c, s in runtime.channels.items()
                     if s in {src for src in runtime.sources if src.kind.startswith("pulse")}]
    mixer.clear()

    assert all(s.released == 1 for s in runtime.sources if s.kind.startswith("pulse"))
    assert all(c in runtime.released_channels for c in channels_used)
    assert not any(s.kind.startswith("pulse") for s in runtime.channels.values())


def test_audio_mixer_unavailable_kind_creates_nothing():
    from solin.core.scenes.libobs_audio_sources import LibobsAudioMixer

    runtime = _CompositingRuntime()
    runtime.source_types = ["color_source_v3", "ffmpeg_source"]  # no capture kinds
    mixer = LibobsAudioMixer(runtime)
    mixer.apply({"mode": "system_default"}, {"mode": "system_default"})

    assert runtime.sources == []
    assert mixer.available() == (False, False)


def test_engine_set_program_recording_audio_while_idle_does_not_open_devices():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))

    response = engine.handle(_request("set_program_recording_audio", {
        "microphone": AudioDeviceSelection(
            AudioSelectionMode.DEVICE, "usb-mic-1", "USB Microphone"
        ).to_engine_record(),
        "system_audio": AudioDeviceSelection().to_engine_record(),  # system default
    }))
    assert _ack_from_envelope(response).applied is True
    assert not _audio_sources(runtime, "pulse_input_capture")
    assert not _audio_sources(runtime, "pulse_output_capture")


def test_engine_set_program_recording_audio_without_runtime_fails():
    engine = LibobsSidecarEngine()  # protocol-only, no runtime
    engine.handle(_request("hello"))
    response = engine.handle(_request("set_program_recording_audio", {
        "microphone": {"mode": "system_default", "device_id": ""},
        "system_audio": {"mode": "system_default", "device_id": ""},
    }))
    ack = _ack_from_envelope(response)
    assert ack.applied is False and ack.error_code == "runtime_unavailable"


def test_engine_start_recording_applies_audio_before_start(recording_path):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))

    start = engine.handle(_request("start_program_recording", {
        "path": recording_path("rec.mp4"), "width": 1280, "height": 720,
        "microphone": {"mode": "device", "device_id": "usb-mic-1"},
        "system_audio": {"mode": "none"},
    }))
    assert _ack_from_envelope(start).applied is True
    mic = _audio_sources(runtime, "pulse_input_capture")[0]
    assert mic.settings["device_id"] == "usb-mic-1"
    assert mic in runtime.channels.values()
    assert runtime.outputs[-1].started == 1  # recording actually started


def test_engine_stop_recording_clears_audio_sources(recording_path):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    engine.handle(_request("start_program_recording", {
        "path": recording_path("rec.mp4"), "width": 1280, "height": 720,
        "microphone": {"mode": "device", "device_id": "usb-mic-1"},
        "system_audio": {"mode": "system_default"},
    }))
    engine.handle(_request("stop_program_recording", {}))

    # every capture source is released and off its channel once recording stops
    assert all(s.released == 1 for s in runtime.sources if s.kind.startswith("pulse"))
    assert not any(s.kind.startswith("pulse") for s in runtime.channels.values())


def test_engine_failed_recording_start_clears_audio_sources(recording_path):
    runtime = _CompositingRuntime()
    runtime.output_start_ok = False  # recorder.start() will fail
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))

    response = engine.handle(_request("start_program_recording", {
        "path": recording_path("rec.mp4"), "width": 1280, "height": 720,
        "microphone": {"mode": "device", "device_id": "usb-mic-1"},
        "system_audio": {"mode": "none"},
    }))
    assert _ack_from_envelope(response).applied is False
    # a failed start must not leave the microphone live
    assert all(s.released == 1 for s in runtime.sources if s.kind.startswith("pulse"))
    assert not any(s.kind.startswith("pulse") for s in runtime.channels.values())


def test_hello_advertises_audio_capture_when_kinds_available():
    runtime = _CompositingRuntime()
    caps = _capabilities_from_envelope(
        LibobsSidecarEngine(runtime_factory=lambda: runtime).handle(_request("hello"))
    )
    assert caps.audio_input_capture is True
    assert caps.system_audio_capture is True

    bare = _CompositingRuntime()
    bare.source_types = ["color_source_v3"]  # no capture kinds registered
    caps = _capabilities_from_envelope(
        LibobsSidecarEngine(runtime_factory=lambda: bare).handle(_request("hello"))
    )
    assert caps.audio_input_capture is False
    assert caps.system_audio_capture is False

    caps = _capabilities_from_envelope(LibobsSidecarEngine().handle(_request("hello")))
    assert caps.audio_input_capture is False  # no runtime at all


def test_engine_shutdown_releases_audio_sources(recording_path):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    engine.handle(_request("start_program_recording", {
        "path": recording_path("rec.mp4"), "width": 1280, "height": 720,
        "microphone": {"mode": "system_default"},
        "system_audio": {"mode": "system_default"},
    }))
    engine.shutdown()
    captures = [source for source in runtime.sources if source.kind.startswith("pulse")]
    assert len(captures) == 2 and all(source.released == 1 for source in captures)


def test_audio_mixer_missing_device_warns_but_still_binds():
    from solin.core.scenes.libobs_audio_sources import LibobsAudioMixer

    runtime = _CompositingRuntime()
    mixer = LibobsAudioMixer(runtime)
    warnings = mixer.apply({"mode": "device", "device_id": "ghost-mic"}, {"mode": "none"})

    assert warnings["microphone"] == "device_unavailable"  # id not in the enumerated set
    assert warnings["system_audio"] == ""
    # it still binds a source (the device may return; recording is not blocked)
    mics = _audio_sources(runtime, "pulse_input_capture")
    assert len(mics) == 1 and mics[0].settings["device_id"] == "ghost-mic"


def test_audio_mixer_source_create_failure_warns_and_leaks_nothing():
    from solin.core.scenes.libobs_audio_sources import LibobsAudioMixer

    runtime = _CompositingRuntime()
    runtime.fail_source_kinds = {"pulse_input_capture"}  # plugin refuses the device
    mixer = LibobsAudioMixer(runtime)
    warnings = mixer.apply({"mode": "device", "device_id": "usb-mic-1"},
                           {"mode": "system_default"})

    assert warnings["microphone"] == "device_unavailable"
    assert _audio_sources(runtime, "pulse_input_capture") == []  # nothing created
    # the system-audio slot is unaffected and bound
    assert warnings["system_audio"] == ""
    assert len(_audio_sources(runtime, "pulse_output_capture")) == 1


def test_audio_mixer_releases_channel_when_routing_fails():
    from solin.core.scenes.libobs_audio_sources import LibobsAudioMixer

    runtime = _CompositingRuntime()
    runtime.fail_set_channel_once = True  # obs_set_output_source raises once
    mixer = LibobsAudioMixer(runtime)
    warnings = mixer.apply({"mode": "device", "device_id": "usb-mic-1"}, {"mode": "none"})

    assert warnings["microphone"] == "device_unavailable"
    # the just-created source is released and the reserved channel is freed (no leak)
    mic = _audio_sources(runtime, "pulse_input_capture")[0]
    assert mic.released == 1
    assert mic not in runtime.channels.values()
    assert runtime.released_channels  # the acquired channel was handed back


def test_audio_mixer_keeps_live_source_when_enumeration_transiently_fails():
    from solin.core.scenes.libobs_audio_sources import LibobsAudioMixer

    runtime = _CompositingRuntime()
    mixer = LibobsAudioMixer(runtime)
    mixer.apply({"mode": "device", "device_id": "usb-mic-1"}, {"mode": "none"})
    live = _audio_sources(runtime, "pulse_input_capture")[0]

    runtime.enum_source_types_raises = True  # a momentary libobs hiccup
    warnings = mixer.apply({"mode": "device", "device_id": "usb-mic-1"}, {"mode": "none"})

    assert warnings["microphone"] == ""  # not reported as unavailable
    assert live.released == 0  # the live capture is NOT torn down over a transient failure
    assert live in runtime.channels.values()


def test_engine_start_recording_with_missing_device_warns_but_records(recording_path):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    events: list[SceneIpcEnvelope] = []
    engine.set_event_sink(events.append)
    engine.handle(_request("hello"))

    start = engine.handle(_request("start_program_recording", {
        "path": recording_path("rec.mp4"), "width": 1280, "height": 720,
        "microphone": {"mode": "device", "device_id": "ghost-mic"},
        "system_audio": {"mode": "none"},
    }))
    assert _ack_from_envelope(start).applied is True  # recording still starts
    event = _program_recording_event_from_envelope(events[-1])
    assert event.state.status is ProgramRecordingStatus.RECORDING
    assert event.state.microphone_warning == "device_unavailable"
    assert runtime.outputs[-1].started == 1


def test_engine_live_device_switch_replaces_source_and_emits_state(recording_path):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    events: list[SceneIpcEnvelope] = []
    engine.set_event_sink(events.append)
    engine.handle(_request("hello"))
    engine.handle(_request("start_program_recording", {
        "path": recording_path("rec.mp4"), "width": 1280, "height": 720,
        "microphone": {"mode": "device", "device_id": "usb-mic-1"},
        "system_audio": {"mode": "none"},
    }))
    first = _audio_sources(runtime, "pulse_input_capture")[0]

    # The app changes the mic mid-recording via a second message on the same engine.
    switch = engine.handle(_request("set_program_recording_audio", {
        "microphone": {"mode": "device", "device_id": "builtin-mic"},
        "system_audio": {"mode": "none"},
    }))
    assert _ack_from_envelope(switch).applied is True
    mics = _audio_sources(runtime, "pulse_input_capture")
    assert len(mics) == 2 and first.released == 1  # old torn down, new bound
    assert mics[1].settings["device_id"] == "builtin-mic"
    # a fresh recording-state event is published so the UI reflects the change
    latest = _program_recording_event_from_envelope(events[-1])
    assert latest.state.status is ProgramRecordingStatus.RECORDING


def test_engine_set_recording_audio_missing_device_emits_warning(recording_path):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    events: list[SceneIpcEnvelope] = []
    engine.set_event_sink(events.append)
    engine.handle(_request("hello"))
    engine.handle(_request("start_program_recording", {
        "path": recording_path("rec.mp4"), "width": 1280, "height": 720,
        "microphone": {"mode": "system_default"},
        "system_audio": {"mode": "none"},
    }))

    engine.handle(_request("set_program_recording_audio", {
        "microphone": {"mode": "device", "device_id": "ghost-mic"},
        "system_audio": {"mode": "none"},
    }))
    event = _program_recording_event_from_envelope(events[-1])
    assert event.state.status is ProgramRecordingStatus.RECORDING
    assert event.state.microphone_warning == "device_unavailable"


def test_engine_list_audio_devices_without_runtime_reports_unavailable():
    engine = LibobsSidecarEngine()  # protocol-only: runtime never booted
    engine.handle(_request("hello"))
    # a valid "unavailable" discovery (supported False + error_code), not a crash
    discovery = _audio_device_discovery_from_envelope(
        engine.handle(_request("list_audio_devices"))
    )
    assert discovery.supported is False and discovery.error_code != ""
    assert discovery.devices == ()


def test_engine_list_local_cameras_without_runtime_reports_unavailable():
    engine = LibobsSidecarEngine()  # protocol-only: runtime never booted
    engine.handle(_request("hello"))
    discovery = _local_camera_discovery_from_envelope(
        engine.handle(_request("list_local_cameras"))
    )
    assert discovery.supported is False and discovery.error_code != ""


# ── media control: sidecar libobs decode driven over IPC (Fork A) ────────────

_MEDIA_DOC = {
    "sources": [
        {"id": "solin.content.current", "type": "solin_content", "name": "Content"},
        {"id": "ov", "type": "color", "name": "Overlay", "configuration": {"color": "#0000FF"}},
    ],
    "scenes": [
        {"id": "s1", "layers": [
            {"id": "content", "source_id": "solin.content.current", "visible": True,
             "rect": {"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0}},
            {"id": "overlay", "source_id": "ov", "visible": True,
             "rect": {"x": 0.5, "y": 0.5, "width": 0.5, "height": 0.5}},
        ]},
    ],
}


def _media_sources(runtime):
    return [s for s in runtime.sources if s.kind == "solin_media_source"]


def _hydrate_media_graph(engine, content_source):
    """Inject content while preserving preparation before Program activation."""
    engine._scene_graph.hydrate(
        _MEDIA_DOC, {"virtual_camera": "s1"}, content_source,
        before_activate=engine._projection_route.prepare_all,
    )


def _take_native_content(engine, *, epoch=1, bus=None):
    for target in ("virtual_camera", "media_windows", "editor") if bus is None else (bus,):
        prepared = engine.handle(_request("prepare_scene", {
            "bus_id": target, "scene_id": "s1", "content_media_epoch": epoch,
            "content_source_kind": "native_media",
        }))
        assert prepared.message_type == "scene_prepared"
        response = engine.handle(_request("take_prepared", {
            "preparation_token": prepared.payload["preparation_token"],
            "bus_id": target, "scene_id": "s1",
        }))
        assert _ack_from_envelope(response).applied


def test_clearing_content_publishes_empty_composition_without_mutating_outputs():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    engine.handle(_request("hydrate", {"document": _MEDIA_DOC, "active_scenes": {}}))
    image = _FakeColorSource("content", "image", {"width": 1920, "height": 1080})
    _hydrate_media_graph(engine, image)
    graph = engine._scene_graph
    origin = graph.active_scene_source
    old_scene = graph._scenes["s1"]
    overlay = old_scene.items[1].source
    engine._content_presentation_epoch = 1
    try:
        response = engine.handle(_request("set_content_presentation", {"content_media_epoch": 2, "content_source_kind": "idle"}))
        assert _ack_from_envelope(response).applied
        empty = graph.content_source
        assert graph.media_only_source.settings["color"] == 0
        assert any(source is empty for _owner, source in engine._idle_presentations.values())
        assert graph.active_scene_source is origin
        assert old_scene.items[0].source is image and old_scene.released == 0
        assert graph._scenes["s1"].items[0].source is empty
        assert graph._scenes["s1"].items[1].source is overlay
        assert engine._effective_content_source() is empty
        scenes_after_clear = len(runtime.scenes)
        response = engine.handle(_request("set_content_presentation", {"content_media_epoch": 2, "content_source_kind": "idle"}))
        assert _ack_from_envelope(response).applied
        assert len(runtime.scenes) == scenes_after_clear
        # Full-state synchronization must keep empty, not resurrect ingress.
        engine.handle(_request("hydrate", {"document": _MEDIA_DOC, "active_scenes": {}}))
        assert engine._scene_graph.content_source is empty
        assert any(source is empty for _owner, source in engine._idle_presentations.values())
    finally:
        engine.shutdown()
    assert not engine._idle_presentations


@pytest.mark.parametrize("failure", ["none", "exception"])
def test_empty_source_allocation_failure_preserves_committed_content(monkeypatch, failure):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    engine.handle(_request("hydrate", {"document": _MEDIA_DOC, "active_scenes": {}}))
    graph = engine._scene_graph
    before = graph.scene_source("s1")

    def fail(*_args, **_kwargs):
        if failure == "exception":
            raise RuntimeError("allocation failed")
        return None

    engine._empty_content_source.release()
    engine._empty_content_source = None
    monkeypatch.setattr(runtime.ob.Source, "create", fail)
    try:
        response = engine.handle(_request("set_content_presentation", {"content_media_epoch": 2, "content_source_kind": "idle"}))
        assert not _ack_from_envelope(response).applied
        assert response.payload["error_code"] == "source_unavailable"
        assert graph.scene_source("s1") is before
        assert engine._content_presentation_epoch is None
    finally:
        engine.shutdown()


@pytest.mark.parametrize("invalid", [None, True, -1, 2**64, "2"])
def test_clear_content_validates_epoch_before_native_mutation(invalid):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    engine.handle(_request("hydrate", {"document": _MEDIA_DOC, "active_scenes": {}}))
    try:
        with pytest.raises(SceneIpcError):
            engine.handle(_request("set_content_presentation", {"content_media_epoch": invalid, "content_source_kind": "idle"}))
        assert engine._empty_content_source is not None
    finally:
        engine.shutdown()


@pytest.mark.parametrize("stale", ["epoch", "revision", "session", "generation"])
def test_clear_content_rejects_stale_identity_without_replacing_current_presentation(stale):
    from dataclasses import replace

    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    engine.handle(_request("hydrate", {"document": _MEDIA_DOC, "active_scenes": {}}))
    engine._content_presentation_epoch = 3
    request = _request("set_content_presentation", {"content_media_epoch": 3, "content_source_kind": "idle"})
    if stale == "epoch":
        request = replace(request, payload={**request.payload, "content_media_epoch": 2})
    elif stale == "revision":
        request = replace(request, document_revision=1)
    elif stale == "session":
        request = replace(request, session_id="old-session")
    else:
        request = replace(request, process_generation="old-generation")
    before = engine._scene_graph.content_source
    try:
        response = engine.handle(request)
        assert not _ack_from_envelope(response).applied
        assert engine._scene_graph.content_source is before
        assert engine._empty_content_source is not None
        assert engine._session_id == "sess-1" and engine._process_generation == "gen-1"
    finally:
        engine.shutdown()


def test_content_prepared_before_a_clear_cannot_restore_the_retired_presentation():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    engine.handle(_request("hydrate", {"document": _MEDIA_DOC, "active_scenes": {}}))
    image = _FakeColorSource("content", "image", {})
    engine._content_consumer = _PreparedContentConsumer(image, lambda *_args, **_options: True)
    try:
        prepared = engine.handle(_request("prepare_scene", {
            "bus_id": "virtual_camera", "scene_id": "s1", "content_media_epoch": 1,
        }))
        assert prepared.message_type == "scene_prepared"
        cleared = engine.handle(_request("set_content_presentation", {"content_media_epoch": 2, "content_source_kind": "idle"}))
        assert _ack_from_envelope(cleared).applied
        empty = engine._scene_graph.content_source
        taken = engine.handle(_request("take_prepared", {
            "bus_id": "virtual_camera", "preparation_token": prepared.payload["preparation_token"],
        }))
        assert not _ack_from_envelope(taken).applied
        assert engine._scene_graph.content_source is empty
        assert engine._scene_graph.active_scene_source is None
    finally:
        engine.shutdown()


def test_content_presentation_preserves_layer_order_and_keeps_outgoing_placeholder():
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    graph = LibobsSceneGraph(runtime)
    graph.hydrate(_MEDIA_DOC, {"virtual_camera": "s1"}, None)
    origin = graph._scenes["s1"]
    placeholder = origin.items[0].source
    media = object()
    try:
        with graph.content_presentation(media) as prepared:
            candidate = prepared.scenes["s1"]
            assert candidate.items[0].source is media
            assert candidate.items[1].source is origin.items[1].source
            assert origin.items[0].source is placeholder
            assert placeholder.released == 0
            prepared.commit()
        assert graph.content_source is media
        assert graph._scenes["s1"] is candidate
        assert origin.items[0].source is placeholder
        assert placeholder.released == 0
    finally:
        graph.shutdown()
    assert placeholder.released == 1


def test_content_modes_share_foreground_and_keep_idle_out_of_media_only_nested_layers():
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    graph = LibobsSceneGraph(runtime)
    idle, empty, foreground = object(), object(), object()
    document = {
        "sources": [
            {
                "id": "presentation",
                "type": "solin_content",
                "configuration": {"mode": "presentation"},
            },
            {"id": "only", "type": "solin_content", "configuration": {"mode": "media_only"}},
            {
                "id": "nested",
                "type": "scene_reference",
                "configuration": {"target_scene_id": "child"},
            },
        ],
        "scenes": [
            {
                "id": "child",
                "layers": [
                    {"id": "combined", "source_id": "presentation"},
                    {"id": "media", "source_id": "only"},
                ],
            },
            {"id": "parent", "layers": [{"id": "reference", "source_id": "nested"}]},
        ],
    }
    try:
        graph.hydrate(document, {}, idle, media_only_source=empty)
        origin = graph._scenes["child"]
        assert [item.source for item in origin.items] == [idle, empty]
        with graph.content_presentation(foreground) as presentation:
            child = presentation.scenes["child"]
            parent = presentation.scenes["parent"]
            assert [item.source for item in child.items] == [foreground, foreground]
            assert parent.items[0].source is child.as_source()
            assert [item.source for item in origin.items] == [idle, empty]
            presentation.commit()
        with graph.content_presentation(idle, media_only_source=empty) as presentation:
            assert [item.source for item in presentation.scenes["child"].items] == [idle, empty]
            assert [item.source for item in child.items] == [foreground, foreground]
            presentation.commit()
    finally:
        graph.shutdown()


def test_content_identity_is_defined_by_type_and_never_by_a_reserved_id():
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    graph = LibobsSceneGraph(runtime)
    content = object()
    try:
        graph.hydrate(
            {
                "sources": [
                    {
                        "id": "solin.content.current",
                        "type": "color",
                        "configuration": {"color": "#00FF00"},
                    }
                ],
                "scenes": [
                    {"id": "s", "layers": [{"id": "l", "source_id": "solin.content.current"}]}
                ],
            },
            {},
            content,
        )
        source = graph._scenes["s"].items[0].source
        assert source is not content
        assert source.settings["color"] == 0xFF00FF00
        assert graph._content_items == []
    finally:
        graph.shutdown()


def test_media_only_without_a_presentation_source_starts_transparent_without_idle_resources():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    try:
        document = {
            "sources": [{"id": "only", "type": "solin_content",
                         "configuration": {"mode": "media_only"}}],
            "scenes": [{"id": "s", "layers": [{"id": "l", "source_id": "only"}]}],
        }
        assert _ack_from_envelope(engine.handle(_request("hydrate", {
            "document": document, "active_scenes": {"virtual_camera": "s"},
        }))).applied
        graph = engine._scene_graph
        empty = graph.content_source
        assert empty.settings["color"] == 0
        assert graph._scenes["s"].items[0].source is empty
        assert engine._idle_presentations == {}
        assert engine._idle_source._producer is None
        prepared = engine.handle(_request("prepare_scene", {
            "bus_id": "virtual_camera", "scene_id": "s",
            "content_media_epoch": 1, "content_source_kind": "idle",
        }))
        assert prepared.message_type == "scene_prepared"
        assert _ack_from_envelope(engine.handle(_request("take_prepared", {
            "bus_id": "virtual_camera", "preparation_token": prepared.payload["preparation_token"],
        }))).applied
        assert graph.content_source is empty
        assert engine._idle_presentations == {}
    finally:
        engine.shutdown()


def test_idle_preparation_binds_configuration_revision_and_never_replaces_a_stale_origin():
    from solin.core.scenes.idle import IdleScreenState

    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    try:
        assert _ack_from_envelope(engine.handle(_request("hydrate", {
            "document": _MEDIA_DOC, "active_scenes": {"virtual_camera": "s1"},
        }))).applied
        graph = engine._scene_graph
        original = graph.active_scene_source
        prepared = engine.handle(_request("prepare_scene", {
            "bus_id": "virtual_camera", "scene_id": "s1",
            "content_source_kind": "idle", "content_media_epoch": 2,
        }))
        assert prepared.message_type == "scene_prepared"
        assert _ack_from_envelope(engine.handle(_request("set_idle_screen", {
            "idle_screen": IdleScreenState(revision=1).to_record(),
        }))).applied
        taken = engine.handle(_request("take_prepared", {
            "bus_id": "virtual_camera", "preparation_token": prepared.payload["preparation_token"],
        }))
        assert not _ack_from_envelope(taken).applied
        assert taken.payload["error_code"] == "source_unavailable"
        assert graph.active_scene_source is original
        assert engine._prepared_content == {}
        for bus in ("virtual_camera", "media_windows"):
            prepared = engine.handle(_request("prepare_scene", {
                "bus_id": bus, "scene_id": "s1",
                "content_source_kind": "idle", "content_media_epoch": 3,
            }))
            assert prepared.message_type == "scene_prepared"
            assert _ack_from_envelope(engine.handle(_request("take_prepared", {
                "bus_id": bus, "preparation_token": prepared.payload["preparation_token"],
            }))).applied
        assert graph.active_scene_source is not original
        assert engine._projection_route.scene_source is graph.active_scene_source
        assert engine._current_content_source((ContentSourceKind.IDLE, 3)) is graph.content_source
    finally:
        engine.shutdown()


def test_libobs_media_source_open_applies_volume_speed_and_local_flag():
    from solin.core.scenes.libobs_media_source import LibobsMediaSource

    runtime = _CompositingRuntime()
    media = LibobsMediaSource(runtime)
    assert media.open("/v.mp4", is_local_file=True, volume_percent=50, speed_percent=200) is True
    src = _media_sources(runtime)[-1]
    assert src.settings["is_local_file"] is True and src.settings["local_file"] == "/v.mp4"
    assert src.settings.get("speed_percent") == 200
    assert src.volume == 0.5
    assert media.state == MediaPlaybackState.PLAYING  # autoplay


def test_engine_open_media_decodes_privately_without_changing_the_live_content():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    events: list[SceneIpcEnvelope] = []
    engine.set_event_sink(events.append)
    engine.handle(_request("hello"))
    engine.handle(_request("hydrate", {"document": _MEDIA_DOC,
                                        "active_scenes": {"virtual_camera": "s1"}}))

    opening = _request("open_media", {
        "path": "/clip.mp4", "is_local_file": True, "autoplay": True,
        "volume_percent": 80, "speed_percent": 100, "trim_start_ms": 0, "trim_end_ms": 0,
    })
    assert _ack_from_envelope(engine.handle(opening)).applied
    media = _media_sources(runtime)[-1]
    assert media.settings["local_file"] == "/clip.mp4"
    assert media.play_pause_calls == []  # Input update starts playback, without an early action.
    assert media.media_state == 1
    assert media.volume == 0.8
    assert all(i.source is not media for i in runtime.scenes[0].items)
    assert engine._effective_content_source() is not media
    event = _media_playback_event_from_envelope(events[-1])
    assert event.state.path == "/clip.mp4"
    assert event.state.state is MediaPlaybackState.PLAYING
    assert event.state.source_request_id == opening.request_id
    assert event.state.source_id == opening.payload["source_id"]
    engine.shutdown()


@pytest.mark.parametrize("has_video", [False, True], ids=["audio-only", "video"])
def test_native_track_selection_without_requested_frame(monkeypatch, has_video):
    from solin.core.media.obs_runtime import MediaTrackSelection

    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    events = []
    engine.set_event_sink(events.append)
    monkeypatch.setattr(engine, "_ensure_media_poller", lambda: None)
    selection = MediaTrackSelection.UNKNOWN
    monkeypatch.setattr(runtime, "media_track_selection", lambda _source: lambda: selection, raising=False)
    engine.handle(_request("hello"))
    try:
        engine.handle(_request("open_media", {
            "path": "/video.mp4", "content_media_epoch": 7, "autoplay": False,
        }))
        source = engine._media_source.source
        source.readiness.ready = False
        source.media_time = 40
        engine._emit_media_presentation()
        presentation_events = {"media_track_selected", "media_presentation_ready"}
        assert not any(event.message_type in presentation_events for event in events)

        selection = MediaTrackSelection.VIDEO if has_video else MediaTrackSelection.AUDIO_ONLY
        engine._emit_media_presentation()
        engine._emit_media_presentation()
        selected = [event for event in events if event.message_type == "media_track_selected"]
        assert len(selected) == 1, "A camera-only Take never hears that the video track was selected"
        assert selected[0].payload == {"content_media_epoch": 7, "has_video": has_video}
        assert not any(event.message_type == "media_presentation_ready" for event in events)
        engine._sample_media()
        engine._sample_media()
        assert source.play_pause_calls == [True]
        assert not source.readiness.ready
        engine._emit_media_presentation()
        ready = [event for event in events if event.message_type == "media_presentation_ready"]
        assert len(ready) == (0 if has_video else 1)
    finally:
        engine.shutdown()


@pytest.mark.parametrize("visual_consumer", ["take_before", "take_after", "preview", None])
def test_native_readiness_notifies_visual_consumers_after_upload_and_replay(monkeypatch, visual_consumer):
    runtime = _CompositingRuntime()
    if visual_consumer == "preview":
        update = _FakeVideoReadiness.update

        def update_before_first_upload(watch, settings):
            update(watch, settings)
            watch.ready = False

        monkeypatch.setattr(_FakeVideoReadiness, "update", update_before_first_upload)
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    events = []
    engine.set_event_sink(events.append)
    monkeypatch.setattr(engine, "_ensure_media_poller", lambda: None)
    engine.handle(_request("hello"))
    _hydrate_media_graph(engine, None)

    def prepare():
        engine.handle(_request("prepare_scene", {
            "bus_id": "virtual_camera", "scene_id": "s1", "content_media_epoch": 7,
            "content_source_kind": "native_media",
        }))

    try:
        if visual_consumer == "take_before":
            prepare()
        engine.handle(_request("open_media", {
            "path": "/video.mp4", "content_media_epoch": 7, "autoplay": False,
        }))
        source = engine._media_source.source
        source.readiness.ready = False
        if visual_consumer == "take_after":
            prepare()
        if visual_consumer == "preview":
            engine._window_output._display_factory = _FakeDisplay
            assert _ack_from_envelope(engine.handle(_request("set_window_targets", {
                "window_targets": [_window_target(1, bus_id="preview")],
            }))).applied
            source.media_time = 40
            engine._sample_media()
            engine._sample_media()
            assert source.play_pause_calls == []
        engine._emit_media_presentation()
        assert not any(event.message_type == "media_presentation_ready" for event in events)
        source.readiness.ready = True
        source._state = 1
        engine._sample_media()
        if visual_consumer == "preview":
            assert source.play_pause_calls == [True]
        engine._emit_media_presentation()
        assert not any(event.message_type == "media_presentation_ready" for event in events)
        source._state = 4
        engine._sample_media()
        engine._emit_media_presentation()
        engine._emit_media_presentation()
        ready = [event for event in events if event.message_type == "media_presentation_ready"]
        assert len(ready) == 1
        decoded = _media_presentation_event_from_envelope(ready[0])
        assert decoded.content_media_epoch == 7
        assert decoded.has_video
        assert decoded.session_id == "sess-1" and decoded.process_generation == "gen-1"
        source._state = 6  # ended
        engine.handle(_request("control_media", {"action": "restart"}))
        engine._emit_media_presentation()
        assert len([event for event in events if event.message_type == "media_presentation_ready"]) == 1
        source.readiness.ready = True
        engine._emit_media_presentation()
        assert len([event for event in events if event.message_type == "media_presentation_ready"]) == 2
        engine.handle(_request("control_media", {"action": "close"}))
        engine._emit_media_presentation()
        assert len([event for event in events if event.message_type == "media_presentation_ready"]) == 2
    finally:
        engine.shutdown()


@pytest.mark.parametrize("epoch", [True, -1, 2**64, "7", None])
def test_media_video_readiness_rejects_invalid_epochs(epoch):
    with pytest.raises(ValueError):
        _media_presentation_event_from_envelope(_request(
            "media_presentation_ready", {"content_media_epoch": epoch, "has_video": True},
        ))


@pytest.mark.parametrize("payload", [
    {},
    {"content_media_epoch": 7},
    {"content_media_epoch": 7, "has_video": 1},
    {"content_media_epoch": 7, "has_video": False, "extra": True},
])
@pytest.mark.parametrize("message_type", ["media_track_selected", "media_presentation_ready"])
def test_media_video_readiness_rejects_invalid_payload_fields(payload, message_type):
    with pytest.raises(ValueError):
        _media_presentation_event_from_envelope(_request(message_type, payload))


@pytest.mark.parametrize("message_type", ["media_track_selected", "media_presentation_ready"])
def test_media_presentation_is_an_unsolicited_event_from_only_the_current_sidecar(message_type):
    engine = create_libobs_scene_engine()
    engine._session_id, engine._process_generation = "sess-1", "gen-1"
    events = []
    unsubscribe = engine.subscribe(events.append)
    event = _request(message_type, {"content_media_epoch": 7, "has_video": False})
    try:
        engine._receive(replace(event, process_generation="old-generation"), "old-generation")
        engine._receive(replace(event, session_id="another-session"), "gen-1")
        assert events == []
        engine._receive(event, "gen-1")
        assert events == [_media_presentation_event_from_envelope(event)]
        assert engine._pending == {}
    finally:
        unsubscribe()


def test_native_prepare_before_open_publishes_only_at_take_and_preserves_other_outputs():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    graph = engine._scene_graph
    image = object()
    _hydrate_media_graph(engine, image)
    origin = graph._scenes["s1"]
    engine._projection_route.set_scene("s1", origin.as_source())
    engine._preview_egress.set_scene_source(origin.as_source())
    try:
        prepared = engine.handle(_request("prepare_scene", {
            "bus_id": "virtual_camera", "scene_id": "s1", "content_media_epoch": 7,
            "content_source_kind": "native_media",
            "transition": {"kind": "dissolve", "duration_ms": 350},
        }))
        assert prepared.message_type == "scene_prepared"  # no decoder or ingress wait
        assert _ack_from_envelope(engine.handle(_request("open_media", {
            "path": "/video.mp4", "content_media_epoch": 7,
        }))).applied
        media = engine._media_source.source
        assert graph.content_source is engine._effective_content_source() is image
        assert origin.items[0].source is image
        response = engine.handle(_request("take_prepared", {
            "preparation_token": prepared.payload["preparation_token"],
            "bus_id": "virtual_camera", "scene_id": "s1",
        }))
        assert _ack_from_envelope(response).applied
        assert graph.content_source is media
        assert graph.active_scene_source is graph._scenes["s1"].as_source()
        assert graph.active_scene_source is not origin.as_source()
        assert origin.items[0].source is image and origin.released == 0
        assert engine._projection_route.scene_source is origin.as_source()
        assert engine._preview_egress.scene_source is origin.as_source()
    finally:
        engine.shutdown()


@pytest.mark.parametrize("failure", ["unready", "superseded", "closed", "rejected"])
def test_native_content_take_failure_never_replaces_the_live_image(failure, monkeypatch):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    graph = engine._scene_graph
    image = object()
    _hydrate_media_graph(engine, image)
    origin = graph._scenes["s1"]
    try:
        engine.handle(_request("open_media", {"path": "/video.mp4", "content_media_epoch": 7}))
        prepared = engine.handle(_request("prepare_scene", {
            "bus_id": "virtual_camera", "scene_id": "s1", "content_media_epoch": 7,
            "content_source_kind": "native_media",
        }))
        media = engine._media_source.source
        if failure == "unready":
            # Valid async dimensions do not establish a completed native upload.
            media.readiness.ready = False
        elif failure == "superseded":
            engine.handle(_request("open_media", {"path": "/next.mp4", "content_media_epoch": 8}))
        elif failure == "closed":
            engine.handle(_request("control_media", {"action": "close"}))
        else:
            monkeypatch.setattr(graph._transition, "start", lambda *_: False)
        take = _request("take_prepared", {
            "preparation_token": prepared.payload["preparation_token"],
            "bus_id": "virtual_camera", "scene_id": "s1",
        })
        if failure == "unready":
            take = replace(take, deadline_monotonic_ms=int(time.monotonic() * 1000))
        ack = _ack_from_envelope(engine.handle(take))
        assert not ack.applied
        if failure == "unready":
            assert ack.error_code == "source_unavailable"
        assert graph.content_source is image and graph._scenes["s1"] is origin
        assert graph.active_scene_source is origin.as_source()
        assert origin.items[0].source is image and origin.released == 0
    finally:
        engine.shutdown()


def test_failed_video_replacement_keeps_the_committed_picture_alive(monkeypatch):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    graph = engine._scene_graph
    _hydrate_media_graph(engine, object())
    try:
        engine.handle(_request("open_media", {"path": "/video.mp4", "content_media_epoch": 1}))
        _take_native_content(engine)
        origin = graph._scenes["s1"]
        media = engine._media_source.source
        prepared = engine.handle(_request("prepare_scene", {
            "bus_id": "virtual_camera", "scene_id": "s1", "content_media_epoch": 2,
            "content_source_kind": "native_media",
        }))
        monkeypatch.setattr(engine._media_source, "open", lambda *_args, **_kwargs: False)
        assert not _ack_from_envelope(engine.handle(_request("open_media", {
            "path": "/missing.mp4", "content_media_epoch": 2,
        }))).applied
        media.showing = False
        engine.handle(_request("ping"))
        assert not _ack_from_envelope(engine.handle(_request("take_prepared", {
            "preparation_token": prepared.payload["preparation_token"],
            "bus_id": "virtual_camera", "scene_id": "s1",
        }))).applied
        assert graph.content_source is media and graph._scenes["s1"] is origin
        assert origin.items[0].source is media
        assert media.stops == media.released == 0
    finally:
        engine.shutdown()


def test_audio_open_preserves_a_prepared_app_visual_presentation():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    graph = engine._scene_graph
    first, image = object(), object()
    _hydrate_media_graph(engine, first)
    engine._content_consumer = _PreparedContentConsumer(image, lambda *_args, **_kwargs: True)
    try:
        prepared = engine.handle(_request("prepare_scene", {
            "bus_id": "virtual_camera", "scene_id": "s1", "content_media_epoch": 3,
        }))
        assert _ack_from_envelope(engine.handle(_request("open_media", {"path": "/audio.mp3"}))).applied
        audio = engine._media_source.source
        assert audio.media_state == MediaPlaybackState.PLAYING
        assert graph.content_source is first
        assert _ack_from_envelope(engine.handle(_request("take_prepared", {
            "bus_id": "virtual_camera", "scene_id": "s1",
            "preparation_token": prepared.payload["preparation_token"],
        }))).applied
        assert graph.content_source is image
        assert audio.media_state == MediaPlaybackState.PLAYING
    finally:
        engine.shutdown()


@pytest.mark.parametrize("replacement", ["new_channel", "removed"])
def test_ingress_replacement_preserves_committed_source_ownership_until_a_new_take(
    replacement, monkeypatch,
):
    from solin.core.media import obs_frame_source
    from solin.core.scenes.content_frame_channel import SharedFrameChannelWriter

    class FrameSource:
        def __init__(self):
            self.source = _FakeColorSource("frames", "frames", {"width": 2, "height": 2})
            self.source.showing = False
            self.released = 0

        def push_bgra(self, *_args, **_kwargs):
            return True

        def release(self):
            self.released += 1

    sources = []
    cancellations = []

    def create(*_args, cancelled):
        assert isinstance(cancelled, threading.Event)
        assert not cancelled.is_set()
        cancellations.append(cancelled)
        source = FrameSource()
        sources.append(source)
        return source

    monkeypatch.setattr(obs_frame_source, "create_frame_source", create)
    first_channel, next_channel = SharedFrameChannelWriter(2, 2), SharedFrameChannelWriter(2, 2)
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    graph = engine._scene_graph

    def descriptor(channel):
        return {"transport": "shared_memory_bgra", "handle_token": channel.name, "width": 2, "height": 2}

    try:
        engine._reconcile_content_ingress(descriptor(first_channel))
        origin = sources[0]
        assert cancellations[0] is engine._content_consumer._stop
        _hydrate_media_graph(engine, origin.source)
        # Removing/replacing the producer must not mark its published source removed.
        engine._reconcile_content_ingress(descriptor(next_channel) if replacement == "new_channel" else None)
        assert cancellations[0].is_set()
        assert engine._effective_content_source() is origin.source
        assert origin.released == 0
        assert origin in engine._retired_frame_sources
        _hydrate_media_graph(engine, engine._effective_content_source())
        engine._collect_retired_presentations()
        assert graph.content_source is origin.source and origin.released == 0
        # Publish a new composition and advance all borrowed outputs.
        destination = object()
        with graph.content_presentation(destination) as presentation:
            prepared = graph.prepare("s1", "cut", 0, "virtual_camera")
            assert graph.take(prepared["token"], scene_source=presentation.scene_source("s1"))
            presentation.commit()
        engine._projection_route.set_scene("s1", graph.scene_source("s1"))
        engine._preview_egress.set_scene_source(graph.scene_source("s1"))
        engine._collect_retired_presentations()
        assert origin.released == 1 and engine._retired_frame_sources == []
    finally:
        engine.shutdown()
        for channel in (first_channel, next_channel):
            channel.close()
            channel.unlink()
    assert all(source.released == 1 for source in sources)
    assert all(cancelled.is_set() for cancelled in cancellations)


def test_engine_control_media_drives_transport_with_trim_offset():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.set_event_sink(lambda _e: None)
    engine.handle(_request("hello"))
    engine.handle(_request("open_media", {"path": "/c.mp4", "is_local_file": True,
                                          "trim_start_ms": 2000}))
    media = _media_sources(runtime)[-1]
    assert media.media_time == 2000  # the native decoder opens at the trim start
    media.readiness.ready = True
    engine._media_source.apply_startup_transport()

    engine.handle(_request("control_media", {"action": "pause"}))
    assert media.play_pause_calls[-1] is True
    engine.handle(_request("control_media", {"action": "play"}))
    assert media.play_pause_calls[-1] is False
    engine.handle(_request("control_media", {"action": "seek", "position_ms": 5000}))
    assert media.media_time == 7000  # trim-relative 5000 → absolute 5000+2000
    engine.handle(_request("control_media", {"action": "restart"}))
    assert media.restarts == 1 and media.media_time == 2000
    engine.shutdown()


@pytest.mark.parametrize("slot", [0, 1])
@pytest.mark.parametrize("duration", [0, 140_000])
@pytest.mark.parametrize("terminal_state", [MediaPlaybackState.ENDED, MediaPlaybackState.ERROR])
def test_native_terminal_state_survives_a_decoder_position_reset(slot, duration, terminal_state):
    """Completion and failure come from the decoder, not a duration estimate."""
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    try:
        response = engine.handle(_request("open_media", {
            "path": "https://cdn.example/media.mp3", "is_local_file": False, "slot": slot,
        }))
        assert _ack_from_envelope(response).applied
        engine._stop_media_poller()
        media = _media_sources(runtime)[-1]
        media.media_time = 30_000
        media._duration = duration
        engine._sample_media(slot)
        media._state = terminal_state
        media.media_time = 0
        snapshot = engine._sample_media(slot)
        assert snapshot.state == terminal_state
        assert snapshot.position_ms == 0
        assert snapshot.duration_ms == duration
        assert snapshot.path == "https://cdn.example/media.mp3"
    finally:
        engine.shutdown()


@pytest.mark.parametrize("slot, retire", [(0, "detach_presentation"), (1, "close")])
def test_failed_retirement_releases_only_the_open_that_never_started(monkeypatch, slot, retire):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    events = []
    engine.set_event_sink(events.append)
    engine.handle(_request("hello"))

    def released_ids():
        return [
            event.request_id for event in events
            if event.message_type == "media_playback_state"
            and event.payload["state"] == MediaPlaybackState.STOPPED
            and not event.payload["path"]
        ]

    try:
        original = _request("open_media", {"path": "/first.mp4", "slot": slot}, request_id="first")
        assert _ack_from_envelope(engine.handle(original)).applied
        decoder = _media_sources(runtime)[-1]
        decoder.showing = False  # No scene has taken the decoder in this test.

        def fail_detach():
            raise RuntimeError("native presentation could not detach")

        with monkeypatch.context() as patch:
            patch.setattr(engine._media_for_slot(slot), retire, fail_detach)
            rejected = _request("open_media", {"path": "/second.mp4", "slot": slot}, request_id="second")
            assert not _ack_from_envelope(engine.handle(rejected)).applied
            engine.handle(_request("ping"))
            assert _media_sources(runtime)[-1] is decoder and decoder.released == 0
            assert released_ids() == [rejected.request_id]

        close = _request("control_media", {"action": "close", "slot": slot})
        assert _ack_from_envelope(engine.handle(close)).applied
        engine.handle(_request("ping"))
        assert released_ids() == [rejected.request_id, original.request_id]
    finally:
        engine.shutdown()


def test_engine_control_media_close_retires_a_silent_picture_and_stops_poller():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    events = []
    engine.set_event_sink(events.append)
    engine.handle(_request("hello"))
    engine.handle(_request("hydrate", {"document": _MEDIA_DOC,
                                        "active_scenes": {"virtual_camera": "s1"}}))
    opened = _request(
        "open_media", {"path": "/c.mp4", "is_local_file": True, "content_media_epoch": 1},
        request_id="original-video",
    )
    engine.handle(opened)
    _take_native_content(engine)
    media = _media_sources(runtime)[-1]
    assert engine._media_poller is not None  # poller running while media is open

    ack = _ack_from_envelope(engine.handle(_request("control_media", {"action": "close"})))
    assert ack.applied is True
    assert media.stops == media.released == 0
    assert media.volume == 0.0 and media.play_pause_calls[-1] is True
    assert engine._media_source.source is None
    assert any(source is media for source, _ in engine._retired_media_sources)
    assert engine._media_poller is None  # poller stopped
    assert any(i.source is media for i in engine._scene_graph._scenes["s1"].items)
    engine.handle(_request("control_media", {"action": "close"}))
    assert any(source is media for source, _ in engine._retired_media_sources)  # repeated close preserves the picture
    engine.handle(_request("ping"))
    assert media.stops == media.released == 0  # at least one output still shows it
    media.showing = False
    engine.handle(_request("ping"))
    assert media.stops == media.released == 0  # committed composition still owns it
    assert any(source is media for source, _ in engine._retired_media_sources)
    def releases():
        return [
            event for event in events
            if event.message_type == "media_playback_state"
            and event.request_id == opened.request_id
            and event.payload["state"] == MediaPlaybackState.STOPPED
            and not event.payload["path"]
        ]

    assert releases() == []
    engine.shutdown()
    assert media.released == 1
    assert len(releases()) == 1


class _PreparedContentConsumer:
    def __init__(self, source, wait_for_epoch):
        self.source = source
        self.wait_for_epoch = wait_for_epoch

    def source_for_epoch(self, epoch):
        return self.source if self.wait_for_epoch(epoch, deadline=time.monotonic()) else None

    def collect_unused_sources(self, _references):
        pass

    def stop(self):
        pass


def test_content_presentation_clones_nested_compositions_and_retains_borrowed_origin():
    from copy import deepcopy
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    document = deepcopy(_MEDIA_DOC)
    for child, parent in (("s1", "s2"), ("s2", "s3")):
        source_id = f"reference-{child}"
        document["sources"].append({
            "id": source_id, "type": "scene_reference",
            "configuration": {"target_scene_id": child},
        })
        document["scenes"].append({"id": parent, "layers": [{
            "id": f"layer-{parent}", "source_id": source_id, "visible": True,
        }]})
    runtime = _CompositingRuntime()
    graph = LibobsSceneGraph(runtime)
    first, second = object(), object()
    graph.hydrate(document, {"virtual_camera": "s3"}, first)
    origins = dict(graph._scenes)
    original_items = {key: tuple(scene.items) for key, scene in origins.items()}
    sources_created = len(runtime.sources)
    try:
        with graph.content_presentation(second) as preparation:
            assert graph._scenes == origins  # staging does not publish new compositions
            assert graph.content_source is first
            assert preparation.scenes["s1"].items[0].source is second
            assert preparation.scenes["s1"].items[1].source is origins["s1"].items[1].source
            assert preparation.scenes["s2"].items[0].source is preparation.scene_source("s1")
            assert preparation.scenes["s3"].items[0].source is preparation.scene_source("s2")
            assert len(runtime.sources) == sources_created  # share cameras/overlay sources
            preparation.commit()
            preparation.commit()  # accepted handoff is idempotent
        assert all(tuple(scene.items) == original_items[key] for key, scene in origins.items())
        assert origins["s1"].items[0].source is first
        assert all(graph._scenes[key] is not origins[key] for key in origins)
        assert first in graph.content_sources and second in graph.content_sources
        graph.collect_retired_scenes((origins["s3"].as_source(),))
        assert all(scene.released == 0 for scene in origins.values())
        origins["s2"].as_source().showing = True
        graph.collect_retired_scenes(())
        assert all(scene.released == 0 for scene in origins.values())
        origins["s2"].as_source().showing = False
        graph.collect_retired_scenes(())
        assert all(scene.released == 1 for scene in origins.values())
        assert first not in graph.content_sources and second in graph.content_sources
        graph.collect_retired_scenes(())
    finally:
        graph.shutdown()
    assert all(scene.released == 1 for scene in runtime.scenes)


def test_cancelled_content_presentation_releases_candidates_without_changing_live_scenes():
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    graph = LibobsSceneGraph(runtime)
    first, second = object(), object()
    graph.hydrate(_MEDIA_DOC, {"virtual_camera": "s1"}, first)
    origin = graph._scenes["s1"]
    try:
        with graph.content_presentation(second) as preparation:
            candidate = preparation.scenes["s1"]
            assert candidate.items[0].source is second
        assert candidate.released == 1
        assert origin.released == 0
        assert graph._scenes["s1"] is origin and origin.items[0].source is first
        assert graph.content_source is first
        assert graph._retired_presentations == []
    finally:
        graph.shutdown()


def test_program_rejected_content_take_never_publishes_staged_composition(monkeypatch):
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    graph = LibobsSceneGraph(runtime)
    first, second = object(), object()
    graph.hydrate(_MEDIA_DOC, {"virtual_camera": "s1"}, first)
    origin = graph._scenes["s1"]
    try:
        prepared = graph.prepare("s1", "cut", 0)
        monkeypatch.setattr(graph._transition, "start", lambda *_: False)
        with graph.content_presentation(second) as presentation:
            candidate = presentation.scenes["s1"]
            assert not graph.take(prepared["token"], scene_source=presentation.scene_source("s1"))
        assert graph.active_scene_source is origin.as_source()
        assert graph._scenes["s1"] is origin
        assert graph.content_source is first and candidate.released == 1
    finally:
        graph.shutdown()


def test_content_epoch_superseded_while_staging_never_starts_take(monkeypatch):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    old_image, new_image = object(), object()
    ready_epoch = 2
    engine._content_consumer = _PreparedContentConsumer(
        new_image, lambda epoch, **_: epoch == ready_epoch,
    )
    try:
        graph = engine._scene_graph
        _hydrate_media_graph(engine, old_image)
        prepared = engine.handle(_request("prepare_scene", {
            "bus_id": "virtual_camera", "scene_id": "s1", "content_media_epoch": 2,
        }))
        apply_geometry = graph._apply_item_geometry

        def supersede(*args):
            nonlocal ready_epoch
            ready_epoch = 3
            return apply_geometry(*args)

        monkeypatch.setattr(graph, "_apply_item_geometry", supersede)
        response = engine.handle(_request("take_prepared", {
            "bus_id": "virtual_camera", "scene_id": "s1",
            "preparation_token": prepared.payload["preparation_token"],
        }))
        assert not _ack_from_envelope(response).applied
        assert response.payload["error_code"] == "source_unavailable"
        assert graph._transition.starts == []
        assert graph.content_source is old_image
        assert runtime.scenes[0].released == 0 and runtime.scenes[1].released == 1
    finally:
        engine.shutdown()


@pytest.mark.parametrize("accept", [False, True], ids=["cancelled", "accepted"])
def test_new_ingress_epoch_keeps_committed_image_until_accepted_take(accept):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    old_image, new_image = object(), object()
    consumer = _PreparedContentConsumer(new_image, lambda epoch, **_: epoch == 2)
    engine._content_consumer = consumer
    try:
        graph = engine._scene_graph
        _hydrate_media_graph(engine, old_image)
        prepared = engine.handle(_request("prepare_scene", {
            "bus_id": "virtual_camera", "scene_id": "s1", "content_media_epoch": 2,
        }))
        assert prepared.message_type == "scene_prepared"
        assert engine._effective_content_source() is old_image
        assert graph.content_source is old_image
        assert old_image in graph.content_sources
        if not accept:
            engine.handle(_request("cancel_preparation"))
        response = engine.handle(_request("take_prepared", {
            "bus_id": "virtual_camera", "scene_id": "s1",
            "preparation_token": prepared.payload["preparation_token"],
        }))
        assert _ack_from_envelope(response).applied is accept
        expected = new_image if accept else old_image
        assert graph.content_source is engine._effective_content_source() is expected
        assert all(record["item"].source is expected for record in graph._content_items)
    finally:
        engine.shutdown()


@pytest.mark.parametrize("replacement", ["ingress", "video", "shutdown"])
def test_retired_media_never_restores_stale_ingress_and_releases_on_replacement(replacement):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    engine.handle(_request("hydrate", {"document": _MEDIA_DOC,
                                        "active_scenes": {"virtual_camera": "s1"}}))
    frame_source = object()
    ready_epochs = set()
    engine._content_consumer = _PreparedContentConsumer(
        source=frame_source,
        wait_for_epoch=lambda epoch, **_: epoch in ready_epochs,
    )
    try:
        with engine._scene_graph.content_presentation(frame_source) as presentation:
            presentation.commit()
        engine.handle(_request("open_media", {"path": "/c.mp4", "content_media_epoch": 1}))
        _take_native_content(engine)
        media = _media_sources(runtime)[-1]
        engine.handle(_request("control_media", {"action": "close"}))
        assert engine._effective_content_source() is media
        assert any(i.source is media for i in engine._scene_graph._scenes["s1"].items)
        assert all(i.source is not frame_source for i in engine._scene_graph._scenes["s1"].items)

        prepare = {"bus_id": "virtual_camera", "scene_id": "s1",
                   "transition": {"kind": "cut", "duration_ms": 0}, "content_media_epoch": 3}
        response = engine.handle(_request("prepare_scene", prepare))
        assert response.message_type == "error"
        assert response.payload["error_code"] == "source_unavailable"
        assert engine._effective_content_source() is media
        ready_epochs.add(3)
        unknown = engine.handle(_request("prepare_scene", {**prepare, "scene_id": "missing"}))
        assert unknown.message_type == "error"
        assert media.released == 0  # even ready pixels cannot commit an invalid destination

        if replacement == "ingress":
            prepared = engine.handle(_request("prepare_scene", prepare))
            assert prepared.message_type == "scene_prepared"
            assert engine._effective_content_source() is media  # prepare never changes live pixels
            ack = engine.handle(_request("take_prepared", {
                "preparation_token": prepared.payload["preparation_token"],
                "bus_id": "virtual_camera", "scene_id": "s1",
            }))
            assert _ack_from_envelope(ack).applied
            assert engine._effective_content_source() is frame_source
            assert any(
                record["item"].source is frame_source for record in engine._scene_graph._content_items
            )
        elif replacement == "video":
            assert _ack_from_envelope(engine.handle(_request("open_media", {"path": "/next.mp4", "content_media_epoch": 2}))).applied
            assert engine._effective_content_source() is media
            _take_native_content(engine, epoch=2)
            assert engine._effective_content_source() is _media_sources(runtime)[-1]
        else:
            engine.shutdown()
        if replacement != "shutdown":
            assert media.stops == media.released == 0  # an older graph may still show it
            media.showing = False
            engine.handle(_request("ping"))
            if replacement == "ingress":
                # Projection has not taken the new scene yet. Its retained
                # origin must remain valid even while that output is disabled.
                assert media.stops == media.released == 0
                engine._projection_route.set_scene("", None)
                engine._preview_egress.set_scene_source(None)
                engine.handle(_request("ping"))
        assert media.stops == media.released == 1
        assert not engine._retired_media_sources
    finally:
        engine.shutdown()


@pytest.mark.parametrize("completion", ["cancelled", "superseded", "rejected", "new_video"])
def test_prepared_content_does_not_replace_retired_video_until_a_current_take(completion, monkeypatch):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    ready_epoch = 3
    frame = object()
    engine._content_consumer = _PreparedContentConsumer(
        source=frame, wait_for_epoch=lambda epoch, **_: epoch == ready_epoch,
    )
    try:
        _hydrate_media_graph(engine, frame)
        engine.handle(_request("open_media", {"path": "/video.mp4", "content_media_epoch": 1}))
        _take_native_content(engine)
        media = engine._media_source.source
        engine.handle(_request("control_media", {"action": "close"}))
        bus_id = "media_windows" if completion == "rejected" else "virtual_camera"
        prepare_payload = {"bus_id": bus_id, "scene_id": "s1", "content_media_epoch": 3}
        prepared = engine.handle(_request("prepare_scene", prepare_payload))
        assert prepared.message_type == "scene_prepared"
        assert any(item.source is media for item in engine._scene_graph._scenes["s1"].items)
        if completion == "cancelled":
            engine.handle(_request("cancel_preparation"))
        elif completion == "superseded":
            ready_epoch = 4
        elif completion == "rejected":
            monkeypatch.setattr(engine._projection_route, "start", lambda *_: False)
        else:
            engine.handle(_request("open_media", {"path": "/new-video.mp4", "content_media_epoch": 4}))
        current = engine._effective_content_source()
        response = engine.handle(_request("take_prepared", {
            "preparation_token": prepared.payload["preparation_token"],
            "bus_id": bus_id, "scene_id": "s1",
        }))
        assert not _ack_from_envelope(response).applied
        assert engine._effective_content_source() is current
        assert any(item.source is current for item in engine._scene_graph._scenes["s1"].items)
        assert media.stops == media.released == 0
        if completion == "rejected":
            monkeypatch.setattr(engine._projection_route, "start", lambda *_: True)
            retry = engine.handle(_request("prepare_scene", prepare_payload))
            assert _ack_from_envelope(engine.handle(_request("take_prepared", {
                "preparation_token": retry.payload["preparation_token"],
                "bus_id": bus_id, "scene_id": "s1",
            }))).applied
            assert engine._effective_content_source() is frame
    finally:
        engine.shutdown()


def test_each_prepared_content_token_revalidates_its_epoch_after_another_take():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    ready_epoch = 3
    frame = object()
    engine._content_consumer = _PreparedContentConsumer(
        source=frame, wait_for_epoch=lambda epoch, **_: epoch == ready_epoch,
    )
    try:
        _hydrate_media_graph(engine, frame)
        engine.handle(_request("open_media", {"path": "/video.mp4", "content_media_epoch": 1}))
        _take_native_content(engine)
        engine.handle(_request("control_media", {"action": "close"}))
        prepare = {"bus_id": "virtual_camera", "scene_id": "s1", "content_media_epoch": 3}
        first = engine.handle(_request("prepare_scene", prepare))
        second = engine.handle(_request("prepare_scene", prepare))
        take = {"bus_id": "virtual_camera", "scene_id": "s1"}
        assert _ack_from_envelope(engine.handle(_request("take_prepared", {
            **take, "preparation_token": first.payload["preparation_token"],
        }))).applied
        ready_epoch = 4
        rejected = engine.handle(_request("take_prepared", {
            **take, "preparation_token": second.payload["preparation_token"],
        }))
        assert not _ack_from_envelope(rejected).applied
        assert rejected.payload["error_code"] == "source_unavailable"
        assert engine._effective_content_source() is frame
    finally:
        engine.shutdown()


def test_content_source_replacement_failure_keeps_live_items_and_can_retry(monkeypatch):
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    graph = LibobsSceneGraph(runtime)
    previous = object()
    destination = object()
    graph.hydrate(_MEDIA_DOC, {"virtual_camera": "s1"}, previous)
    origin = graph._scenes["s1"]
    items = tuple(origin.items)
    apply_geometry = graph._apply_item_geometry

    def fail_geometry(*_args):
        raise RuntimeError("geometry failed")

    monkeypatch.setattr(graph, "_apply_item_geometry", fail_geometry)
    with pytest.raises(RuntimeError, match="geometry failed"):
        with graph.content_presentation(destination) as presentation:
            presentation.commit()
    assert tuple(runtime.scenes[0].items) == items
    assert graph._content_source is previous
    monkeypatch.setattr(graph, "_apply_item_geometry", apply_geometry)
    with graph.content_presentation(destination) as presentation:
        presentation.commit()
    assert graph._content_source is destination
    assert any(item.source is destination for item in graph._scenes["s1"].items)
    assert all(item.source is not previous for item in graph._scenes["s1"].items)
    assert tuple(origin.items) == items
    graph.shutdown()


def test_content_staging_failure_does_not_consume_take_or_discard_video(monkeypatch):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    frame = object()
    engine._content_consumer = _PreparedContentConsumer(
        source=frame, wait_for_epoch=lambda *_args, **_kwargs: True,
    )
    try:
        graph = engine._scene_graph
        _hydrate_media_graph(engine, frame)
        engine.handle(_request("open_media", {"path": "/video.mp4", "content_media_epoch": 1}))
        _take_native_content(engine)
        media = engine._media_source.source
        engine.handle(_request("control_media", {"action": "close"}))
        prepared = engine.handle(_request("prepare_scene", {
            "bus_id": "media_windows", "scene_id": "s1", "content_media_epoch": 3,
        }))
        take = {"bus_id": "media_windows", "scene_id": "s1",
                "preparation_token": prepared.payload["preparation_token"]}
        starts = []
        monkeypatch.setattr(engine._projection_route, "start", lambda *_: starts.append(True) or True)
        geometry = graph._apply_item_geometry

        def fail_geometry(*_args):
            raise RuntimeError("geometry failed")

        monkeypatch.setattr(graph, "_apply_item_geometry", fail_geometry)
        with pytest.raises(RuntimeError, match="geometry failed"):
            engine.handle(_request("take_prepared", take))
        assert starts == []
        assert engine._effective_content_source() is media
        assert graph.pending_route(take["preparation_token"]) == "media_windows"
        assert all(item.source is not frame for item in engine._scene_graph._scenes["s1"].items)

        monkeypatch.setattr(graph, "_apply_item_geometry", geometry)
        assert _ack_from_envelope(engine.handle(_request("take_prepared", take))).applied
        assert starts == [True]
        assert engine._effective_content_source() is frame
        assert media.stops == media.released == 0
    finally:
        engine.shutdown()


def test_background_close_does_not_retire_or_replace_foreground_content():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    try:
        engine.handle(_request("open_media", {"path": "/video.mp4"}))
        foreground = engine._media_source.source
        engine.handle(_request("open_media", {"path": "/audio.mp3", "slot": 1}))
        background = engine._bg_media_source.source
        engine.handle(_request("control_media", {"action": "close", "slot": 1}))
        assert background.stops == background.released == 1
        assert engine._media_source.source is foreground
        assert not engine._retired_media_sources
        assert engine._effective_content_source() is None  # decoder was never taken
    finally:
        engine.shutdown()


@pytest.mark.parametrize("slot", [0, 1])
@pytest.mark.parametrize("reuse_request_id", [False, True], ids=["new-id", "reused-id"])
def test_close_retries_native_watch_removal_and_ignores_a_late_close(
    monkeypatch, slot, reuse_request_id,
):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    try:
        opening = _request("open_media", {"path": "/first.mp4", "slot": slot}, request_id="first")
        assert _ack_from_envelope(engine.handle(opening)).applied
        first = _media_sources(runtime)[-1]
        first.showing = False
        close = _request("control_media", {
            "action": "close", "slot": slot, "source_id": opening.payload["source_id"],
        })
        with monkeypatch.context() as patch:
            def fail_close():
                raise RuntimeError("watch removal failed")

            patch.setattr(first.readiness, "close", fail_close)
            rejected = _ack_from_envelope(engine.handle(close))
            assert not rejected.applied and rejected.error_code == "media_close_failed"
            assert first.released == 0

        assert _ack_from_envelope(engine.handle(close)).applied
        assert first.released == 1
        next_id = "first" if reuse_request_id else "next"
        next_open = _request("open_media", {"path": "/next.mp4", "slot": slot}, request_id=next_id)
        assert _ack_from_envelope(engine.handle(next_open)).applied
        replacement = _media_sources(runtime)[-1]
        assert _ack_from_envelope(engine.handle(close)).applied
        assert engine._media_for_slot(slot).source is replacement
        assert replacement.stops == replacement.released == 0

        replacement.showing = False
        close_next = _request("control_media", {
            "action": "close", "slot": slot, "source_id": next_open.payload["source_id"],
        })
        assert _ack_from_envelope(engine.handle(close_next)).applied
        assert replacement.released == 1
    finally:
        engine.shutdown()


@pytest.mark.parametrize("slot", [0, 1])
@pytest.mark.parametrize("observed", [True, False], ids=["native-marker", "unobserved"])
def test_media_release_follows_an_in_flight_playing_snapshot(monkeypatch, slot, observed):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    native_destroy_callbacks = []
    destroy_markers = []

    def observe_destruction(_source, callback):
        native_destroy_callbacks.append(callback)
        return callback

    if observed:
        monkeypatch.setattr(runtime, "observe_source_destruction", observe_destruction, raising=False)
        monkeypatch.setattr(runtime, "after_source_destruction", destroy_markers.append, raising=False)
    start_poller = engine._ensure_media_poller
    monkeypatch.setattr(engine, "_ensure_media_poller", lambda: None)
    engine.handle(_request("hello"))
    path = "/playing.mp4"
    opening = _request("open_media", {"path": path, "slot": slot}, request_id="playing")
    assert _ack_from_envelope(engine.handle(opening)).applied
    _media_sources(runtime)[-1].showing = False
    # Keep the poll worker running when the target slot closes.
    assert _ack_from_envelope(engine.handle(_request(
        "open_media", {"path": "/other.mp4", "slot": 1 - slot}, request_id="other",
    ))).applied

    sample_in_flight = threading.Event()
    resume_sample = threading.Event()
    decoded_states = []
    control_thread = threading.current_thread()
    event_lock = engine._media_event_lock

    class ObservableEventLock:
        def __enter__(self):
            if threading.current_thread() is control_thread:
                # Release must queue behind the in-flight sample without owning the decoder lock.
                assert engine._media_lock.acquire(blocking=False)
                engine._media_lock.release()
                resume_sample.set()
            event_lock.acquire()

        def __exit__(self, *_exc):
            event_lock.release()

    def sink(event):
        if event.message_type != "media_playback_state" or event.request_id != opening.request_id:
            return
        state = _media_playback_event_from_envelope(event).state
        if state.state is MediaPlaybackState.PLAYING:
            sample_in_flight.set()
            if not resume_sample.wait(timeout=5):
                return
        decoded_states.append((state.state, state.path))
        if state.source_released:
            # Before the fix, release enters the sink without taking the lock.
            resume_sample.set()

    monkeypatch.setattr(engine, "_media_event_lock", ObservableEventLock())
    engine.set_event_sink(sink)
    try:
        start_poller()
        assert sample_in_flight.wait(timeout=5)
        close = _request("control_media", {"action": "close", "slot": slot})
        assert _ack_from_envelope(engine.handle(close)).applied
        if observed:
            native_destroy_callbacks[0]()
            engine.poll_outputs()
            assert len(destroy_markers) == 1
            destroy_markers.pop()()
            engine.poll_outputs()
        engine._stop_media_poller()
        assert decoded_states == [
            (MediaPlaybackState.PLAYING, path),
            (MediaPlaybackState.STOPPED, ""),
        ]
    finally:
        resume_sample.set()
        engine.shutdown()


def test_reused_media_request_id_keeps_both_native_destroy_callbacks_alive():
    class Runtime(_CompositingRuntime):
        def __init__(self):
            super().__init__()
            self.callbacks = []
            self.markers = []

        def observe_source_destruction(self, _source, callback):
            self.callbacks.append(weakref.ref(callback))  # libobs borrows the trampoline
            return callback

        def after_source_destruction(self, callback):
            self.markers.append(callback)

        def shutdown(self):
            assert self.callbacks[-1]() is not None
            super().shutdown()

    runtime = Runtime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    events = []
    engine.set_event_sink(events.append)
    engine.handle(_request("hello"))

    def releases():
        return [
            (event.request_id, event.payload["source_id"]) for event in events
            if event.message_type == "media_playback_state"
            and _media_playback_event_from_envelope(event).state.source_released
        ]

    try:
        first_open = _request("open_media", {"path": "/first.mp4"}, request_id="reused")
        next_open = _request("open_media", {"path": "/next.mp4"}, request_id=first_open.request_id)
        for opening in (first_open, next_open):
            assert _ack_from_envelope(engine.handle(opening)).applied
        first_release = (first_open.request_id, first_open.payload["source_id"])
        next_release = (next_open.request_id, next_open.payload["source_id"])
        first, next_callback = runtime.callbacks
        assert first() is not None and next_callback() is not None
        old_source, current_source = _media_sources(runtime)
        old_source.showing = False
        engine.handle(_request("ping"))
        assert old_source.released == 1
        first()()
        engine.poll_outputs()
        assert first() is not None and releases() == []
        runtime.markers.pop(0)()
        engine.poll_outputs()
        assert first() is None and next_callback() is not None
        assert releases() == [first_release]
        assert current_source.released == 0

        current_source.showing = False
        assert _ack_from_envelope(engine.handle(_request("control_media", {"action": "close"}))).applied
        assert current_source.released == 1
        next_callback()()
        engine.poll_outputs()
        assert next_callback() is not None and releases() == [first_release]
        runtime.markers.pop(0)()
        engine.poll_outputs()
        assert next_callback() is None and releases() == [first_release, next_release]
        assert _ack_from_envelope(engine.handle(_request("open_media", {"path": "/shutdown.mp4"}))).applied
        shutdown_callback = runtime.callbacks[-1]
    finally:
        engine.shutdown()
    assert shutdown_callback() is None


@pytest.mark.parametrize("slot", [0, 1])
@pytest.mark.parametrize("cleanup_failure", ["release", "unwatch"])
@pytest.mark.parametrize("observed", [False, True], ids=["unobserved", "native-marker"])
def test_failed_open_ack_preserves_candidate_until_targeted_close(
    monkeypatch, slot, cleanup_failure, observed,
):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    destruction_callbacks = []
    destroy_markers = []

    def observe_destruction(_source, callback):
        destruction_callbacks.append(callback)
        return callback

    if observed:
        monkeypatch.setattr(runtime, "observe_source_destruction", observe_destruction, raising=False)
        monkeypatch.setattr(runtime, "after_source_destruction", destroy_markers.append, raising=False)

    watch_source = runtime.watch_source_video

    def watch_with_failed_update(source):
        watch = watch_source(source)

        def fail_update(_settings):
            raise RuntimeError("update failed")

        owner, method = (source, "release") if cleanup_failure == "release" else (watch, "close")
        cleanup = getattr(owner, method)

        def fail_cleanup_once():
            setattr(owner, method, cleanup)
            raise RuntimeError("candidate cleanup failed")

        monkeypatch.setattr(watch, "update", fail_update)
        monkeypatch.setattr(owner, method, fail_cleanup_once)
        return watch

    monkeypatch.setattr(runtime, "watch_source_video", watch_with_failed_update)
    hello = _request("hello", request_id="hello")
    opening = _request("open_media", {"path": "/candidate.mp4", "slot": slot}, request_id="candidate")
    close = _request("control_media", {
        "action": "close", "slot": slot, "source_id": opening.payload["source_id"],
    }, request_id="close-candidate")
    play = _request("control_media", {"action": "play", "slot": slot}, request_id="play")
    before_play = b"".join(map(encode_envelope, (hello, opening)))
    before_close = before_play + encode_envelope(play)
    wire = before_close + encode_envelope(close)
    sink = io.BytesIO()

    def replies():
        stream = io.BytesIO(sink.getvalue())
        return list(iter(lambda: read_envelope(stream), None))

    release_identity = (opening.request_id, opening.payload["source_id"])

    def releases():
        return [
            (event.request_id, event.payload["source_id"]) for event in replies()
            if event.message_type == "media_playback_state"
            and _media_playback_event_from_envelope(event).state.source_released
        ]

    class Source(io.BytesIO):
        def read(self, size=-1):
            if self.tell() == len(before_play):
                ack, = (
                    item for item in replies()
                    if item.request_id == opening.request_id and item.message_type in {"ack", "error"}
                )
                assert ack.message_type == "ack"
                outcome = _ack_from_envelope(ack)
                assert not outcome.applied and outcome.error_code == "media_open_failed"
                failure, = (
                    item for item in replies() if item.message_type == "media_playback_state"
                )
                assert (failure.request_id, failure.payload["source_id"]) == release_identity
                assert failure.payload["state"] == MediaPlaybackState.ERROR
                decoder, = _media_sources(runtime)
                assert decoder.released == 0 and releases() == []
            elif self.tell() == len(before_close):
                decoder, = _media_sources(runtime)
                assert not decoder.play_pause_calls
                assert engine._sample_media(slot) is None
            elif self.tell() == len(wire):
                decoder, = _media_sources(runtime)
                assert decoder.released == 1
                if observed:
                    assert releases() == []
                    destroyed, = destruction_callbacks
                    destroyed()
                    engine.poll_outputs()
                    assert releases() == []
                    marker, = destroy_markers
                    marker()
                    engine.poll_outputs()
                assert releases() == [release_identity]
            return super().read(size)

    serve(Source(wire), sink, engine=engine)
    ack, = (item for item in replies() if item.request_id == close.request_id)
    assert _ack_from_envelope(ack).applied
    assert _media_sources(runtime)[0].stops == 1


def test_serve_filters_only_idle_worker_events_when_media_reuses_idle_id(monkeypatch):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    engine._idle_definitions = ("idle-source",)
    old_idle = _request(
        "set_idle_screen", {"idle_screen": IdleScreenState(revision=1).to_record()},
        request_id="reused", sequence=1,
    )
    opening = _request("open_media", {"path": "/clip.mp4", "slot": 1}, request_id=old_idle.request_id)
    new_idle = _request(
        "set_idle_screen", {"idle_screen": IdleScreenState(revision=2).to_record()},
        request_id="new-idle", sequence=2,
    )
    close = _request("control_media", {
        "action": "close", "slot": 1, "source_id": opening.payload["source_id"],
    }, request_id="close")
    worker_waiting = threading.Event()
    resume_worker = threading.Event()
    worker_drained = threading.Event()
    idle = engine._idle_source
    apply = idle.apply
    cancel = engine.cancel_idle_preparation

    def apply_then_wait(state, deadline):
        apply(state, deadline)
        if state.revision == 1:
            worker_waiting.set()
            assert resume_worker.wait(5)

    def cancel_idle():
        resume_worker.set()
        cancel()

    monkeypatch.setattr(idle, "apply", apply_then_wait)
    monkeypatch.setattr(engine, "cancel_idle_preparation", cancel_idle)

    # A separate producer may also send source_health. Its type and ID are
    # identical to the obsolete worker's event, but its message must get through.
    reconcile = _request("ping", request_id=old_idle.request_id, sequence=3)
    handle = engine.handle

    def handle_with_health(request):
        if request == reconcile:
            engine._publish_idle_health(request, "")
        return handle(request)

    monkeypatch.setattr(engine, "handle", handle_with_health)
    first = encode_envelope(old_idle)
    wire = b"".join((first, *map(encode_envelope, (opening, new_idle, reconcile, close))))

    class Source(io.BytesIO):
        def read(self, size=-1):
            if self.tell() == len(first):
                assert worker_waiting.wait(5)
            elif self.tell() == len(wire):
                resume_worker.set()
                assert worker_drained.wait(5)
            return super().read(size)

    class Sink(io.BytesIO):
        def write(self, data):
            event = read_envelope(io.BytesIO(data))
            size = super().write(data)
            if event.message_type == "ack" and event.request_id == new_idle.request_id:
                worker_drained.set()
            return size

    sink = Sink()
    serve(Source(wire), sink, engine=engine)
    stream = io.BytesIO(sink.getvalue())
    replies = list(iter(lambda: read_envelope(stream), None))
    release, = [
        _media_playback_event_from_envelope(item) for item in replies
        if item.message_type == "media_playback_state"
        and _media_playback_event_from_envelope(item).state.source_released
    ]
    assert release.state.source_request_id == old_idle.request_id and release.state.slot == 1
    assert release.state.source_id == opening.payload["source_id"]
    assert [(item.request_id, item.sequence) for item in replies if item.message_type == "source_health"] == [
        (reconcile.request_id, reconcile.sequence),
        (new_idle.request_id, new_idle.sequence),
    ]
    old_reply, = (
        item for item in replies
        if item.message_type == "ack" and item.request_id == old_idle.request_id
        and item.sequence == old_idle.sequence
    )
    assert _ack_from_envelope(old_reply).error_code == "stale_revision"


def test_subprocess_close_target_survives_native_rejection_and_replacement():
    # Run the production framing, supervisor, and dispatch with a controllable
    # native boundary. No OBS install or graphics session is required.
    script = """
import runpy
import sys

from solin.core.scenes.libobs_sidecar import LibobsSidecarEngine, serve

Runtime = runpy.run_path(sys.argv[1])["_CompositingRuntime"]

class FailFirstWatchClose(Runtime):
    def watch_source_video(self, source):
        watch = super().watch_source_video(source)
        if not hasattr(self, "first_watch"):
            self.first_watch = watch
            original = watch.close

            def close_once():
                watch.close = original
                raise RuntimeError("watch removal failed")

            watch.close = close_once
        return watch

serve(sys.stdin.buffer, sys.stdout.buffer, engine=LibobsSidecarEngine(FailFirstWatchClose))
"""
    client = SubprocessSceneEngine(SceneEngineProcessConfig(
        executable=Path(sys.executable),
        arguments=("-c", script, str(Path(__file__).resolve())),
    ))
    first_release = threading.Event()
    next_release = threading.Event()

    def open_media(path, released):
        return client.open_media(
            path, is_local_file=True, slot=1,
            request_id="reused-open", deadline_ms=2000, source_released=released.set,
        )

    def close_media(request_id, source_id):
        return client.control_media(
            MediaControlAction.CLOSE, slot=1, source_id=source_id,
            request_id=request_id, deadline_ms=2000,
        ).result(3)

    try:
        client.start(session_id="close-target", deadline_ms=5000).result(6)
        first_source_id, first_open = open_media("/first.mp4", first_release)
        assert first_open.result(3).applied
        duplicate_release = threading.Event()
        _, duplicate_open = open_media("/duplicate.mp4", duplicate_release)
        with pytest.raises(SceneEngineProcessError, match="Duplicate scene engine request id"):
            duplicate_open.result(3)
        assert duplicate_release.is_set()

        rejected = close_media("close-first", first_source_id)
        assert not rejected.applied and rejected.error_code == "media_close_failed"
        assert not first_release.is_set()

        assert close_media("retire-first", first_source_id).applied
        assert first_release.wait(2)
        next_source_id, next_open = open_media("/replacement.mp4", next_release)
        assert next_open.result(3).applied
        assert first_source_id != next_source_id
        assert close_media("retry-first", first_source_id).applied
        assert not next_release.is_set()

        assert close_media("close-replacement", next_source_id).applied
        assert next_release.wait(2)
    finally:
        client.stop()


def test_engine_set_media_properties_updates_volume_and_speed():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.set_event_sink(lambda _e: None)
    engine.handle(_request("hello"))
    engine.handle(_request("open_media", {"path": "/c.mp4", "is_local_file": True}))
    media = _media_sources(runtime)[-1]

    ack = _ack_from_envelope(engine.handle(_request("set_media_properties", {
        "volume_percent": 50, "speed_percent": 100,
    })))
    assert ack.applied is True
    assert media.volume == 0.5 and media.settings.get("speed_percent", 100) == 100
    engine.shutdown()


@pytest.mark.parametrize("retirement", ["close", "replace", "disable-then-replace"])
def test_audio_activity_is_requested_and_running_analysis_holds_file_lease(monkeypatch, retirement):
    from solin.core.media.obs_runtime import MediaPresentationClock
    from solin.core.media.terminal_silence import TerminalSilenceAnalyzer, TerminalSilenceJob

    monkeypatch.setenv("SOLIN_PLAYBACK_SILENCE_HOLD_MS", "700")
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    events = []
    jobs = []
    meters = []

    def create_meter():
        meter = Mock()
        meters.append(meter)
        return meter

    def submit(_analyzer, path, window):
        completion = Future()
        assert completion.set_running_or_notify_cancel()
        job = TerminalSilenceJob(window, completion, threading.Event())
        jobs.append((path, job))
        return job

    monkeypatch.setattr(runtime.ob, "VolumeMeter", types.SimpleNamespace(create=create_meter), raising=False)
    monkeypatch.setattr(
        runtime, "media_presentation_clock",
        lambda _source: MediaPresentationClock(lambda: 0, lambda: None), raising=False,
    )
    monkeypatch.setattr(TerminalSilenceAnalyzer, "submit", submit)
    monkeypatch.setattr(engine, "_ensure_media_poller", lambda: None)
    engine.set_event_sink(events.append)

    def send(kind, payload=None, *, request_id="request"):
        reply = engine.handle(_request(kind, payload, request_id=request_id))
        assert reply is not None and reply.payload.get("applied", True), reply

    def releases():
        return [
            state for event in events
            if event.message_type == "media_playback_state" and event.request_id == "original"
            and (state := _media_playback_event_from_envelope(event).state).source_released
        ]

    try:
        send("hello")
        foreground = engine._media_for_slot(0)
        assert not foreground.monitors_audio_activity
        send("open_media", {"path": "/original.mp4"}, request_id="original")
        assert not jobs and not meters and not foreground.monitors_audio_activity
        source = _media_sources(runtime)[-1]
        source.showing = False
        send("set_media_audio_activity", {"enabled": True})
        engine._sample_media()
        assert foreground.monitors_audio_activity and len(meters) == 1 and len(jobs) == 1
        path, job = jobs[0]
        assert path == "/original.mp4"
        if retirement == "disable-then-replace":
            send("set_media_audio_activity", {"enabled": False})
            assert not foreground.monitors_audio_activity
        if retirement == "close":
            send("control_media", {"action": "close"})
        else:
            send("open_media", {"path": "/next.mp4"}, request_id="next")
        engine.poll_outputs()
        meters[0].release.assert_called_once()
        assert source.released == 1 and not releases()
        assert not foreground.monitors_audio_activity
        job.result.set_result(None)
        engine.poll_outputs()
        assert len(releases()) == 1 and len(jobs) == 1
    finally:
        engine.shutdown()


def test_engine_off_normal_speed_keeps_audio_on_the_media_source():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.set_event_sink(lambda _e: None)
    engine.handle(_request("hello"))
    engine.handle(_request("open_media", {"path": "/c.mp4", "is_local_file": True}))
    media = _media_sources(runtime)[-1]

    ack = _ack_from_envelope(engine.handle(_request("set_media_properties", {
        "volume_percent": 50, "speed_percent": 150,
    })))

    assert ack.applied is True
    assert media.settings["speed_percent"] == 150
    assert media.volume == 0.5
    engine.shutdown()


def test_engine_open_media_reports_trim_relative_position_and_duration():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    events: list[SceneIpcEnvelope] = []
    engine.set_event_sink(events.append)
    engine.handle(_request("hello"))
    # trim_end_ms is "ms removed from the end"; fake duration 60s, start 10s,
    # 20s off the end → window 10s..40s → 30s duration, position 0 at start
    engine.handle(_request("open_media", {"path": "/c.mp4", "is_local_file": True,
                                          "trim_start_ms": 10000, "trim_end_ms": 20000}))
    event = _media_playback_event_from_envelope(events[-1])
    assert event.state.duration_ms == 30000
    assert event.state.position_ms == 0
    engine.shutdown()


def test_engine_open_media_without_runtime_fails():
    engine = LibobsSidecarEngine()  # protocol-only, no runtime
    engine.handle(_request("hello"))
    ack = _ack_from_envelope(engine.handle(_request("open_media", {
        "path": "/c.mp4", "is_local_file": True,
    })))
    assert ack.applied is False and ack.error_code == "runtime_unavailable"


def test_engine_media_trim_end_latches_ended_state():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.set_event_sink(lambda _e: None)
    engine.handle(_request("hello"))
    engine.handle(_request("open_media", {"path": "/c.mp4", "is_local_file": True,
                                          "trim_start_ms": 2000, "trim_end_ms": 57000}))
    media = _media_sources(runtime)[-1]
    media.media_time = 3300  # A late sample has already crossed the 3000 ms trim end.
    media._state = 1  # PLAYING

    ended = engine._sample_media()
    assert ended.state is MediaPlaybackState.ENDED
    assert ended.position_ms == ended.duration_ms == 1000
    assert media.play_pause_calls[-1] is True  # paused at the trim end
    # the source now reads PAUSED, but ENDED stays latched across ticks
    assert engine._sample_media().state is MediaPlaybackState.ENDED

    engine.handle(_request("control_media", {"action": "restart"}))
    media._state = 1
    media.media_time = 0
    assert engine._sample_media().state is not MediaPlaybackState.ENDED  # latch cleared
    engine.shutdown()


@pytest.mark.parametrize("native_eof", [False, True], ids=["trim-end", "file-end"])
def test_engine_trim_replay_reports_a_new_pass_before_rearming_end(monkeypatch, native_eof):
    from solin.core.media.obs_runtime import MediaPresentationClock

    runtime = _CompositingRuntime()
    presentation_us = None

    def begin_time_change():
        nonlocal presentation_us
        presentation_us = None

    monkeypatch.setattr(
        runtime, "media_presentation_clock",
        lambda _source: MediaPresentationClock(lambda: presentation_us, begin_time_change),
        raising=False,
    )
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    monkeypatch.setattr(engine, "_ensure_media_poller", lambda: None)
    engine.handle(_request("hello"))
    try:
        engine.handle(_request("open_media", {
            "path": "/c.mp4", "is_local_file": True, "trim_start_ms": 2000,
            "trim_end_ms": 0 if native_eof else 20000,
        }))
        source = _media_sources(runtime)[-1]
        end = 60000 if native_eof else 40000
        presentation_us = end * 1000
        source.media_time = end
        source._state = MediaPlaybackState.ENDED if native_eof else MediaPlaybackState.PLAYING
        assert engine._sample_media().state is MediaPlaybackState.ENDED

        # The trim end's internal pause can still be visible before OBS applies
        # the restart, and PLAYING can be acknowledged before the decoder moves.
        monkeypatch.setattr(source, "media_restart", lambda: None)
        pauses = len(source.play_pause_calls)
        for turn in range(2):
            engine.handle(_request("control_media", {"action": "restart"}))
            assert engine._sample_media().state is MediaPlaybackState.ENDED
            if not native_eof:
                # A native paused snapshot at the old boundary is not an operator Pause.
                presentation_us = end * 1000
                assert engine._sample_media().state is MediaPlaybackState.ENDED
                presentation_us = None
            source._state = MediaPlaybackState.PLAYING
            assert engine._sample_media().state is MediaPlaybackState.ENDED
            assert len(source.play_pause_calls) == pauses + turn * (not native_eof)

            # A short pass may already be over when we next sample the decoder.
            presentation_us = end * 1000
            source._state = MediaPlaybackState.ENDED if native_eof else MediaPlaybackState.PLAYING
            assert engine._sample_media().state is MediaPlaybackState.PLAYING
            assert len(source.play_pause_calls) == pauses + (turn + 1) * (not native_eof)
            assert engine._sample_media().state is MediaPlaybackState.ENDED
    finally:
        engine.shutdown()


@pytest.mark.parametrize("seek_mode", ["none", "paused", "playing", "pause-only"])
def test_engine_trim_replay_retains_transport_until_presentation_or_operator_pause(monkeypatch, seek_mode):
    from solin.core.media.obs_runtime import MediaPresentationClock

    runtime = _CompositingRuntime()
    presentation_us = None
    monkeypatch.setattr(
        runtime, "media_presentation_clock",
        lambda _source: MediaPresentationClock(lambda: presentation_us, lambda: None),
        raising=False,
    )
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    monkeypatch.setattr(engine, "_ensure_media_poller", lambda: None)
    engine.handle(_request("hello"))
    try:
        engine.handle(_request("open_media", {"path": "/c.mp4", "trim_start_ms": 2000}))
        source = _media_sources(runtime)[-1]
        source.media_time = 10000
        playing = engine._sample_media()
        assert playing.state is MediaPlaybackState.PLAYING

        engine.handle(_request("control_media", {"action": "restart"}))
        assert engine._sample_media() == playing
        source._state = MediaPlaybackState.BUFFERING
        assert engine._sample_media() == playing

        engine.handle(_request("control_media", {"action": "pause"}))
        paused = engine._sample_media()
        assert paused.state is MediaPlaybackState.PAUSED
        assert paused.position_ms == playing.position_ms

        if seek_mode == "pause-only":
            source.media_time = 2000
            presentation_us = 2_000_000
            restarted = engine._sample_media()
            assert restarted.state is MediaPlaybackState.PAUSED
            assert restarted.position_ms == 0
            return

        if seek_mode == "paused":
            engine.handle(_request("control_media", {"action": "seek", "position_ms": 3000}))
            assert source.media_time == 5000
            presentation_us = 5_000_000
            sought = engine._sample_media()
            assert sought.state is MediaPlaybackState.PAUSED
            assert sought.position_ms == 3000
            return

        engine.handle(_request("control_media", {"action": "play"}))
        assert engine._sample_media() == paused
        if seek_mode == "playing":
            engine.handle(_request("control_media", {"action": "seek", "position_ms": 3000}))
            assert engine._sample_media() == paused
            presentation_us = 5_000_000
        else:
            presentation_us = 2_000_000
        restarted = engine._sample_media()
        assert restarted.state is MediaPlaybackState.PLAYING
        assert restarted.position_ms == (3000 if seek_mode == "playing" else 0)
    finally:
        engine.shutdown()


@pytest.mark.parametrize("phase", ["opening", "trim-end", "replay"])
def test_engine_reports_native_media_error_with_a_reason(monkeypatch, phase):
    from solin.core.media.obs_runtime import MediaPresentationClock

    runtime = _CompositingRuntime()
    monkeypatch.setattr(
        runtime, "media_presentation_clock",
        lambda _source: MediaPresentationClock(lambda: None, lambda: None),
        raising=False,
    )
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    monkeypatch.setattr(engine, "_ensure_media_poller", lambda: None)
    events = []
    engine.set_event_sink(events.append)
    engine.handle(_request("hello"))
    try:
        ack = _ack_from_envelope(engine.handle(_request("open_media", {
            "path": "/c.mp4", "trim_start_ms": 2000, "trim_end_ms": 20000,
        })))
        assert ack.applied  # Allocation and asynchronous decode have separate outcomes.
        source = _media_sources(runtime)[-1]
        if phase != "opening":
            source.media_time = 40000
            assert engine._sample_media().state is MediaPlaybackState.ENDED
        if phase == "replay":
            engine.handle(_request("control_media", {"action": "restart"}))
        source._state = MediaPlaybackState.ERROR
        engine._emit_media_state_now()
        event = _media_playback_event_from_envelope(events[-1]).state
        assert event.state is MediaPlaybackState.ERROR
        assert event.error_code == "media_playback_failed"
    finally:
        engine.shutdown()


def test_engine_media_oversized_trim_end_does_not_end_early():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.set_event_sink(lambda _e: None)
    engine.handle(_request("hello"))
    # trim_end larger than the (unknown-to-the-app) real duration → ignore it
    engine.handle(_request("open_media", {"path": "/c.mp4", "is_local_file": True,
                                          "trim_end_ms": 70000}))
    media = _media_sources(runtime)[-1]
    media.media_time = 1000
    media._state = 1  # PLAYING

    snapshot = engine._sample_media()
    assert snapshot.state is MediaPlaybackState.PLAYING
    assert snapshot.duration_ms == 60000
    engine.shutdown()


def test_engine_open_media_missing_path_fails():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    ack = _ack_from_envelope(engine.handle(_request("open_media", {
        "path": "", "is_local_file": True,
    })))
    assert ack.applied is False and ack.error_code == "invalid_path"


@pytest.mark.parametrize("source_fields", [
    pytest.param({}, id="missing"),
    pytest.param({"source_id": None}, id="null"),
    pytest.param({"source_id": 7}, id="non-string"),
    pytest.param({"source_id": ""}, id="empty"),
    pytest.param({"source_id": "two words"}, id="space"),
    pytest.param({"source_id": "id\x7f"}, id="non-printable"),
    pytest.param({"source_id": "x" * 257}, id="too-long"),
])
def test_invalid_open_source_id_leaves_current_source_open(source_fields):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    try:
        assert _ack_from_envelope(engine.handle(_request("open_media", {
            "path": "/current.mp4", "slot": 1, "source_id": "x" * 256,
        }))).applied
        current, = _media_sources(runtime)
        replacement = replace(
            _request("open_media", request_id="replacement"),
            payload={"path": "/replacement.mp4", "slot": 1, **source_fields},
        )
        rejected = _ack_from_envelope(engine.handle(replacement))
        assert not rejected.applied and rejected.error_code == "invalid_media_source_id"
        assert _media_sources(runtime) == [current]
        assert current.released == 0
    finally:
        engine.shutdown()


@pytest.mark.parametrize("target_fields, error_code", [
    pytest.param({"source_request_id": "current"}, "invalid_media_control", id="legacy-target"),
    pytest.param({"source-id": "decoding"}, "invalid_media_control", id="unknown-field"),
    pytest.param({"source_id": None}, "invalid_media_source_id", id="null-target"),
    pytest.param({"source_id": ""}, "invalid_media_source_id", id="empty-target"),
    pytest.param({"source_id": "x" * 257}, "invalid_media_source_id", id="overlong-target"),
])
def test_invalid_close_target_never_becomes_an_untargeted_close(target_fields, error_code):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    try:
        opening = _request("open_media", {"path": "/current.mp4", "slot": 1}, request_id="current")
        assert _ack_from_envelope(engine.handle(opening)).applied
        current, = _media_sources(runtime)
        close = _request("control_media", {"action": "close", "slot": 1, **target_fields})
        rejected = _ack_from_envelope(engine.handle(close))
        assert not rejected.applied and rejected.error_code == error_code
        assert current.released == 0

        untargeted = _request("control_media", {"action": "close", "slot": 1})
        assert _ack_from_envelope(engine.handle(untargeted)).applied
        assert current.released == 1
    finally:
        engine.shutdown()


def test_engine_control_media_unknown_action_is_rejected():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.set_event_sink(lambda _e: None)
    engine.handle(_request("hello"))
    engine.handle(_request("open_media", {"path": "/c.mp4", "is_local_file": True}))
    ack = _ack_from_envelope(engine.handle(_request("control_media", {"action": "frobnicate"})))
    assert ack.applied is False and ack.error_code == "invalid_media_action"
    engine.shutdown()


class _FakePreviewEgress:
    def __init__(self) -> None:
        self.configured: list = []
        self.sources: list = []
        self.enabled: list = []
        self.shutdowns = 0

    @property
    def scene_source(self):
        return self.sources[-1] if self.sources else None

    def configure(self, descriptor) -> None:
        self.configured.append(descriptor)

    def set_scene_source(self, source) -> None:
        self.sources.append(source)

    def set_enabled(self, enabled) -> None:
        self.enabled.append(enabled)

    def shutdown(self) -> None:
        self.shutdowns += 1


def test_engine_hydrate_configures_preview_egress_and_sets_scene():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    fake = _FakePreviewEgress()
    engine._preview_egress = fake  # replace the real egress with a recorder

    descriptor = {"transport": "shared_memory_bgra", "handle_token": "tok",
                  "width": 1920, "height": 1080}
    engine.handle(_request("hydrate", {
        "document": _MEDIA_DOC,
        "active_scenes": {"media_windows": "s1", "virtual_camera": "s1", "editor": "s1"},
        "preview_egress": descriptor,
    }))
    assert fake.configured[-1] == descriptor
    # the render is paused (None) before rebuild, then pointed at the edit scene
    assert fake.sources[0] is None
    assert fake.sources[-1] == "scene-source:solin-scene-s1"


def test_engine_hydrate_restores_preview_enable_from_render_enabled():
    # Regression: after a sidecar restart the fresh preview egress defaults to
    # disabled, and the app's edge-triggered render cache still reads "enabled" so
    # it never re-sends set_render_enabled. Hydrate carries render_enabled, so it
    # must re-apply the preview enable itself — otherwise the editor canvas stays
    # blank after a restart.
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    fake = _FakePreviewEgress()
    engine._preview_egress = fake

    engine.handle(_request("hydrate", {
        "document": _MEDIA_DOC,
        "active_scenes": {"media_windows": "s1", "virtual_camera": "s1", "editor": "s1"},
        "preview_egress": {"transport": "shared_memory_bgra", "handle_token": "tok",
                           "width": 1920, "height": 1080},
        "render_enabled": {"media_windows": True, "virtual_camera": True, "editor": True},
    }))
    assert fake.enabled[-1] is True  # preview re-enabled by the hydrate alone

    engine.handle(_request("hydrate", {
        "document": _MEDIA_DOC,
        "active_scenes": {"media_windows": "s1", "virtual_camera": "s1", "editor": "s1"},
        "render_enabled": {"media_windows": True, "virtual_camera": True, "editor": False},
    }))
    assert fake.enabled[-1] is False


def test_engine_hydrate_rebinds_window_targets():
    # Regression: after a restart the sidecar holds no displays while the app's
    # window-target cache still equals the recomputed targets (so it never
    # re-dispatches). Hydrate carries window_targets, so it must rebind the
    # projection displays itself — otherwise the projection stays black after a
    # restart.
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    recorder = _RecordingWindowOutput()
    engine._window_output = recorder

    engine.handle(_request("hydrate", {
        "document": _MEDIA_DOC,
        "active_scenes": {"media_windows": "s1", "virtual_camera": "s1"},
        "window_targets": [_window_target(101)],
    }))
    assert recorder.calls[-1] == [_window_target(101)]


def test_engine_set_render_enabled_toggles_preview_and_acks():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    fake = _FakePreviewEgress()
    engine._preview_egress = fake

    on = engine.handle(_request("set_render_enabled", {"bus_id": "editor", "enabled": True}))
    assert _ack_from_envelope(on).applied is True
    assert fake.enabled[-1] is True

    off = engine.handle(_request("set_render_enabled", {"bus_id": "editor", "enabled": False}))
    assert _ack_from_envelope(off).applied is True
    assert fake.enabled[-1] is False

    # the program bus render is a no-op ack (it always composites)
    prog = engine.handle(_request("set_render_enabled", {"bus_id": "virtual_camera", "enabled": True}))
    assert _ack_from_envelope(prog).applied is True
    assert fake.enabled[-1] is False  # unchanged by the program-bus toggle


def test_engine_shutdown_stops_preview_egress_before_scene_graph():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    fake = _FakePreviewEgress()
    engine._preview_egress = fake
    engine.shutdown()
    assert fake.shutdowns == 1


def test_engine_hydrate_configures_program_egress():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    fake = _FakePreviewEgress()  # configure/shutdown surface suffices for the program egress
    engine._program_egress = fake

    descriptor = {"transport": "shared_memory_bgra", "handle_token": "ptok",
                  "width": 1280, "height": 720}
    engine.handle(_request("hydrate", {
        "document": _MEDIA_DOC,
        "active_scenes": {"virtual_camera": "s1"},
        "program_egress": descriptor,
    }))
    assert fake.configured[-1] == descriptor


@pytest.mark.parametrize(
    ("failed_output", "retry"),
    [(None, False), ("program", False), ("preview", False), ("program", True), ("preview", True)],
)
def test_engine_rehydrate_configures_outputs_with_program_detached(
    request,
    monkeypatch,
    failed_output,
    retry,
):
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)

    def close_engine():
        engine.shutdown()
        assert all(scene.released == 1 for scene in runtime.scenes)
        assert all(source.released == 1 for source in runtime.sources)
        assert all(transition.released == 1 for transition in runtime.transitions)

    request.addfinalizer(close_engine)
    engine.handle(_request("hello"))
    payload = {
        "document": _MEDIA_DOC,
        "active_scenes": {"virtual_camera": "s1", "editor": "s1"},
        "render_enabled": {"editor": True},
    }
    assert _ack_from_envelope(engine.handle(_request("hydrate", payload))).applied
    assert runtime.channels
    old_scene_count, old_source_count = len(runtime.scenes), len(runtime.sources)
    old_scenes = tuple(engine._scene_graph._scenes.values())
    old_sources = tuple(engine._scene_graph._sources)
    events = []

    class RebuildGuard:
        held = False

        def acquire(self, blocking=True):
            self.held = True
            return True

        def release(self):
            self.held = False

        def __enter__(self):
            self.held = True

        def __exit__(self, *_exc):
            self.held = False

    guard = RebuildGuard()
    output = _RecordingWindowOutput()
    output.hydrate_lock = guard
    engine._window_output = output

    class Thumbnails:
        suspended = False
        scene_ids = ()

        def suspend(self):
            self.suspended = True
            events.append("suspend")

        def resume(self):
            self.suspended = False
            events.append("resume")

        def shutdown(self):
            pass

    thumbnails = Thumbnails()
    engine._thumbnail_egress = thumbnails

    class Egress(_FakePreviewEgress):
        def __init__(self, name):
            super().__init__()
            self.name = name

        def configure(self, descriptor):
            assert runtime.channels == {}, "The previous Program is still active"
            assert all(scene.released == 1 for scene in old_scenes)
            assert all(source.released == 1 for source in old_sources)
            assert guard.held and thumbnails.suspended
            assert preview.sources[-1] is None
            events.append(self.name)
            if self.name == failed_output:
                raise RuntimeError("Output configuration failed")
            super().configure(descriptor)

    preview = Egress("preview")
    program = Egress("program")
    engine._preview_egress = preview
    engine._program_egress = program
    set_channel = runtime.set_channel_source

    def record_channel(channel, source):
        events.append("clear" if source is None else "activate")
        set_channel(channel, source)

    monkeypatch.setattr(runtime, "set_channel_source", record_channel)
    descriptor = {"transport": "shared_memory_bgra", "handle_token": "replacement",
                  "width": 320, "height": 180}
    ack = _ack_from_envelope(engine.handle(_request("hydrate", {
        **payload, "program_egress": descriptor, "preview_egress": descriptor,
    })))

    if failed_output is not None:
        assert not ack.applied and ack.error_code == "hydrate_failed"
        assert runtime.channels == {}
        assert preview.sources == [None] and preview.enabled == []
        assert not guard.held and not thumbnails.suspended
        configured = ["program"] if failed_output == "program" else ["program", "preview"]
        assert events == ["suspend", "clear", *configured, "resume"]
        failed_scenes = tuple(runtime.scenes[old_scene_count:])
        failed_sources = tuple(runtime.sources[old_source_count:])
        assert failed_scenes and all(scene.released == 0 for scene in failed_scenes)
        if not retry:
            return  # The finalizer must also release a failed graph without retry.
        events.clear()
        failed_output = None
        ack = _ack_from_envelope(
            engine.handle(
                _request(
                    "hydrate",
                    {
                        **payload,
                        "program_egress": descriptor,
                        "preview_egress": descriptor,
                    },
                )
            )
        )
        assert all(scene.released == 1 for scene in failed_scenes)
        assert all(source.released == 1 for source in failed_sources)

    assert ack.applied
    assert events == ["suspend", "clear", "program", "preview", "activate", "resume"]
    assert preview.sources[-1] == "scene-source:solin-scene-s1"
    assert preview.enabled[-1] is True
    assert runtime.channels and not guard.held and not thumbnails.suspended


def test_scene_graph_rehydrate_keeps_old_resources_if_program_detachment_fails(request, monkeypatch):
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    graph = LibobsSceneGraph(runtime)
    request.addfinalizer(graph.shutdown)
    graph.hydrate(_DOCUMENT, {"virtual_camera": "scene-a"})
    old_channels = dict(runtime.channels)
    old_scenes = tuple(runtime.scenes)
    old_sources = tuple(runtime.sources)
    old_transition = runtime.channels[0]
    set_channel = runtime.set_channel_source
    calls = []

    def fail_detachment(channel, source):
        if source is None:
            raise RuntimeError("Program detachment failed")
        set_channel(channel, source)

    with monkeypatch.context() as patch:
        patch.setattr(runtime, "set_channel_source", fail_detachment)
        with pytest.raises(RuntimeError, match="Program detachment failed"):
            graph.hydrate(
                _DOCUMENT, {"virtual_camera": "scene-a"},
                before_activate=lambda: calls.append("configure"),
            )
        assert calls == []
        assert runtime.channels == old_channels
        assert all(scene.released == 0 for scene in old_scenes)
        assert all(source.released == 0 for source in old_sources)
        assert old_transition.released == 0


def test_scene_graph_does_not_run_activation_hook_when_build_fails(request, monkeypatch):
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    graph = LibobsSceneGraph(runtime)
    request.addfinalizer(graph.shutdown)
    graph.hydrate(_DOCUMENT, {"virtual_camera": "scene-a"})
    calls = []

    def fail_layer(*_args):
        raise RuntimeError("Layer construction failed")

    monkeypatch.setattr(graph, "_add_layer", fail_layer)
    with pytest.raises(RuntimeError, match="Layer construction failed"):
        graph.hydrate(
            _DOCUMENT, {"virtual_camera": "scene-a"},
            before_activate=lambda: calls.append("activate"),
        )
    assert calls == [] and runtime.channels == {}


def test_engine_shutdown_stops_program_egress():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    fake = _FakePreviewEgress()
    engine._program_egress = fake
    engine.shutdown()
    assert fake.shutdowns == 1


def test_program_egress_tight_repacks_padded_stride():
    from solin.core.scenes.libobs_program_egress import LibobsProgramEgress

    # a 2x2 BGRA frame delivered with a padded stride (12 > 2*4) → tight 8-byte rows
    padded = bytes(range(24))  # 12 bytes/row * 2 rows
    tight = LibobsProgramEgress._tight(padded, 12, 2, 2)
    assert len(tight) == 2 * 2 * 4
    assert tight[0:8] == padded[0:8] and tight[8:16] == padded[12:20]


def test_program_egress_readiness_follows_successful_publication(monkeypatch):
    import solin.core.scenes.content_frame_channel as frame_channel_module
    from solin.core.scenes.libobs_program_egress import LibobsProgramEgress

    writers = []

    class FakeWriter:
        def __init__(self, width, height, *, name, create):
            self.width = width
            self.height = height
            self.name = name
            self.create = create
            self.fail = False
            self.writes = []
            self.closed = 0
            writers.append(self)

        def write(self, data, *, stride):
            if self.fail:
                raise RuntimeError("publication failed")
            self.writes.append((bytes(data), stride))

        def close(self):
            self.closed += 1

    monkeypatch.setattr(frame_channel_module, "SharedFrameChannelWriter", FakeWriter)

    callbacks = []
    removed_callbacks = []
    ob = types.SimpleNamespace(
        VideoFormat=types.SimpleNamespace(BGRA=7),
        add_raw_video_callback=lambda callback, **_kwargs: callbacks.append(callback) or callback,
        remove_raw_video_callback=removed_callbacks.append,
    )
    ready = []
    egress = LibobsProgramEgress(
        types.SimpleNamespace(ob=ob),
        on_ready=lambda *identity: ready.append(identity),
    )
    descriptor = {
        "transport": "shared_memory_bgra",
        "channel_id": "solin-program",
        "generation": 3,
        "handle_token": "program-token",
        "width": 2,
        "height": 2,
    }

    egress.configure(descriptor)
    assert len(writers) == 1 and len(callbacks) == 1
    first = writers[0]
    first.fail = True
    egress._on_frame([bytes(range(16))], [8], 2, 2, None, None)
    assert ready == []

    first.fail = False
    egress._on_frame([bytes(range(16))], [8], 2, 2, None, None)
    egress._on_frame([bytes(range(16))], [8], 2, 2, None, None)
    assert ready == [("solin-program", 3, "program-token")]
    assert len(first.writes) == 2

    egress.configure(descriptor)
    assert len(writers) == 1

    egress.configure({**descriptor, "generation": 4})
    assert first.closed == 1
    second = writers[1]
    egress._on_frame([bytes(range(16))], [8], 2, 2, None, None)
    assert ready == [
        ("solin-program", 3, "program-token"),
        ("solin-program", 4, "program-token"),
    ]
    egress.shutdown()
    assert second.closed == 1


def test_frame_egress_readiness_event_is_unsolicited_and_wire_compatible():
    sidecar = LibobsSidecarEngine()
    emitted: list[SceneIpcEnvelope] = []
    sidecar.set_event_sink(emitted.append)
    sidecar.handle(_request("hello"))
    sidecar._emit_frame_egress_ready("solin-program", 8, "program-token")

    envelope = emitted[-1]
    parsed = _frame_egress_ready_from_envelope(envelope)
    assert parsed == FrameEgressReadyEvent(
        channel_id="solin-program",
        generation=8,
        handle_token="program-token",
    )

    client = SubprocessSceneEngine(SceneEngineProcessConfig(executable=Path("unused")))
    client._session_id = envelope.session_id
    client._process_generation = envelope.process_generation
    received = []
    client.subscribe(received.append)
    client._receive(envelope, envelope.process_generation)

    assert received == [parsed]
    assert client._pending == {}


def test_scene_graph_scene_source_returns_built_scene():
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    graph = LibobsSceneGraph(runtime)
    graph.hydrate(_MEDIA_DOC, {"virtual_camera": "s1"}, object())
    assert graph.scene_source("s1") == "scene-source:solin-scene-s1"
    assert graph.scene_source("missing") is None


def test_editor_source_preview_borrows_source_without_changing_authored_item():
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    graph = LibobsSceneGraph(runtime)
    document = {
        "sources": [{"id": "camera", "type": "rtsp_camera",
                     "configuration": {"uri": "rtsp://camera.local/live"}}],
        "scenes": [{"id": "edit", "layers": [{
            "id": "camera-layer", "source_id": "camera", "visible": True,
            "rect": {"x": 0.2, "y": 0.1, "width": 0.4, "height": 0.5},
            "crop": {"left": 0.2, "top": 0.1, "right": 0.3, "bottom": 0.2},
            "mirror_x": True, "mirror_y": True, "fit_mode": "cover",
        }]}],
    }
    graph.hydrate(document, {"virtual_camera": "edit"})
    authored = graph._layer_items[("edit", "camera-layer")]["item"]
    authored.source.width, authored.source.height = 1280, 960
    before = dict(vars(authored))
    program = graph.active_scene_source
    try:
        result = graph.set_editor_source_preview("edit", "camera-layer")
        assert (result.width, result.height, result.error_code) == (1280, 960, "")
        private = runtime.scenes[-1]
        assert private is not graph._scenes["edit"]
        assert len(private.items) == 1
        item = private.items[0]
        assert item.source is authored.source
        assert item.crop == (0, 0, 0, 0)
        assert item.bounds_type == runtime.ob.BoundsType.SCALE_INNER
        assert item.bounds == (1920, 1080)
        assert item.pos == (960, 540)
        assert item.scale == (-1, -1)
        assert item.rotation == 0 and not item.crop_to_bounds
        assert vars(authored) == before
        assert len(runtime.rtsp_requests) == len(runtime.rtsp_sources) == 1
        assert graph.active_scene_source is program
        assert graph.scene_source("edit") is program
        assert graph.editor_scene_source("edit") is private.as_source()
        assert graph.editor_scene_source("missing") is None
    finally:
        graph.shutdown()


@pytest.fixture
def editor_source_preview_engine():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    egress = _FakePreviewEgress()
    engine._preview_egress = egress
    document = {
        "revision": 7,
        "sources": [
            {"id": "solin.content.current", "type": "solin_content"},
            {"id": "color", "type": "color", "configuration": {"color": "#336699"}},
        ],
        "scenes": [
            {
                "id": "edit",
                "layers": [
                    {"id": "layer", "source_id": "color", "mirror_x": True},
                    {"id": "hidden", "source_id": "color", "visible": False},
                    {"id": "content", "source_id": "solin.content.current"},
                ],
            },
            {"id": "other", "layers": [{"id": "layer", "source_id": "color"}]},
        ],
    }
    payload = {"document": document, "active_scenes": {
        "editor": "edit", "media_windows": "other", "virtual_camera": "edit",
    }}
    assert _ack_from_envelope(engine.handle(_request(
        "hydrate", payload, document_revision=7, sequence=1,
    ))).applied
    try:
        yield runtime, engine, egress, payload
    finally:
        engine.shutdown()


def _editor_preview_request(layer_id="layer", *, sequence=10, revision=7, scene_id="edit"):
    return replace(_request(
        "set_editor_source_preview", {"scene_id": scene_id, "layer_id": layer_id},
        request_id=f"preview-{sequence}", document_revision=revision, sequence=sequence,
    ), deadline_monotonic_ms=int(time.monotonic() * 1000) + 60_000)


@pytest.mark.parametrize("width,height,error", [
    (0, 0, ""), (1280, 960, ""), (0, 0, "source_unavailable"),
])
def test_source_preview_value_and_wire_contract_accept_valid_states(width, height, error):
    expected = SceneSourcePreview(width, height, error)
    envelope = replace(_request("editor_source_preview"), payload={
        "width": width, "height": height, "error_code": error,
    })
    assert _editor_source_preview_from_envelope(envelope) == expected


@pytest.mark.parametrize("width,height,error", [
    (1, 0, ""), (0, 1, ""), (-1, 1, ""), (True, 1, ""),
    (1.0, 1, ""), (1, 1, "failure"), (0, 0, None), (0, 0, "e" * 129),
])
def test_source_preview_value_and_wire_contract_reject_invalid_states(width, height, error):
    with pytest.raises(ValueError):
        SceneSourcePreview(width, height, error)
    envelope = replace(_request("editor_source_preview"), payload={
        "width": width, "height": height, "error_code": error,
    })
    with pytest.raises((SceneIpcError, ValueError)):
        _editor_source_preview_from_envelope(envelope)


@pytest.mark.parametrize("payload", [
    {}, {"width": 0, "height": 0},
    {"width": "1", "height": 1, "error_code": ""},
    {"width": 0, "height": 0, "error_code": "", "unexpected": 1},
])
def test_source_preview_wire_converter_requires_exact_fields(payload):
    with pytest.raises(SceneIpcError):
        _editor_source_preview_from_envelope(replace(_request("editor_source_preview"), payload=payload))


def test_editor_preview_repeat_revalidates_dimensions_and_reuses_private_scene(editor_source_preview_engine):
    runtime, engine, egress, _payload = editor_source_preview_engine
    graph = engine._scene_graph
    source = graph._layer_items[("edit", "layer")]["item"].source
    source.width, source.height = 1280, 960
    request = _editor_preview_request()
    response = engine.handle(request)
    assert response.message_type == "editor_source_preview"
    _assert_correlation_echoed(response, request)
    assert _editor_source_preview_from_envelope(response) == SceneSourcePreview(1280, 960)
    private = graph._editor_preview_scene
    count = len(runtime.scenes), len(runtime.sources)
    source.width, source.height = 3840, 2160
    result = _editor_source_preview_from_envelope(engine.handle(_editor_preview_request(sequence=11)))
    assert result == SceneSourcePreview(3840, 2160)
    assert graph._editor_preview_scene is private
    assert private.released == 0
    assert (len(runtime.scenes), len(runtime.sources)) == count
    assert egress.scene_source is graph.editor_scene_source("edit")
    assert graph.editor_scene_source("other") is graph.scene_source("other")
    assert engine._thumbnail_egress._scene_resolver("edit") is graph.scene_source("edit")
    assert engine._projection_route.scene_source is graph.scene_source("other")


@pytest.mark.parametrize("layer_id", ["missing", "hidden"])
def test_editor_preview_unknown_layer_clears_old_preview(editor_source_preview_engine, layer_id):
    _runtime, engine, egress, _payload = editor_source_preview_engine
    graph = engine._scene_graph
    engine.handle(_editor_preview_request())
    private = graph._editor_preview_scene
    result = _editor_source_preview_from_envelope(engine.handle(_editor_preview_request(layer_id, sequence=11)))
    assert result == SceneSourcePreview(error_code="unknown_layer")
    assert private.released == 1 and not graph.has_editor_source_preview
    assert egress.scene_source is graph.scene_source("edit")


@pytest.mark.parametrize("width,height", [(0, 0), (0, 1080), (-1, 1080)])
def test_editor_preview_requires_actual_positive_source_dimensions(editor_source_preview_engine, width, height):
    _runtime, engine, egress, _payload = editor_source_preview_engine
    graph = engine._scene_graph
    source = graph._layer_items[("edit", "layer")]["item"].source
    source.width, source.height = width, height
    result = _editor_source_preview_from_envelope(engine.handle(_editor_preview_request()))
    assert result == SceneSourcePreview(error_code="source_unavailable")
    assert not graph.has_editor_source_preview
    assert egress.scene_source is graph.scene_source("edit")


def test_editor_preview_rejects_content_placeholder(editor_source_preview_engine):
    _runtime, engine, _egress, _payload = editor_source_preview_engine
    result = _editor_source_preview_from_envelope(engine.handle(_editor_preview_request("content")))
    assert result == SceneSourcePreview(error_code="source_unavailable")


def test_editor_preview_runtime_unavailable_has_typed_response():
    engine = LibobsSidecarEngine()
    result = _editor_source_preview_from_envelope(engine.handle(_editor_preview_request()))
    assert result == SceneSourcePreview(error_code="runtime_unavailable")


@pytest.mark.parametrize("change,error", [
    ({"session_id": "other"}, "session_mismatch"),
    ({"process_generation": "other"}, "session_mismatch"),
    ({"document_revision": 6}, "stale_revision"),
    ({"document_revision": 8}, "stale_revision"),
    ({"payload": {"scene_id": "edit", "layer_id": 123}}, "invalid_request"),
    ({"payload": {"scene_id": "edit", "layer_id": ""}}, "invalid_request"),
    ({"payload": {"scene_id": "", "layer_id": "layer"}}, "invalid_request"),
    ({"payload": {"scene_id": "edit"}}, "invalid_request"),
    ({"payload": {"scene_id": "other", "layer_id": "layer"}}, "unknown_layer"),
    ({"deadline_monotonic_ms": 1}, "deadline_exceeded"),
])
def test_editor_preview_validates_request_before_replacing_live_preview(editor_source_preview_engine, change, error):
    _runtime, engine, egress, _payload = editor_source_preview_engine
    graph = engine._scene_graph
    engine.handle(_editor_preview_request())
    private = graph._editor_preview_scene
    result = _editor_source_preview_from_envelope(engine.handle(replace(
        _editor_preview_request(sequence=11), **change,
    )))
    assert result == SceneSourcePreview(error_code=error)
    assert private.released == 0
    assert egress.scene_source is private.as_source()
    assert engine._session_id == "sess-1" and engine._process_generation == "gen-1"


def test_editor_preview_stale_clear_cancels_and_late_begin_cannot_restore_it(editor_source_preview_engine):
    _runtime, engine, egress, _payload = editor_source_preview_engine
    graph = engine._scene_graph
    engine.handle(_editor_preview_request())
    private = graph._editor_preview_scene
    clear = replace(_editor_preview_request(None, sequence=12, revision=6, scene_id="deleted"),
                    deadline_monotonic_ms=1)
    assert _editor_source_preview_from_envelope(engine.handle(clear)) == SceneSourcePreview()
    assert private.released == 1
    assert egress.scene_source is graph.scene_source("edit")
    for sequence in (10, 11, 12):
        result = _editor_source_preview_from_envelope(engine.handle(_editor_preview_request(sequence=sequence)))
        assert result == SceneSourcePreview(error_code="stale_request")
        assert not graph.has_editor_source_preview
    assert not _editor_source_preview_from_envelope(engine.handle(_editor_preview_request(sequence=13))).error_code


def test_editor_preview_late_clear_cannot_cancel_newer_preview(editor_source_preview_engine):
    _runtime, engine, egress, _payload = editor_source_preview_engine
    engine.handle(_editor_preview_request(sequence=12))
    private = engine._scene_graph._editor_preview_scene
    result = _editor_source_preview_from_envelope(engine.handle(_editor_preview_request(None, sequence=11)))
    assert result.error_code == "stale_request"
    assert egress.scene_source is private.as_source() and private.released == 0


def test_editor_preview_native_draw_and_readback_use_isolated_source(editor_source_preview_engine, monkeypatch):
    _runtime, engine, egress, _payload = editor_source_preview_engine
    graph = engine._scene_graph
    draws = []
    monkeypatch.setattr("pylibobs.display.render_source_letterboxed",
                        lambda ptr, *_: draws.append(ptr), raising=False)
    output = engine._window_output
    output._display_factory = _FakeDisplay
    target = dict(_window_target(101, bus_id="editor"), scene_id="edit")
    output.set_targets([target])
    draw = output._displays[101].draw_callbacks[0]
    draw(640, 360)
    assert draws[-1] is graph.scene_source("edit")._ptr
    engine.handle(_editor_preview_request())
    private = graph._editor_preview_scene
    draw(640, 360)
    assert draws[-1] is egress.scene_source._ptr is private.as_source()._ptr
    assert draws[-1] is not graph.scene_source("edit")._ptr
    engine.handle(_editor_preview_request(None, sequence=11))
    draw(640, 360)
    assert draws[-1] is egress.scene_source._ptr is graph.scene_source("edit")._ptr


@pytest.mark.parametrize("operation", ["clear", "hydrate", "scene_change", "content_commit"])
def test_editor_preview_release_detaches_readback_and_holds_existing_window_lock(
    editor_source_preview_engine, monkeypatch, operation,
):
    _runtime, engine, egress, payload = editor_source_preview_engine
    graph = engine._scene_graph
    engine.handle(_editor_preview_request())
    private = graph._editor_preview_scene
    output = engine._window_output
    released = []
    release = private.release

    def guarded_release():
        assert egress.scene_source is None
        assert output.hydrate_lock._is_owned()
        released.append(private)
        release()

    monkeypatch.setattr(private, "release", guarded_release)
    if operation == "clear":
        response = engine.handle(_editor_preview_request(None, sequence=11))
        assert not _editor_source_preview_from_envelope(response).error_code
    elif operation == "hydrate":
        response = engine.handle(_request("hydrate", payload, sequence=11, document_revision=8))
        assert _ack_from_envelope(response).applied
        late = engine.handle(_editor_preview_request(sequence=12))
        assert _editor_source_preview_from_envelope(late).error_code == "stale_revision"
    else:
        prepared = engine.handle(_request("prepare_scene", {
            "bus_id": "editor" if operation == "scene_change" else "virtual_camera",
            "scene_id": "other" if operation == "scene_change" else "edit",
            **({"content_source_kind": "native_media", "content_media_epoch": 3}
               if operation == "content_commit" else {}),
        }, document_revision=7, sequence=11))
        if operation == "content_commit":
            assert _ack_from_envelope(engine.handle(_request("open_media", {
                "path": "/new-video.mp4", "content_media_epoch": 3,
            }))).applied
        assert prepared.message_type == "scene_prepared"
        response = engine.handle(_request("take_prepared", {
            "bus_id": "editor" if operation == "scene_change" else "virtual_camera",
            "preparation_token": prepared.payload["preparation_token"],
        }, document_revision=7, sequence=12))
        assert _ack_from_envelope(response).applied
    assert released == [private] and private.released == 1
    assert not graph.has_editor_source_preview
    assert egress.scene_source is graph.editor_scene_source(engine._editor_scene_id)
    assert _editor_source_preview_from_envelope(engine.handle(_editor_preview_request())).error_code == "stale_request"


def test_editor_preview_clear_waits_for_native_borrower_before_release(editor_source_preview_engine, monkeypatch):
    import threading

    _runtime, engine, egress, _payload = editor_source_preview_engine
    engine.handle(_editor_preview_request())
    private = engine._scene_graph._editor_preview_scene
    output = engine._window_output
    output._display_factory = _FakeDisplay
    output.set_targets([dict(_window_target(101, bus_id="editor"), scene_id="edit")])
    rendering = threading.Event()
    finish_render = threading.Event()
    detached = threading.Event()
    errors = []
    results = []
    set_source = egress.set_scene_source

    def observe_detach(source):
        set_source(source)
        if source is None:
            detached.set()

    def render(pointer, *_):
        assert pointer is private.as_source()._ptr
        rendering.set()
        assert finish_render.wait(5)
        assert private.released == 0

    def run(action):
        try:
            action()
        except Exception as exc:  # noqa: BLE001 - capture worker failures for the test thread
            errors.append(exc)

    monkeypatch.setattr(egress, "set_scene_source", observe_detach)
    monkeypatch.setattr("pylibobs.display.render_source_letterboxed", render, raising=False)
    draw_thread = threading.Thread(target=run, args=(lambda: output._displays[101].draw_callbacks[0](640, 360),))
    clear_thread = threading.Thread(target=run, args=(lambda: results.append(
        engine.handle(_editor_preview_request(None, sequence=11)),
    ),))
    draw_thread.start()
    try:
        assert rendering.wait(5)
        clear_thread.start()
        assert detached.wait(5)
        assert egress.scene_source is None and private.released == 0
        assert clear_thread.is_alive()
    finally:
        finish_render.set()
        draw_thread.join(5)
        if clear_thread.ident is not None:
            clear_thread.join(5)
    assert not draw_thread.is_alive() and not clear_thread.is_alive()
    assert errors == []
    assert _editor_source_preview_from_envelope(results[0]) == SceneSourcePreview()
    assert private.released == 1


def test_editor_preview_content_swap_drops_obsolete_source_and_apply_reads_replacement(editor_source_preview_engine):
    _runtime, engine, egress, _payload = editor_source_preview_engine
    graph = engine._scene_graph
    assert _ack_from_envelope(engine.handle(_request("open_media", {
        "path": "/first-video.mp4", "content_media_epoch": 1,
    }))).applied
    prepared = engine.handle(_request("prepare_scene", {
        "bus_id": "editor", "scene_id": "edit", "content_source_kind": "native_media",
        "content_media_epoch": 1,
    }))
    assert _ack_from_envelope(engine.handle(_request("take_prepared", {
        "bus_id": "editor", "preparation_token": prepared.payload["preparation_token"],
    }, sequence=2))).applied
    first = graph.content_source
    assert _editor_source_preview_from_envelope(engine.handle(_editor_preview_request("content"))) == SceneSourcePreview(160, 90)
    private = graph._editor_preview_scene
    assert private.items[0].source is first
    assert _ack_from_envelope(engine.handle(_request("control_media", {"action": "close"}))).applied
    assert _ack_from_envelope(engine.handle(_request("open_media", {
        "path": "/second-video.mp4", "content_media_epoch": 2,
    }))).applied
    prepared = engine.handle(_request("prepare_scene", {
        "bus_id": "editor", "scene_id": "edit", "content_source_kind": "native_media",
        "content_media_epoch": 2,
    }))
    assert _ack_from_envelope(engine.handle(_request("take_prepared", {
        "bus_id": "editor", "preparation_token": prepared.payload["preparation_token"],
    }, sequence=11))).applied
    assert private.released == 1 and not graph.has_editor_source_preview
    assert graph.content_source is not first
    assert egress.scene_source is graph.scene_source("edit")
    assert _editor_source_preview_from_envelope(engine.handle(_editor_preview_request("content", sequence=12))) == SceneSourcePreview(160, 90)
    assert graph._editor_preview_scene.items[0].source is graph.content_source


def test_editor_preview_hydrate_failure_invalidates_preview_until_rebuilt(editor_source_preview_engine, monkeypatch):
    _runtime, engine, egress, payload = editor_source_preview_engine
    graph = engine._scene_graph
    engine.handle(_editor_preview_request())
    private = graph._editor_preview_scene
    with monkeypatch.context() as patch:
        patch.setattr(engine._runtime.ob.Scene, "create_private", lambda *_: (_ for _ in ()).throw(RuntimeError("scene unavailable")))
        assert not _ack_from_envelope(engine.handle(_request(
            "hydrate", payload, sequence=11, document_revision=8,
        ))).applied
    assert private.released == 1 and not graph.has_editor_source_preview
    assert egress.scene_source is None
    assert _editor_source_preview_from_envelope(engine.handle(_editor_preview_request(sequence=12))).error_code == "stale_revision"
    assert _ack_from_envelope(engine.handle(_request("hydrate", payload, sequence=13, document_revision=8))).applied
    assert not _editor_source_preview_from_envelope(engine.handle(_editor_preview_request(sequence=14, revision=8))).error_code


def test_editor_preview_shutdown_releases_private_before_authored_sources(editor_source_preview_engine, monkeypatch):
    _runtime, engine, egress, _payload = editor_source_preview_engine
    graph = engine._scene_graph
    engine.handle(_editor_preview_request())
    private = graph._editor_preview_scene
    source = private.items[0].source
    output = engine._window_output
    release = private.release

    def observe_release():
        assert egress.shutdowns == 1
        assert not output.handles
        assert source.released == 0
        release()

    monkeypatch.setattr(private, "release", observe_release)
    engine.shutdown()
    assert private.released == source.released == 1
    assert engine._scene_graph is None and not engine.runtime_started


def test_stale_editor_take_cannot_invalidate_newer_source_preview(editor_source_preview_engine):
    _runtime, engine, egress, _payload = editor_source_preview_engine
    prepared = engine.handle(_request("prepare_scene", {
        "bus_id": "editor", "scene_id": "other",
    }, document_revision=7, sequence=8))
    assert prepared.message_type == "scene_prepared"
    engine.handle(_editor_preview_request(sequence=10))
    private = engine._scene_graph._editor_preview_scene
    result = _ack_from_envelope(engine.handle(_request("take_prepared", {
        "bus_id": "editor", "preparation_token": prepared.payload["preparation_token"],
    }, document_revision=7, sequence=9)))
    assert not result.applied and result.error_code == "stale_request"
    assert private.released == 0 and egress.scene_source is private.as_source()
    assert engine._editor_scene_id == "edit"


def test_stale_hydrate_cannot_destroy_newer_source_preview(editor_source_preview_engine):
    _runtime, engine, egress, payload = editor_source_preview_engine
    engine.handle(_editor_preview_request(sequence=10))
    private = engine._scene_graph._editor_preview_scene
    result = _ack_from_envelope(engine.handle(_request(
        "hydrate", payload, document_revision=6, sequence=9,
    )))
    assert not result.applied and result.error_code == "stale_request"
    assert private.released == 0 and egress.scene_source is private.as_source()
    assert engine._document_revision == 7
    assert not _editor_source_preview_from_envelope(engine.handle(_editor_preview_request(sequence=11))).error_code


def test_editor_preview_partial_build_failure_releases_candidate_and_old_preview(editor_source_preview_engine, monkeypatch):
    runtime, engine, egress, _payload = editor_source_preview_engine
    graph = engine._scene_graph
    engine.handle(_editor_preview_request())
    private = graph._editor_preview_scene
    with graph.content_presentation(_FakeColorSource("image_source", "image", {})) as presentation:
        # The control plane must guard every commit which may release a preview.
        with engine._editor_preview_update():
            presentation.commit()
    engine.handle(_editor_preview_request(sequence=11))
    private = graph._editor_preview_scene
    item_sources = tuple(runtime.sources)
    with monkeypatch.context() as patch:
        def fail_transform(*_):
            raise RuntimeError("cannot set native transform")

        patch.setattr(_FakeItem, "set_transform", fail_transform)
        result = _editor_source_preview_from_envelope(engine.handle(_editor_preview_request("content", sequence=12)))
    assert result.error_code == "source_unavailable"
    assert private.released == runtime.scenes[-1].released == 1
    assert not graph.has_editor_source_preview
    assert tuple(runtime.sources) == item_sources
    assert egress.scene_source is graph.scene_source("edit")


def test_process_editor_preview_roundtrip_and_cancelled_late_response(editor_source_preview_engine, monkeypatch):
    _runtime, sidecar, egress, _payload = editor_source_preview_engine
    client = SubprocessSceneEngine(SceneEngineProcessConfig(executable=Path(sys.executable)))
    client._started = client._ready = True
    client._session_id = "sess-1"
    client._process_generation = "gen-1"
    requests = []
    monkeypatch.setattr(client, "_write", lambda envelope, _process: requests.append(envelope))
    begin = client.set_editor_source_preview(
        "edit", "layer", document_revision=7, request_id="begin", sequence=10, deadline_ms=2000,
    )
    assert requests[0].message_type == "set_editor_source_preview"
    assert requests[0].payload == {"scene_id": "edit", "layer_id": "layer"}
    response = sidecar.handle(requests[0])
    assert not begin.done()
    client._receive(response, "gen-1")
    assert begin.result() == SceneSourcePreview(1920, 1080)
    repeated = client.set_editor_source_preview(
        "edit", "layer", document_revision=7, request_id="apply", sequence=11, deadline_ms=2000,
    )
    response = sidecar.handle(requests[-1])
    assert repeated.cancel()
    clear = client.set_editor_source_preview(
        "edit", None, document_revision=6, request_id="clear", sequence=12, deadline_ms=2000,
    )
    client._receive(sidecar.handle(requests[-1]), "gen-1")
    client._receive(response, "gen-1")
    assert clear.result() == SceneSourcePreview()
    assert repeated.cancelled() and not client._pending
    assert not sidecar._scene_graph.has_editor_source_preview
    assert egress.scene_source is sidecar._scene_graph.scene_source("edit")


@pytest.mark.parametrize("scene_id,layer_id", [
    ("", "layer"), ("edit", ""), ("edit", 7), (None, "layer"),
])
def test_process_editor_preview_rejects_invalid_identities_before_writing(scene_id, layer_id, monkeypatch):
    client = SubprocessSceneEngine(SceneEngineProcessConfig(executable=Path(sys.executable)))
    requests = []
    monkeypatch.setattr(client, "_write", lambda envelope, _process: requests.append(envelope))
    result = client.set_editor_source_preview(
        scene_id, layer_id, document_revision=7, request_id="request", sequence=1, deadline_ms=2000,
    )
    with pytest.raises(ValueError):
        result.result()
    assert not requests


# ── image + scene_reference sources ──────────────────────────────────────────

_SCENE_REF_DOC = {
    "sources": [
        # scene "a" references scene "b", which is defined AFTER it (forward ref)
        {"id": "ref", "type": "scene_reference", "name": "Ref",
         "configuration": {"target_scene_id": "b"}},
        {"id": "green", "type": "color", "name": "G", "configuration": {"color": "#00FF00"}},
    ],
    "scenes": [
        {"id": "a", "layers": [{"id": "la", "source_id": "ref", "visible": True,
                                "rect": {"x": 0, "y": 0, "width": 1.0, "height": 1.0}}]},
        {"id": "b", "layers": [{"id": "lb", "source_id": "green", "visible": True,
                                "rect": {"x": 0, "y": 0, "width": 1.0, "height": 1.0}}]},
    ],
}


def _scene_by_name(runtime, name):
    return next(s for s in runtime.scenes if s.name == name)


def test_scene_reference_resolves_to_the_target_scene_forward_ref():
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    LibobsSceneGraph(runtime).hydrate(_SCENE_REF_DOC, {"virtual_camera": "a"})
    scene_a = _scene_by_name(runtime, "solin-scene-a")
    # the reference layer nests scene b's source (resolved despite b coming later)
    assert scene_a.items[0].source == "scene-source:solin-scene-b"


def test_scene_reference_unknown_target_uses_placeholder():
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    doc = {
        "sources": [{"id": "ref", "type": "scene_reference", "name": "R",
                     "configuration": {"target_scene_id": "nope"}}],
        "scenes": [{"id": "a", "layers": [{"id": "la", "source_id": "ref", "visible": True,
                                           "rect": {"x": 0, "y": 0, "width": 1.0, "height": 1.0}}]}],
    }
    runtime = _CompositingRuntime()
    LibobsSceneGraph(runtime).hydrate(doc, {"virtual_camera": "a"})
    scene_a = _scene_by_name(runtime, "solin-scene-a")
    assert getattr(scene_a.items[0].source, "kind", None) == "color_source_v3"  # placeholder


def _image_doc(asset_id):
    return {
        "sources": [{"id": "im", "type": "image", "name": "I",
                     "configuration": {"asset_id": asset_id}}],
        "scenes": [{"id": "s", "layers": [{"id": "l", "source_id": "im", "visible": True,
                                           "rect": {"x": 0, "y": 0, "width": 1.0, "height": 1.0}}]}],
    }


def test_image_source_resolves_asset_to_image_source(tmp_path, monkeypatch):
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    image = tmp_path / "logo.png"
    image.write_bytes(b"\x89PNG")
    monkeypatch.setenv("SOLIN_SCENE_IMAGES_DIR", str(tmp_path))

    runtime = _CompositingRuntime()
    LibobsSceneGraph(runtime).hydrate(_image_doc("logo"), {"virtual_camera": "s"})
    images = [s for s in runtime.sources if s.kind == "image_source"]
    assert len(images) == 1 and images[0].settings["file"] == str(image)


def test_image_source_unresolved_uses_placeholder(monkeypatch):
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    monkeypatch.delenv("SOLIN_SCENE_IMAGES_DIR", raising=False)
    runtime = _CompositingRuntime()
    LibobsSceneGraph(runtime).hydrate(_image_doc("ghost"), {"virtual_camera": "s"})
    assert not any(s.kind == "image_source" for s in runtime.sources)
    assert any(s.kind == "color_source_v3" for s in runtime.sources)  # placeholder


def test_create_libobs_engine_exports_images_dir(tmp_path, monkeypatch):
    from solin.core.scenes.libobs_engine import create_libobs_scene_engine

    monkeypatch.delenv("SOLIN_SCENE_IMAGES_DIR", raising=False)
    engine = create_libobs_scene_engine(tmp_path)
    try:
        assert os.environ["SOLIN_SCENE_IMAGES_DIR"] == str(tmp_path)
    finally:
        engine.stop()


def test_engine_shutdown_closes_media_source():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.set_event_sink(lambda _e: None)
    engine.handle(_request("hello"))
    engine.handle(_request("open_media", {"path": "/c.mp4", "is_local_file": True}))
    media = _media_sources(runtime)[-1]
    engine.shutdown()
    assert media.released == 1 and engine._media_poller is None


# ── content ingress: shared-memory frames → a libobs content source ──────────


def test_content_layer_uses_the_content_source_and_is_not_released():
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    graph = LibobsSceneGraph(runtime)
    document = {
        "sources": [{"id": "solin.content.current", "type": "solin_content"}],
        "scenes": [
            {
                "id": "s",
                "layers": [
                    {
                        "id": "c",
                        "source_id": "solin.content.current",
                        "visible": True,
                        "rect": {"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0},
                    },
                    {
                        "id": "p",
                        "source_id": "other",
                        "visible": True,
                        "rect": {"x": 0.0, "y": 0.0, "width": 0.5, "height": 0.5},
                    },
                ],
            }
        ],
    }
    content_source = object()  # referenced, never created by the builder

    graph.hydrate(document, {"virtual_camera": "s"}, content_source)

    scene = runtime.scenes[0]
    assert scene.items[0].source is content_source  # content layer wired to it
    assert len(runtime.sources) == 1  # only the non-content layer got a placeholder

    graph.clear()
    # The placeholder is released; the injected content source is NOT (not owned).
    assert runtime.sources[0].released == 1


def test_content_consumer_delivers_frames_to_the_frame_source():
    from solin.core.scenes.content_frame_channel import SharedFrameChannelWriter
    from solin.core.scenes.content_frame_consumer import ContentFrameConsumer

    pushed: list[tuple] = []

    class _FakeFrameSource:
        source = "content-source"

        def push_bgra(self, data, width, height, stride, *, reset=False) -> bool:
            pushed.append((bytes(data), width, height, stride))
            return True

        def release(self) -> None:
            pass

    writer = SharedFrameChannelWriter(2, 2)
    consumer = ContentFrameConsumer(
        _CompositingRuntime(),
        {"handle_token": writer.name, "width": 2, "height": 2, "transport": "shared_memory_bgra"},
        frame_source_factory=lambda runtime, name: _FakeFrameSource(),
    )
    try:
        assert consumer.start() is True
        assert consumer.source == "content-source"
        writer.write(bytes(range(16)))
        deadline = time.monotonic() + 2.0
        while not pushed and time.monotonic() < deadline:
            time.sleep(0.02)
        assert pushed, "the pump thread never delivered a frame"
        assert pushed[0] == (bytes(range(16)), 2, 2, 8)
    finally:
        consumer.stop()
        writer.close()
        writer.unlink()


def test_content_consumer_start_fails_without_a_channel():
    from solin.core.scenes.content_frame_consumer import ContentFrameConsumer

    consumer = ContentFrameConsumer(
        _CompositingRuntime(),
        {"handle_token": "solin-no-such-channel", "width": 2, "height": 2,
         "transport": "shared_memory_bgra"},
        frame_source_factory=lambda runtime, name: None,
    )
    assert consumer.start() is False


def test_content_consumer_prepares_only_uploaded_current_presentations(monkeypatch):
    import threading
    import solin.core.scenes.content_frame_consumer as consumer_module
    from solin.core.scenes.content_frame_channel import SharedFrameChannelWriter

    # Exercise pumping deterministically, with the worker parked until shutdown.
    monkeypatch.setattr(consumer_module, "_POLL_SECONDS", 60)
    uploads = []

    class FrameSource:
        source = "content-source"

        def push_bgra(self, data, width, height, stride, *, reset=False):
            uploads.append((data[0], reset))
            return data[0] != 99

        def release(self):
            pass

    writer = SharedFrameChannelWriter(2, 2)
    consumer = consumer_module.ContentFrameConsumer(
        _CompositingRuntime(), {"handle_token": writer.name, "width": 2, "height": 2},
        frame_source_factory=lambda runtime, name: FrameSource(),
    )
    try:
        assert consumer.start()
        assert not consumer.wait_for_epoch(1, deadline=time.monotonic())
        for value, epoch, delivered in ((1, 1, True), (2, 1, True), (3, 0, False), (99, 2, False)):
            writer.write(bytes([value]) * 16, media_epoch=epoch)
            assert consumer.pump_once() is delivered
        assert consumer.wait_for_epoch(1, deadline=time.monotonic())
        assert not consumer.wait_for_epoch(2, deadline=time.monotonic())
        writer.write(bytes([4]) * 16, media_epoch=3)
        assert consumer.pump_once()
        assert not consumer.wait_for_epoch(2, deadline=time.monotonic() + 1)
        assert consumer.wait_for_epoch(3, deadline=time.monotonic())
        assert uploads == [(1, True), (2, False), (99, True), (4, True)]

        result = []
        waiter = threading.Thread(
            target=lambda: result.append(consumer.wait_for_epoch(4, deadline=time.monotonic() + 10))
        )
        waiter.start()
        consumer.stop()
        waiter.join(1)
        assert not waiter.is_alive()
        assert result == [False]
    finally:
        consumer.stop()
        writer.close()
        writer.unlink()


def test_prepare_requires_ready_content_but_not_ingress_for_decoded_media():
    from types import SimpleNamespace

    _runtime, engine, _preview = _engine_hydrated_on_a_with_fake_preview()
    waited = []

    def wait_for_epoch(epoch, *, deadline):
        waited.append((epoch, deadline))
        return epoch == 2

    engine._content_consumer = SimpleNamespace(
        wait_for_epoch=wait_for_epoch, source_for_epoch=lambda epoch: "ready-frames"
    )
    payload = {
        "bus_id": "virtual_camera", "scene_id": "b",
        "transition": {"kind": "cut", "duration_ms": 0}, "content_media_epoch": 1,
    }
    response = engine.handle(_request("prepare_scene", payload))
    assert response.message_type == "error"
    assert response.payload["error_code"] == "source_unavailable"
    assert engine._scene_graph._pending == {}
    payload["content_media_epoch"] = 2
    assert engine.handle(_request("prepare_scene", payload)).message_type == "scene_prepared"
    assert [epoch for epoch, _deadline in waited] == [1, 2]
    assert all(deadline > time.monotonic() for _epoch, deadline in waited)

    engine._media_source = SimpleNamespace(source="decoded-media")
    payload["content_media_epoch"] = 3
    payload["content_source_kind"] = "native_media"
    assert engine.handle(_request("prepare_scene", payload)).message_type == "scene_prepared"
    assert len(waited) == 2
    engine._media_source = None
    payload["content_media_epoch"] = None
    assert engine.handle(_request("prepare_scene", payload)).message_type == "scene_prepared"
    assert len(waited) == 2


# ── factory ──────────────────────────────────────────────────────


@pytest.mark.parametrize("compiled", [False, True])
def test_factory_selects_sidecar_arguments_by_compilation_mode(monkeypatch, compiled):
    from solin.core.scenes import libobs_engine
    from solin.core.foundation.constants import LIBOBS_SIDECAR_ARGUMENT

    monkeypatch.setattr(libobs_engine, "IS_COMPILED", compiled)
    executable = "Solin.exe" if compiled else "python.exe"
    monkeypatch.setattr(sys, "executable", str(Path("build") / executable))
    config = create_libobs_scene_engine()._config
    assert config.executable == Path(sys.executable)
    assert config.arguments == (
        (LIBOBS_SIDECAR_ARGUMENT,) if compiled else ("-m", _SIDECAR_MODULE)
    )


def test_factory_is_resilient_to_transient_engine_stalls():
    # The sidecar handles IPC (incl. heartbeats) on one thread, so a heavy hydrate
    # under load can briefly delay a heartbeat. The engine must tolerate that
    # instead of killing a working engine and giving up mid-meeting.
    config = create_libobs_scene_engine()._config
    assert config.heartbeat_timeout_ms >= 8000
    assert config.heartbeat_timeout_ms > config.heartbeat_interval_ms
    assert config.maximum_restarts >= 20
    assert config.restart_window_seconds >= 120


# ── end-to-end: real subprocess under the real supervisor ────────────────────


def test_real_sidecar_handshakes_and_exits_gracefully(monkeypatch):
    # Exercise the real subprocess + supervisor + IPC, but without booting libobs
    # (GPU/display dependent) — that keeps the wire/supervision contract
    # deterministic on any machine. The boot lifecycle is covered above.
    monkeypatch.setenv("SOLIN_LIBOBS_SIDECAR_NO_RUNTIME", "1")
    engine = create_libobs_scene_engine()
    try:
        future = engine.start(session_id="stage1ahandshake", deadline_ms=15_000)
        capabilities = future.result(timeout=20.0)
        assert capabilities.protocol_version == PROTOCOL_VERSION
        assert capabilities.virtual_camera is False

        deadline = time.monotonic() + 5.0
        while engine.health.status != SceneEngineStatus.READY and time.monotonic() < deadline:
            time.sleep(0.02)
        assert engine.health.status == SceneEngineStatus.READY
        process = engine._current_process()
        assert process is not None
    finally:
        engine.stop()
    assert process.returncode == 0


def test_recording_captures_the_same_main_mix_the_virtual_camera_outputs(recording_path):
    # The recording must always be the virtual-camera output, not some other view.
    # Both ride libobs' global mix: the vcam output binds context.get_video()/
    # get_audio(), and the recorder's encoders attach to that same global mix
    # (pylibobs' attach_global). Nothing here may bind a separate view.
    from solin.core.scenes.libobs_recorder import LibobsRecorder

    runtime = _CompositingRuntime()
    recorder = LibobsRecorder(runtime)
    assert recorder.start(recording_path("solin-mix.mp4")) is True

    video, audio = runtime.encoders[-2], runtime.encoders[-1]
    assert video.attach_global is True  # the program composite, not a private view
    assert audio.attach_global is True
    output = runtime.outputs[-1]
    assert output.video_encoder is video and output.audio_encoder is audio
    # the recording output is fed only through those encoders — no separate media
    assert output.media is None
    recorder.stop()


class _FakeProjectionRoute:
    def __init__(self) -> None:
        self.scenes: list[tuple[str, object]] = []
        self.shutdowns = 0
        self.source_ptr = "PROJ"

    def set_scene(self, scene_id: str, source: object) -> bool:
        self.scenes.append((scene_id, source))
        return True

    def prepare_all(self) -> None:
        pass

    def require_prepared_transition(self, kind: str) -> None:
        pass

    def shutdown(self) -> None:
        self.shutdowns += 1


def test_engine_hydrate_points_the_projection_at_its_own_bus_scene():
    # Projection is its own output: hydrate must aim it at the projection bus's
    # scene rather than leaving it on whatever the program shows.
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    route = _FakeProjectionRoute()
    engine._projection_route = route

    engine.handle(_request("hydrate", {
        "document": _TWO_SCENE_DOC,
        "active_scenes": {"media_windows": "b", "virtual_camera": "a", "editor": "a"},
    }))

    assert route.scenes[-1][0] == "b"
    assert route.scenes[-1][1] == "scene-source:solin-scene-b"
    # the program is untouched by the projection routing
    assert engine._scene_graph._active_scene_id == "a"


def test_engine_shutdown_releases_the_projection_route():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    route = _FakeProjectionRoute()
    engine._projection_route = route
    engine.shutdown()
    assert route.shutdowns == 1


def _engine_with_projection_route():
    runtime = _CompositingRuntime()
    engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
    engine.handle(_request("hello"))
    route = _FakeProjectionRoute()
    route.starts: list = []  # type: ignore[attr-defined]

    def _start(scene_id, source, kind, duration_ms):
        route.starts.append((scene_id, source, kind, duration_ms))
        return True

    route.start = _start  # type: ignore[assignment]
    engine._projection_route = route
    engine.handle(_request("hydrate", {
        "document": _TWO_SCENE_DOC,
        "active_scenes": {"media_windows": "a", "virtual_camera": "a", "editor": "a"},
    }))
    return runtime, engine, route


def test_projection_take_animates_its_own_transition_not_the_program():
    runtime, engine, route = _engine_with_projection_route()
    assert engine._scene_graph._active_scene_id == "a"

    prepared = engine.handle(_request("prepare_scene", {
        "bus_id": "media_windows", "scene_id": "b",
        "transition": {"kind": "dissolve", "duration_ms": 300},
    }))
    token = prepared.payload["preparation_token"]
    taken = engine.handle(_request("take_prepared", {
        "bus_id": "media_windows", "scene_id": "b", "preparation_token": token,
    }))

    assert _ack_from_envelope(taken).applied is True
    # the projection animated on its own transition …
    assert route.starts[-1][0] == "b"
    assert route.starts[-1][2] == "dissolve" and route.starts[-1][3] == 300
    # … and the program channel never moved
    assert engine._scene_graph._active_scene_id == "a"
    assert runtime.channels[0].current_source == "scene-source:solin-scene-a"


def test_a_take_cannot_move_an_output_its_token_was_not_prepared_for():
    # The token remembers its output, so a reordered or duplicated take cannot
    # swap the program using a token staged for the projection.
    _runtime, engine, route = _engine_with_projection_route()
    prepared = engine.handle(_request("prepare_scene", {
        "bus_id": "media_windows", "scene_id": "b",
        "transition": {"kind": "cut", "duration_ms": 0},
    }))
    token = prepared.payload["preparation_token"]

    ack = _ack_from_envelope(engine.handle(_request("take_prepared", {
        "bus_id": "virtual_camera", "scene_id": "b", "preparation_token": token,
    })))

    assert ack.applied is False and ack.error_code == "bus_mismatch"
    assert engine._scene_graph._active_scene_id == "a"  # program untouched
    assert route.starts == []  # and the projection did not move either


class _ShowRefLib:
    """Stands in for the unwrapped obs_source_inc/dec_showing symbols."""

    def __init__(self) -> None:
        self.counts: dict[object, int] = {}
        self.events: list[tuple[str, object]] = []

    def obs_source_inc_showing(self, pointer) -> None:
        self.events.append(("show", pointer))
        self.counts[pointer] = self.counts.get(pointer, 0) + 1

    def obs_source_dec_showing(self, pointer) -> None:
        self.events.append(("hide", pointer))
        self.counts[pointer] = self.counts.get(pointer, 0) - 1


def _thumbnail_egress_with_show_refs(monkeypatch):
    from solin.core.scenes import libobs_thumbnail_egress as module
    from solin.core.scenes.content_frame_channel import SharedFrameChannelReader

    lib = _ShowRefLib()
    monkeypatch.setattr("pylibobs._ffi.get_lib", lambda: lib, raising=False)
    sources = {sid: types.SimpleNamespace(_ptr=f"ptr-{sid}") for sid in ("a", "b")}
    egress = module.LibobsThumbnailEgress(
        _CompositingRuntime(), lambda sid: sources.get(sid)
    )
    # The app owns the block; the egress only attaches to it.
    block = SharedFrameChannelReader(None, 64, 72, create=True)
    egress.configure(
        {"transport": "shared_memory_bgra", "handle_token": block.name,
         "width": 64, "height": 72},
        ("a", "b"), 64, 36,
    )
    return egress, lib, block


def test_thumbnailed_scenes_are_show_reffed_so_every_card_is_live(monkeypatch):
    # Same mechanism OBS studio mode uses: show refs start the scene's sources
    # without making them active, so no projection audio reaches the program mix.
    egress, lib, block = _thumbnail_egress_with_show_refs(monkeypatch)
    assert lib.counts == {"ptr-a": 1, "ptr-b": 1}

    egress.shutdown()
    assert all(count == 0 for count in lib.counts.values())  # balanced
    block.close()
    block.unlink()


def test_thumbnail_show_refs_are_dropped_across_a_graph_rebuild(monkeypatch):
    # Scene sources are borrowed, so a rebuild destroys them: decrementing a show
    # ref afterwards would hit freed memory.
    egress, lib, block = _thumbnail_egress_with_show_refs(monkeypatch)

    egress.suspend()
    assert all(count == 0 for count in lib.counts.values())

    egress.resume()
    assert lib.counts == {"ptr-a": 1, "ptr-b": 1}

    egress.shutdown()
    assert all(count == 0 for count in lib.counts.values())
    block.close()
    block.unlink()


@pytest.mark.parametrize("fail", [False, True], ids=["handoff", "resolver-failure"])
def test_thumbnail_scene_handoff_keeps_shared_cameras_showing_and_balances_refs(monkeypatch, fail):
    egress, lib, block = _thumbnail_egress_with_show_refs(monkeypatch)
    lib.events.clear()

    def resolve(scene_id):
        if fail and scene_id == "b":
            raise RuntimeError("scene resolver failed")
        return types.SimpleNamespace(_ptr="new-a" if scene_id == "a" else "ptr-b")

    egress._scene_resolver = resolve
    try:
        egress.refresh_scene_sources()
        if fail:
            assert lib.counts == {"ptr-a": 1, "ptr-b": 1, "new-a": 0}
            assert egress._show_refs == ["ptr-a", "ptr-b"]
        else:
            assert lib.events == [
                ("show", "new-a"), ("show", "ptr-b"),
                ("hide", "ptr-a"), ("hide", "ptr-b"),
            ]
            assert lib.counts == {"ptr-a": 0, "ptr-b": 1, "new-a": 1}
            assert egress._show_refs == ["new-a", "ptr-b"]
    finally:
        egress.shutdown()
        block.close()
        block.unlink()
    assert all(count == 0 for count in lib.counts.values())


_FIT_DOCUMENT = {
    "scenes": [
        {
            "id": "scene-fit",
            "layers": [
                {"id": "contain", "source_id": "content", "visible": True,
                 "fit_mode": "contain",
                 "rect": {"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0}},
                {"id": "cover", "source_id": "cam", "visible": True,
                 "fit_mode": "cover",
                 "rect": {"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0}},
                {"id": "stretch", "source_id": "hidden", "visible": True,
                 "fit_mode": "stretch",
                 "rect": {"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0}},
            ],
        },
    ],
}


def test_each_layer_is_bounded_by_the_fit_it_asked_for():
    """contain letterboxes, cover fills and crops, stretch ignores the aspect.

    Hardcoding SCALE_INNER letterboxed everything, so a camera set to cover its
    rect rendered inside a box instead of filling it.
    """
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    LibobsSceneGraph(runtime).hydrate(_FIT_DOCUMENT, {"virtual_camera": "scene-fit"})

    items = next(s for s in runtime.scenes if s.name == "solin-scene-scene-fit").items
    assert [item.bounds_type for item in items] == [2, 3, 1]  # INNER, OUTER, STRETCH
    assert all(item.bounds_alignment == 0 for item in items)  # all centred


def test_an_unknown_fit_mode_falls_back_to_letterboxing() -> None:
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    LibobsSceneGraph(runtime).hydrate(
        {"scenes": [{"id": "s", "layers": [
            {"id": "L", "source_id": "content", "visible": True, "fit_mode": "wat",
             "rect": {"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0}}]}]},
        {"virtual_camera": "s"},
    )

    items = next(s for s in runtime.scenes if s.name == "solin-scene-s").items
    assert items[0].bounds_type == 2  # contain: never crop on a bad value


def test_one_ip_camera_in_many_scenes_opens_a_single_connection():
    """An IP camera usually serves only one or two concurrent streams.

    Creating a source per layer meant the first scene connected and every other
    scene was refused by the camera and rendered black — the camera appeared to
    work in exactly one scene however many it had been added to.
    """
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    document = {
        "sources": [
            {"id": "cam", "type": "rtsp_camera", "name": "fachada",
             "configuration": {"uri": "rtsp://host/stream"}}
        ],
        "scenes": [
            {"id": "a", "layers": [
                {"id": "L1", "source_id": "cam", "visible": True,
                 "rect": {"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0}}]},
            {"id": "b", "layers": [
                {"id": "L2", "source_id": "cam", "visible": True,
                 "rect": {"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0}}]},
            {"id": "c", "layers": [
                {"id": "L3", "source_id": "cam", "visible": True,
                 "rect": {"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0}}]},
        ],
    }

    LibobsSceneGraph(runtime).hydrate(document, {"virtual_camera": "a"})

    assert len(runtime.rtsp_sources) == 1, "one camera must mean one connection"
    assert [request[0] for request in runtime.rtsp_requests] == ["cam"] * 3
    scenes = {scene.name: scene for scene in runtime.scenes}
    shown = {
        scenes[f"solin-scene-{scene_id}"].items[0].source
        for scene_id in ("a", "b", "c")
    }
    assert len(shown) == 1, "every scene must show the same source object"


def test_two_different_ip_cameras_get_their_own_connections():
    from solin.core.scenes.libobs_scene_builder import LibobsSceneGraph

    runtime = _CompositingRuntime()
    document = {
        "sources": [
            {"id": "cam1", "type": "rtsp_camera", "name": "a",
             "configuration": {"uri": "rtsp://host/one"}},
            {"id": "cam2", "type": "rtsp_camera", "name": "b",
             "configuration": {"uri": "rtsp://host/two"}},
        ],
        "scenes": [
            {"id": "s", "layers": [
                {"id": "L1", "source_id": "cam1", "visible": True,
                 "rect": {"x": 0.0, "y": 0.0, "width": 0.5, "height": 1.0}},
                {"id": "L2", "source_id": "cam2", "visible": True,
                 "rect": {"x": 0.5, "y": 0.0, "width": 0.5, "height": 1.0}}]},
        ],
    }

    LibobsSceneGraph(runtime).hydrate(document, {"virtual_camera": "s"})

    assert len(runtime.rtsp_sources) == 2
