from __future__ import annotations

import io
import json
import struct

import pytest

from solin.core.scenes.engine import (
    MediaPresentationReadyEvent,
    MediaTrackSelectedEvent,
    OutputWindowTarget,
    WindowOutputBus,
    WindowTargetLostEvent,
)
from solin.core.scenes.ipc_protocol import (
    MAXIMUM_CONTROL_FRAME_BYTES,
    PROTOCOL_VERSION,
    SceneIpcEnvelope,
    SceneIpcFrameError,
    SceneIpcMessageError,
    decode_envelope,
    encode_envelope,
    read_envelope,
)
from solin.core.scenes.model import BusId
from solin.core.scenes.process_engine import (
    SubprocessSceneEngine,
    _ack_from_envelope,
    _capabilities_from_envelope,
)


def _envelope(**overrides: object) -> SceneIpcEnvelope:
    values: dict[str, object] = {
        "message_type": "hello",
        "request_id": "request-1",
        "session_id": "session-1",
        "process_generation": "generation-1",
        "sequence": 1,
        "document_revision": 2,
        "deadline_monotonic_ms": 3000,
        "payload": {"probe": True},
    }
    values.update(overrides)
    return SceneIpcEnvelope(**values)


def test_envelope_round_trips_through_a_fragmented_stream() -> None:
    expected = _envelope(payload={"name": "Câmera", "enabled": True})
    stream = _FragmentedStream(encode_envelope(expected), fragment_size=3)

    assert read_envelope(stream) == expected
    assert read_envelope(stream) is None


def test_decoder_rejects_duplicate_and_unknown_envelope_fields() -> None:
    record = _envelope().to_record()
    encoded = json.dumps(record, separators=(",", ":"))
    duplicate = encoded.replace('"payload":', '"sequence":9,"payload":')
    with pytest.raises(SceneIpcMessageError, match="duplicate"):
        decode_envelope(duplicate.encode())

    record["unexpected"] = True
    with pytest.raises(SceneIpcMessageError, match="fields"):
        decode_envelope(json.dumps(record).encode())


def test_decoder_rejects_a_sidecar_from_the_previous_protocol_generation() -> None:
    record = _envelope().to_record()
    record["protocol_version"] = PROTOCOL_VERSION - 1

    with pytest.raises(SceneIpcMessageError, match="protocol version"):
        decode_envelope(json.dumps(record).encode())


def test_camera_native_format_identity_requires_current_protocol() -> None:
    for version in (PROTOCOL_VERSION - 1, PROTOCOL_VERSION + 1, True, float(PROTOCOL_VERSION)):
        with pytest.raises(SceneIpcMessageError, match="protocol version"):
            _envelope(protocol_version=version)


def _capabilities_payload() -> dict[str, object]:
    return {
        "local_cameras": True,
        "rtsp_cameras": True,
        "hardware_compositing": True,
        "virtual_camera": True,
        "program_recording": False,
        "audio_input_capture": True,
        "system_audio_capture": False,
    }


def test_scene_handshake_decodes_current_capabilities() -> None:
    envelope = _envelope(message_type="hello_ack", payload=_capabilities_payload())

    capabilities = _capabilities_from_envelope(envelope)

    assert capabilities.protocol_version == PROTOCOL_VERSION
    assert capabilities.process_generation == envelope.process_generation
    assert capabilities.local_cameras
    assert capabilities.hardware_compositing
    assert capabilities.virtual_camera
    assert not capabilities.program_recording
    assert not capabilities.system_audio_capture


@pytest.mark.parametrize("invalid", ["missing_field", "extra_field", "non_boolean"])
def test_scene_handshake_rejects_malformed_capabilities(invalid: str) -> None:
    payload = _capabilities_payload()
    if invalid == "missing_field":
        payload.pop("virtual_camera")
    elif invalid == "extra_field":
        payload["unexpected_capability"] = False
    else:
        payload["program_recording"] = 0
    envelope = _envelope(message_type="hello_ack", payload=payload)

    with pytest.raises(SceneIpcMessageError):
        _capabilities_from_envelope(envelope)


def test_decoder_rejects_non_finite_json_and_invalid_utf8() -> None:
    encoded = json.dumps(_envelope().to_record()).replace("true", "NaN", 1)
    with pytest.raises(SceneIpcMessageError, match="constant"):
        decode_envelope(encoded.encode())
    with pytest.raises(SceneIpcMessageError, match="UTF-8"):
        decode_envelope(b"\xff")


def test_reader_rejects_oversized_and_truncated_frames_before_decoding() -> None:
    oversized = struct.pack(">I", MAXIMUM_CONTROL_FRAME_BYTES + 1)
    with pytest.raises(SceneIpcFrameError, match="exceeds"):
        read_envelope(io.BytesIO(oversized))

    truncated = struct.pack(">I", 5) + b"abc"
    with pytest.raises(SceneIpcFrameError, match="truncated"):
        read_envelope(io.BytesIO(truncated))


