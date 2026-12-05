from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from threading import Event


PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from solin.core.scenes.ipc_protocol import (  # noqa: E402
    SceneIpcEnvelope,
    read_envelope,
    write_envelope,
)
from solin.core.scenes.idle import IdleScreenState  # noqa: E402
from solin.core.scenes.media_control import MEDIA_SLOT_BACKGROUND, MediaPlaybackState  # noqa: E402


def _respond(request: SceneIpcEnvelope, message_type: str, payload: dict[str, object]) -> None:
    write_envelope(
        sys.stdout.buffer,
        SceneIpcEnvelope(
            message_type=message_type,
            request_id=request.request_id,
            session_id=request.session_id,
            process_generation=request.process_generation,
            sequence=request.sequence,
            document_revision=request.document_revision,
            deadline_monotonic_ms=request.deadline_monotonic_ms,
            payload=payload,
        ),
    )


def _ack(request: SceneIpcEnvelope) -> None:
    _respond(
        request,
        "ack",
        {"applied": True, "error_code": "", "error_message": ""},
    )


def _media_stopped(request: SceneIpcEnvelope, *, path: object = "") -> None:
    write_envelope(sys.stdout.buffer, SceneIpcEnvelope(
        message_type="media_playback_state",
        request_id=request.request_id,
        session_id=request.session_id,
        process_generation=request.process_generation,
        sequence=0,
        document_revision=0,
        deadline_monotonic_ms=int(time.monotonic() * 1000) + 2000,
        payload={
            "state": int(MediaPlaybackState.STOPPED),
            "position_ms": 0,
            "duration_ms": 0,
            "path": path,
            "error_code": "",
            "slot": MEDIA_SLOT_BACKGROUND if request.payload["slot"] else 0,
            "audio_silent": True,
            "source_id": request.payload["source_id"],
        },
    ))


def _idle_state(request: SceneIpcEnvelope) -> IdleScreenState | None:
    try:
        if request.message_type == "set_idle_screen" and set(request.payload) != {"idle_screen"}:
            raise ValueError("Invalid idle screen command fields")
        return IdleScreenState.from_record(request.payload.get("idle_screen"))
    except ValueError:
        _respond(request, "ack", {
            "applied": False, "error_code": "invalid_idle_screen",
            "error_message": "Invalid idle screen state",
        })
        return None


