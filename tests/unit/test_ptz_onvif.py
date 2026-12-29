"""SOAP and profile-scoped transport behavior with no network or keyring."""

import asyncio
import base64
import hashlib
import ssl
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from threading import Event
from unittest.mock import MagicMock, Mock
from xml.etree import ElementTree as ET

import aiohttp
import pytest

from solin.core.cameras import vault
from solin.core.cameras.ptz import binding_from_record, create_executor, preset_from_record
from solin.core.cameras.ptz.engine import (
    PtzCancellation,
    PtzCancelledError,
    PtzControlRequest,
    PtzCredentials,
    PtzExecutionError,
    PtzRecallRequest,
)
from solin.core.cameras.ptz.engine import PtzControlKind as Kind
from solin.core.cameras.ptz.onvif import (
    AiohttpOnvifTransport,
    OnvifHttpResponse,
    OnvifPtzAdapter,
    soap_envelope,
)

RECORD = dict(protocol="onvif", endpoint="https://camera.invalid/ptz", profileToken="A&B", credentialRef="")
BINDING = binding_from_record(RECORD)
PRESET = dict(id="p", name="Wide", remoteToken="7", position=None)


def _reply(content="", status=200):
    return OnvifHttpResponse(status, soap_envelope(ET.fromstring(content or "<Response/>"), None))


def _control(kind, **kwargs):
    return PtzControlRequest("req", "cam", BINDING, kind, 20.0, **kwargs)


def test_profile_credentials_used_only_by_worker_and_camera_token_returned(monkeypatch):
    reference = "a" * 32
    lookup = Mock(side_effect=[("operator", "private"), None])
    monkeypatch.setattr(vault, "resolve", lookup)
    transport = Mock(
        return_value=_reply("<SetPresetResponse><PresetToken>new</PresetToken></SetPresetResponse>")
    )
    monkeypatch.setattr(AiohttpOnvifTransport, "call", transport)
    target = binding_from_record(dict(RECORD, credentialRef=reference))
    with closing(create_executor("test-profile")) as executor:
        lookup.assert_not_called()
        result = executor.create_preset(camera_source_id="cam", binding=target, name="Test & Test").result(1)
        assert result.preset_token == "new" and result.succeeded
        lookup.assert_called_once_with("test-profile", reference)
        missing = executor.create_preset(camera_source_id="cam", binding=target, name="Test").result(1)
        assert missing.error_code == "ptz_credentials_not_found"
    transport.assert_called_once()
    call = transport.call_args.kwargs
    assert call["credentials"] == PtzCredentials("operator", "private")
    root = ET.fromstring(call["payload"])
    assert root.findtext(".//{*}ProfileToken") == "A&B"
    assert root.findtext(".//{*}PresetName") == "Test & Test"
    assert root.find(".//{*}PresetToken") is None


def test_soap_digest_includes_offset_nonce_and_no_plaintext():
    credentials = PtzCredentials("user", "sensitive")
    before = datetime.now(UTC)
    payload = soap_envelope(ET.Element("Probe"), credentials, clock_offset_seconds=60)
    root = ET.fromstring(payload)
    created = root.findtext(".//{*}Created") or ""
    assert (
        before + timedelta(seconds=59.999)
        <= datetime.fromisoformat(created)
        <= datetime.now(UTC) + timedelta(seconds=60)
    )
    nonce = base64.b64decode(root.findtext(".//{*}Nonce") or "")
    digest = hashlib.sha1(nonce + created.encode() + b"sensitive").digest()
    assert base64.b64encode(digest) in payload
    assert b"sensitive" not in payload and "sensitive" not in repr(credentials)


@pytest.mark.parametrize("absolute", [True, False])
def test_recall_requires_two_consecutive_idle_reports(absolute):
    transport = Mock()
    transport.call.side_effect = [_reply()] + [
        _reply(f"<MoveStatus><PanTilt>IDLE</PanTilt><Zoom>{value}</Zoom></MoveStatus>")
        for value in ("IDLE", "MOVING", "UNKNOWN", "IDLE", "IDLE")
    ]
    adapter = OnvifPtzAdapter(transport=transport, clock=lambda: 10.0)
    record = dict(PRESET, remoteToken="", position=dict(pan=-0.5, tilt=0, zoom=0.25)) if absolute else PRESET
    preset = preset_from_record("cam", record)
    cancel = Mock(spec=PtzCancellation)
    adapter.recall(PtzRecallRequest("req", "cam", BINDING, preset, 12.0), cancel)
    first, *statuses = transport.call.call_args_list
    root = ET.fromstring(first.kwargs["payload"])
    if absolute:
        assert first.kwargs["action"].endswith("/AbsoluteMove")
        pan = root.find(".//{*}PanTilt")
        assert pan is not None and pan.attrib == {"x": "-0.5", "y": "0"}
        zoom = root.find(".//{*}Zoom")
        assert zoom is not None and zoom.attrib == {"x": "0.25"}
    else:
        assert first.kwargs["action"].endswith("/GotoPreset")
        assert root.findtext(".//{*}PresetToken") == "7"
    assert len(statuses) == 5 and all(call.kwargs["action"].endswith("/GetStatus") for call in statuses)