def test_encoder_rejects_non_json_payload_values() -> None:
    with pytest.raises(SceneIpcMessageError, match="strict JSON"):
        encode_envelope(_envelope(payload={"invalid": object()}))


def _window_target(**overrides):
    return OutputWindowTarget(**{
        "bus_id": BusId.MEDIA_WINDOWS,
        "target_id": "projection",
        "screen_id": "screen-1",
        "native_handle": 1,
        "x": 0,
        "y": 0,
        "width": 640,
        "height": 360,
        "device_pixel_ratio": 1.0,
        **overrides,
    })


@pytest.mark.parametrize("binding_id", [0, 2**63 - 1, 2**63, -1, True])
def test_surface_binding_id_matches_the_lost_event_sequence(binding_id):
    endpoint = "org.pylibobs.surfaces.projection"
    kwargs = {"surface_endpoint": endpoint, "surface_binding_id": binding_id}
    if type(binding_id) is int and 0 <= binding_id < 2**63:
        target = _window_target(native_handle=0, **kwargs)
        lost = _envelope(message_type="window_target_lost", sequence=binding_id, payload={
            "target_id": target.target_id, "surface_endpoint": endpoint,
        })
        event, = _receive_event(lost)
        assert isinstance(event, WindowTargetLostEvent)
        assert event.surface_binding_id == target.surface_binding_id
    else:
        with pytest.raises(ValueError, match="surface binding id"):
            _window_target(native_handle=0, **kwargs)
        with pytest.raises(ValueError, match="surface binding id"):
            WindowTargetLostEvent("session-1", "generation-1", "projection", endpoint, binding_id)


def test_direct_preview_has_a_binding_id():
    target = _window_target(bus_id=WindowOutputBus.PREVIEW, surface_binding_id=2**63 - 1)
    assert target.surface_binding_id == 2**63 - 1
    with pytest.raises(ValueError, match="surface binding id"):
        _window_target(bus_id=WindowOutputBus.PREVIEW, surface_binding_id=2**63)
    with pytest.raises(ValueError, match="surface endpoint"):
        _window_target(surface_binding_id=1)


def _receive_event(envelope):
    client = SubprocessSceneEngine(("unused",))
    client._session_id = envelope.session_id
    client._process_generation = envelope.process_generation
    events = []
    unsubscribe = client.subscribe(events.append)
    try:
        decoded = read_envelope(io.BytesIO(encode_envelope(envelope)))
        client._receive(decoded, envelope.process_generation)
        return events
    finally:
        unsubscribe()


@pytest.mark.parametrize(("message_type", "event_type"), [
    ("media_track_selected", MediaTrackSelectedEvent),
    ("media_presentation_ready", MediaPresentationReadyEvent),
])
@pytest.mark.parametrize("epoch", [0, 2**63, 2**64 - 1, 2**64, -1, True, 1.0])
def test_media_event_epoch_uses_the_unsigned_64_bit_range(message_type, event_type, epoch):
    envelope = _envelope(message_type=message_type, payload={"content_media_epoch": epoch, "has_video": True})
    if type(epoch) is int and 0 <= epoch < 2**64:
        event, = _receive_event(envelope)
        assert isinstance(event, event_type)
        assert event.content_media_epoch == epoch
    else:
        with pytest.raises(SceneIpcMessageError, match="epoch"):
            _receive_event(envelope)


@pytest.mark.parametrize(("target_id", "valid"), [
    ("Janela principal", True),
    ("Projeção", True),
    ("a" * 256, True),
    ("", False),
    ("a" * 257, False),
    ("invalid\x7f", False),
    (7, False),
])
def test_window_ack_and_lost_event_use_the_window_model_id_contract(target_id, valid):
    ack = _envelope(message_type="ack", payload={
        "applied": False,
        "error_code": "window_targets_failed",
        "error_message": "",
        "failed_target_ids": [target_id],
        "unbound_target_ids": [target_id],
    })
    lost = _envelope(message_type="window_target_lost", payload={
        "target_id": target_id, "surface_endpoint": "org.pylibobs.surfaces.projection",
    })
    if valid:
        target = _window_target(target_id=target_id)
        response = _ack_from_envelope(ack)
        assert response.failed_target_ids == response.unbound_target_ids == (target.target_id,)
        event, = _receive_event(lost)
        assert event.target_id == target.target_id
    else:
        with pytest.raises(ValueError, match="target id"):
            _window_target(target_id=target_id)
        with pytest.raises(SceneIpcMessageError, match="target id"):
            _ack_from_envelope(ack)
        with pytest.raises(SceneIpcMessageError, match="target id"):
            _receive_event(lost)


class _FragmentedStream:
    def __init__(self, value: bytes, *, fragment_size: int) -> None:
        self._stream = io.BytesIO(value)
        self._fragment_size = fragment_size

    def read(self, size: int = -1) -> bytes:
        return self._stream.read(min(size, self._fragment_size))