def _record_idle(request: SceneIpcEnvelope, state: IdleScreenState, marker: Path | None) -> None:
    if marker is not None:
        with marker.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({
                "message_type": request.message_type,
                "document_revision": request.document_revision,
                "idle_screen": state.to_record(),
            }) + "\n")


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) >= 2 else "normal"
    marker = Path(sys.argv[2]) if len(sys.argv) >= 3 else None
    late_camera_reply = mode in {"late_camera_before_open_ack", "late_camera_after_open_ack"}
    track_media_lifetime = late_camera_reply or mode in {"media_lifetime", "media_lifetime_ignore_stop", "late_media_retirement"}
    media_source: SceneIpcEnvelope | None = None
    retired_media_source: SceneIpcEnvelope | None = None
    unavailable_open: SceneIpcEnvelope | None = None
    camera_request: SceneIpcEnvelope | None = None
    hello_request: SceneIpcEnvelope | None = None
    crash_this_generation = mode == "crash_first" and marker is not None and not marker.exists()
    recording_path = ""
    while request := read_envelope(sys.stdin.buffer):
        if request.process_generation != os.environ["SOLIN_MEDIA_ENGINE_PROCESS_GENERATION"]:
            return 70
        if request.message_type == "hello":
            hello_request = request
            if mode == "wait_for_eof_before_hello_ack" and marker is not None:
                marker.touch()
                continue
            _respond(
                request,
                "hello_ack",
                {
                    "local_cameras": False,
                    "rtsp_cameras": False,
                    "hardware_compositing": False,
                    "virtual_camera": False,
                    "program_recording": True,
                    "audio_input_capture": True,
                    "system_audio_capture": True,
                },
            )
            if mode == "crash_after_hello":
                return 71
            if mode == "malformed_event":
                _respond(
                    request,
                    "source_health",
                    {
                        "source_id": "camera-1",
                        "status": "not-a-status",
                        "configuration_id": "",
                        "error_code": "",
                        "message": "",
                    },
                )
            if crash_this_generation:
                marker.write_text("crashed", encoding="utf-8")
                return 71
        elif request.message_type == "hydrate":
            state = _idle_state(request)
            if state is None:
                continue
            if mode == "slow_hydrate":
                time.sleep(0.75)
            if mode == "reject_hydrate":
                _respond(
                    request,
                    "ack",
                    {
                        "applied": False,
                        "error_code": "invalid_scene_snapshot",
                        "error_message": "The scene snapshot was rejected",
                    },
                )
            else:
                if mode == "idle_contract":
                    _record_idle(request, state, marker)
                _ack(request)
        elif request.message_type == "list_audio_devices":
            _respond(
                request,
                "audio_device_list",
                {
                    "supported": True,
                    "ready": True,
                    "generation": 1,
                    "devices": [
                        {
                            "device_id": "microphone-1",
                            "display_name": "Test microphone",
                            "direction": "input",
                            "is_default": True,
                        },
                        {
                            "device_id": "speakers-1",
                            "display_name": "Test speakers",
                            "direction": "output",
                            "is_default": True,
                        },
                    ],
                    "error_code": "",
                },
            )
        elif request.message_type == "start_program_recording":
            if set(request.payload) != {
                "path",
                "width",
                "height",
                "fps_numerator",
                "fps_denominator",
                "microphone",
                "system_audio",
            } or any(
                set(request.payload.get(field, {})) != {"mode", "device_id"}
                for field in ("microphone", "system_audio")
            ):
                _respond(
                    request,
                    "error",
                    {
                        "error_code": "invalid_recording_payload",
                        "error_message": "Recording payload did not match the scene IPC contract",
                    },
                )
                continue
            recording_path = str(request.payload["path"])
            _respond(
                request,
                "program_recording_state",
                {
                    "status": "recording",
                    "path": recording_path,
                    "error_code": "",
                    "message": "",
                    "microphone_warning": "",
                    "system_audio_warning": "",
                    "dropped_frames": 0,
                    "duplicated_frames": 0,
                    "frame_feed_p95_ns": 0,
                },
            )
            _ack(request)
        elif request.message_type == "set_program_recording_audio":
            if set(request.payload) != {"microphone", "system_audio"} or any(
                set(request.payload.get(field, {})) != {"mode", "device_id"}
                for field in ("microphone", "system_audio")
            ):
                _respond(
                    request,
                    "error",
                    {
                        "error_code": "invalid_recording_audio_payload",
                        "error_message": "Recording audio payload did not match the scene IPC contract",
                    },
                )
                continue
            _ack(request)
        elif request.message_type == "stop_program_recording":
            _respond(
                request,
                "program_recording_state",
                {
                    "status": "idle",
                    "path": recording_path,
                    "error_code": "",
                    "message": "",
                    "microphone_warning": "",
                    "system_audio_warning": "",
                    "dropped_frames": 0,
                    "duplicated_frames": 0,
                    "frame_feed_p95_ns": 0,
                },
            )
            _ack(request)
        elif request.message_type == "prepare_scene":
            if mode == "ignore_prepare":
                continue
            if set(request.payload) != {
                "bus_id",
                "scene_id",
                "transition",
                "content_media_epoch",
                "content_source_kind",
            } or set(
                request.payload.get("transition", {})
            ) != {"kind", "duration_ms"}:
                _respond(
                    request,
                    "error",
                    {
                        "error_code": "invalid_prepare_payload",
                        "error_message": "Prepare payload did not match the scene IPC contract",
                    },
                )
                continue
            if mode == "reject_prepare":
                _respond(
                    request,
                    "error",
                    {
                        "error_code": "source_unavailable",
                        "error_message": "Configured source is unavailable",
                    },
                )
                continue
            _respond(
                request,
                "scene_prepared",
                {
                    "bus_id": request.payload["bus_id"],
                    "scene_id": request.payload["scene_id"],
                    "preparation_token": f"prepared-{request.sequence}",
                    "transition": (
                        {"kind": "cut", "duration_ms": 0}
                        if mode == "transition_fallback"
                        else request.payload["transition"]
                    ),
                    "fallback_applied": mode == "transition_fallback",
                    "fallback_reason": (
                        "transition_pipeline_unavailable"
                        if mode == "transition_fallback"
                        else ""
                    ),
                },
            )
        elif request.message_type == "take_prepared":
            if set(request.payload) != {"bus_id", "scene_id", "preparation_token"}:
                _respond(
                    request,
                    "error",
                    {
                        "error_code": "invalid_take_payload",
                        "error_message": "Take payload did not match the scene IPC contract",
                    },
                )
                continue
            _ack(request)
        elif request.message_type in {
            "preview_layer_geometry",
            "set_output_enabled",
            "set_render_enabled",
            "set_window_targets",
        }:
            _ack(request)
        elif request.message_type == "list_local_cameras":
            if late_camera_reply:
                camera_request = request
                continue
            _respond(
                request,
                "local_camera_list",
                {
                    "supported": True,
                    "ready": True,
                    "generation": 1,
                    "devices": [
                        {
                            "device_id": "camera://device-1",
                            "display_name": "Test camera",
                            "software_device": False,
                            "probe": {
                                "status": "ready",
                                "backend": "media_foundation",
                                "failure_stage": "",
                                "error_code": "",
                                "native_error_code": "",
                            },
                            "resolution_ranges": [],
                            "frame_rate_ranges": [],
                            "formats": [
                                {
                                    "media_type": "video/x-raw",
                                    "pixel_format": "NV12",
                                    "native_format": "",
                                    "width": 1920,
                                    "height": 1080,
                                    "fps_numerator": (
                                        10_000_000 if mode == "camera_exact_fps" else 30_000
                                    ),
                                    "fps_denominator": (
                                        333_333 if mode == "camera_exact_fps"
                                        else 0 if mode == "camera_invalid_fps" else 1_001
                                    ),
                                }
                            ],
                        },
                        {
                            "device_id": "camera://inventory-only",
                            "display_name": "Inventory-only camera",
                            "software_device": False,
                            "probe": {
                                "status": "unverified",
                                "backend": "media_foundation",
                                "failure_stage": "capture_provider",
                                "error_code": "capture_provider_not_reported",
                                "native_error_code": "",
                            },
                            "resolution_ranges": [],
                            "frame_rate_ranges": [],
                            "formats": [],
                        }
                    ],
                    "error_code": "",
                },
            )
        elif request.message_type == "ping":
            if mode == "ignore_heartbeat":
                continue
            _respond(request, "heartbeat", {"monotonic_ms": int(time.monotonic() * 1000)})
        elif request.message_type == "set_idle_screen":
            state = _idle_state(request)
            if state is None:
                continue
            if mode == "idle_contract":
                _record_idle(request, state, marker)
            _ack(request)
        elif request.message_type == "set_content_presentation":
            if set(request.payload) != {"content_media_epoch", "content_source_kind"}:
                return 73
            _ack(request)
            if mode == "write_on_listener_stop":
                _respond(request, "source_health", {
                    "source_id": "trigger-stop",
                    "status": "stopped",
                    "configuration_id": "",
                    "error_code": "",
                    "message": "",
                })
        elif request.message_type == "reconcile_local_cameras":
            _ack(request)
        elif request.message_type == "open_media" and track_media_lifetime:
            path = request.payload["path"]
            if path in {"unavailable.mp4", "expired.mp4"}:
                unavailable_open = request
                continue
            if path == "reject.mp4":
                _respond(request, "ack", {
                    "applied": False, "error_code": "media_open_failed", "error_message": "",
                })
                _media_stopped(request)
                continue
            if path == "crash.mp4":
                return 71
            media_source = request
            if mode == "late_media_retirement" and retired_media_source is not None:
                _media_stopped(retired_media_source)
            if camera_request is not None:
                if mode == "late_camera_after_open_ack":
                    _ack(request)
                _respond(camera_request, "error", {
                    "error_code": "deadline_exceeded",
                    "error_message": "The camera discovery request could not be completed",
                })
                camera_request = None
                if mode == "late_camera_before_open_ack":
                    _ack(request)
            else:
                _ack(request)
        elif request.message_type == "control_media" and track_media_lifetime:
            if unavailable_open is not None:
                if unavailable_open.payload["path"] == "expired.mp4":
                    _respond(unavailable_open, "error", {
                        "error_code": "deadline_exceeded", "error_message": "",
                    })
                else:
                    _respond(unavailable_open, "ack", {
                        "applied": False, "error_code": "runtime_unavailable", "error_message": "",
                    })
                unavailable_open = None
            if media_source is not None:
                closed = request.payload["action"] == "close"
                _media_stopped(media_source, path="" if closed else media_source.payload["path"])
                if closed:
                    retired_media_source = media_source
                    media_source = None
            _ack(request)
        elif request.message_type == "cancel_preparation":
            continue  # fire-and-forget notifications — no response
        else:
            return 72

    # Simulate work a sidecar might still be doing after its input closes.
    if mode in {"ignore_stop", "media_lifetime_ignore_stop"}:
        Event().wait()
    if mode in {"write_on_stop", "write_on_listener_stop"} and hello_request is not None:
        # Exceed the pipe capacity so the child needs an active reader to exit.
        for _ in range(1024):
            _respond(hello_request, "source_health", {
                "source_id": "shutdown-source",
                "status": "stopped",
                "configuration_id": "",
                "error_code": "",
                "message": "x" * 1024,
            })
    if mode == "slow_clean_stop" and marker is not None:
        time.sleep(0.2)
        marker.write_text("clean", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