def test_movement_stop_and_named_storage():
    transport = Mock()
    transport.call.return_value = _reply()
    adapter = OnvifPtzAdapter(transport=transport, clock=lambda: 10.0)
    preset = preset_from_record("cam", PRESET)
    for request in (
        _control(Kind.MOVE, pan=-1, zoom=0.5),
        _control(Kind.STOP),
        _control(Kind.STORE_PRESET, preset=preset),
    ):
        adapter.control(request, PtzCancellation())
    move, stop, store = [ET.fromstring(call.kwargs["payload"]) for call in transport.call.call_args_list]
    zoom = move.find(".//{*}Velocity/{*}Zoom")
    assert zoom is not None and zoom.attrib == {"x": "0.5"}
    assert move.findtext(".//{*}Timeout")
    assert all(stop.findtext(".//{*}Stop/{*}" + axis) == "true" for axis in ("PanTilt", "Zoom"))
    assert store.findtext(".//{*}SetPreset/{*}PresetToken") == "7"


@pytest.mark.parametrize(
    ("reply", "error"),
    [
        (_reply(status=401), "ptz_authentication_failed"),
        (_reply(status=403), "ptz_authorization_failed"),
        (_reply("<Fault>ter:NotAuthorized</Fault>", 500), "ptz_authentication_failed"),
        (_reply("<Fault>wsse:FailedAuthentication</Fault>"), "ptz_authentication_failed"),
        (_reply("<Fault/>", 500), "ptz_onvif_fault"),
        (_reply("<Fault/>"), "ptz_onvif_fault"),
        (_reply(), "ptz_onvif_preset_token_missing"),
        (OnvifHttpResponse(200, b"broken"), "ptz_onvif_response_invalid"),
        (OnvifHttpResponse(301, b""), "ptz_onvif_http_error"),
    ],
)
def test_unconfirmed_creates_fail(reply, error):
    transport = Mock()
    transport.call.return_value = reply
    adapter = OnvifPtzAdapter(transport=transport, clock=lambda: 1.0)
    with pytest.raises(PtzExecutionError, match=error):
        adapter.control(_control(Kind.CREATE_PRESET, preset_name="New"), PtzCancellation())


def _http(cancellation):
    return AiohttpOnvifTransport().call(
        endpoint=RECORD["endpoint"],
        action="urn:example",
        payload=b"<test/>",
        credentials=PtzCredentials("operator", "private"),
        timeout_seconds=5,
        cancellation=cancellation,
    )


def _fake_session(monkeypatch, chunks):
    session = MagicMock()
    monkeypatch.setattr(aiohttp, "ClientSession", session)
    post = MagicMock()
    session.return_value.__aenter__.return_value = Mock(post=post)
    response = Mock()
    post.return_value.__aenter__.return_value = response
    response.status = 200
    response.content.iter_any.side_effect = chunks
    return post


def test_streamed_http_limits_and_redirect_policy(monkeypatch):
    async def chunks():
        yield b"first"
        yield b"second"

    post = _fake_session(monkeypatch, chunks)
    assert _http(PtzCancellation()).body == b"firstsecond"
    assert post.call_args.kwargs["allow_redirects"] is False
    context = post.call_args.kwargs["ssl"]
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED

    async def oversized():
        yield b"a" * (1024 * 1024)
        yield b"b"

    _fake_session(monkeypatch, oversized)
    with pytest.raises(PtzExecutionError, match="ptz_onvif_response_too_large"):
        _http(PtzCancellation())


def test_cancellation_interrupts_blocked_read_and_prevents_reuse(monkeypatch):
    reading = Event()

    async def chunks():
        reading.set()
        await asyncio.Event().wait()
        yield b"late"

    post = _fake_session(monkeypatch, chunks)
    token = PtzCancellation()
    with ThreadPoolExecutor(1) as pool:
        request = pool.submit(_http, token)
        assert reading.wait(1)
        token.cancel()
        with pytest.raises(PtzCancelledError):
            request.result(1)
    with pytest.raises(PtzCancelledError):
        _http(token)
    post.assert_called_once()
