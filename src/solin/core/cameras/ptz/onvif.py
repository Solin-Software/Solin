"""SOAP transport shared with discovery and completion-sensitive ONVIF PTZ operations."""

import asyncio
import base64
import hashlib
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol
from xml.etree import ElementTree as ET

from solin.core.tls import client_context

from .engine import (
    PtzCancellation,
    PtzControlKind,
    PtzControlRequest,
    PtzCredentialResolver,
    PtzCredentials,
    PtzExecutionError,
    PtzRecallRequest,
)
from .model import OnvifPtzBinding, PtzProtocol, validate_endpoint, validate_text

_SOAP = "{http://www.w3.org/2003/05/soap-envelope}"
_PTZ = "http://www.onvif.org/ver20/ptz/wsdl"
_SCHEMA = "{http://www.onvif.org/ver10/schema}"
_WSS = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-"
_WSSE = "{" + _WSS + "wss-wssecurity-secext-1.0.xsd}"
_WSU = "{" + _WSS + "wss-wssecurity-utility-1.0.xsd}"
_RESPONSE_LIMIT = 1024 * 1024


def soap_envelope(
    operation: ET.Element, credentials: PtzCredentials | None, *, clock_offset_seconds: float = 0.0
) -> bytes:
    envelope = ET.Element(_SOAP + "Envelope")
    header = ET.SubElement(envelope, _SOAP + "Header")
    if credentials is not None:
        security = ET.SubElement(header, _WSSE + "Security", {_SOAP + "mustUnderstand": "true"})
        token = ET.SubElement(security, _WSSE + "UsernameToken")
        nonce = secrets.token_bytes(20)
        now = datetime.now(UTC) + timedelta(seconds=clock_offset_seconds)
        created = now.isoformat(timespec="milliseconds").replace("+00:00", "Z")
        # UsernameToken 1.0 specifies SHA-1 over the raw nonce, timestamp and password.
        digest = hashlib.sha1(nonce + created.encode() + credentials.password.encode()).digest()
        ET.SubElement(token, _WSSE + "Username").text = credentials.username
        ET.SubElement(
            token, _WSSE + "Password", Type=_WSS + "wss-username-token-profile-1.0#PasswordDigest"
        ).text = base64.b64encode(digest).decode("ascii")
        ET.SubElement(
            token, _WSSE + "Nonce", EncodingType=_WSS + "wss-soap-message-security-1.0#Base64Binary"
        ).text = base64.b64encode(nonce).decode("ascii")
        ET.SubElement(token, _WSU + "Created").text = created
    ET.SubElement(envelope, _SOAP + "Body").append(operation)
    return ET.tostring(envelope, encoding="utf-8", xml_declaration=True)


@dataclass(frozen=True, slots=True)
class OnvifHttpResponse:
    status: int
    body: bytes

    def __post_init__(self) -> None:
        if not 100 <= self.status <= 599 or len(self.body) > _RESPONSE_LIMIT:
            raise ValueError("Invalid ONVIF response")


class OnvifTransport(Protocol):
    def call(
        self,
        *,
        endpoint: str,
        action: str,
        payload: bytes,
        credentials: PtzCredentials | None,
        timeout_seconds: float,
        cancellation: PtzCancellation,
    ) -> OnvifHttpResponse: ...


class AiohttpOnvifTransport:
    def call(
        self,
        *,
        endpoint: str,
        action: str,
        payload: bytes,
        credentials: PtzCredentials | None,
        timeout_seconds: float,
        cancellation: PtzCancellation,
    ) -> OnvifHttpResponse:
        cancellation.raise_if_cancelled()
        validate_endpoint(endpoint)
        import aiohttp

        async def send() -> OnvifHttpResponse:
            auth = (
                (aiohttp.DigestAuthMiddleware(credentials.username, credentials.password),)
                if credentials
                else ()
            )
            headers = {
                "Content-Type": f'application/soap+xml; charset="utf-8"; action="{action}"',
                "Accept": "application/soap+xml",
                "Accept-Encoding": "identity",
            }
            async with (
                aiohttp.ClientSession(
                    middlewares=auth,
                    trust_env=False,
                    auto_decompress=False,
                    timeout=aiohttp.ClientTimeout(total=timeout_seconds),
                ) as session,
                session.post(
                    endpoint, data=payload, headers=headers, ssl=client_context(), allow_redirects=False
                ) as response,
            ):
                body = bytearray()
                async for chunk in response.content.iter_any():
                    if len(body) + len(chunk) > _RESPONSE_LIMIT:
                        raise PtzExecutionError("ptz_onvif_response_too_large")
                    body.extend(chunk)
                return OnvifHttpResponse(response.status, bytes(body))

        try:
            return asyncio.run(cancellation.run(send, timeout_seconds))
        except TimeoutError:
            raise
        except aiohttp.ClientConnectorCertificateError as exc:
            raise PtzExecutionError("ptz_tls_verification_failed") from exc
        except aiohttp.ClientSSLError as exc:
            raise PtzExecutionError("ptz_tls_failed") from exc
        except aiohttp.ClientError as exc:
            raise PtzExecutionError("ptz_network_unavailable") from exc


def authentication_fault(fault: ET.Element | None) -> bool:
    """Some devices report rejected credentials in a SOAP fault instead of HTTP 401."""
    if fault is None:
        return False
    reason = " ".join(fault.itertext()).casefold()
    return any(
        word in reason
        for word in ("notauthorized", "not authorized", "authority failure", "failedauthentication")
    )


def _response(response: OnvifHttpResponse) -> ET.Element:
    if response.status == 401:
        raise PtzExecutionError("ptz_authentication_failed")
    if response.status == 403:
        raise PtzExecutionError("ptz_authorization_failed")
    ok = 200 <= response.status < 300
    try:
        root = ET.fromstring(response.body)
    except (ET.ParseError, ValueError, LookupError) as exc:
        raise PtzExecutionError("ptz_onvif_response_invalid" if ok else "ptz_onvif_http_error") from exc
    fault = root.find(".//{*}Fault")
    if authentication_fault(fault):
        raise PtzExecutionError("ptz_authentication_failed")
    if fault is not None:
        raise PtzExecutionError("ptz_onvif_fault")
    if not ok:
        raise PtzExecutionError("ptz_onvif_http_error")
    body = root.find("{*}Body")
    if not root.tag.endswith("}Envelope") or body is None:
        raise PtzExecutionError("ptz_onvif_response_invalid")
    return body


def _idle(body: ET.Element) -> bool:
    status = body.find(".//{*}MoveStatus")
    if status is None:
        raise PtzExecutionError("ptz_move_status_unavailable")
    axes = [
        (axis.text or "").strip().upper()
        for axis in status
        if axis.tag.rsplit("}", 1)[-1] in ("PanTilt", "Zoom")
    ]
    if not axes or any(value not in ("MOVING", "IDLE", "UNKNOWN") for value in axes):
        raise PtzExecutionError("ptz_move_status_invalid")
    return all(value == "IDLE" for value in axes)


def _operation(name: str, profile: str) -> ET.Element:
    op = ET.Element(f"{{{_PTZ}}}{name}")
    ET.SubElement(op, f"{{{_PTZ}}}ProfileToken").text = profile
    return op


def _axes(target: ET.Element, pan: float, tilt: float, zoom: float, *, absolute: bool) -> None:
    if absolute or pan or tilt:
        ET.SubElement(target, _SCHEMA + "PanTilt", x=str(pan), y=str(tilt))
    if absolute or zoom:
        ET.SubElement(target, _SCHEMA + "Zoom", x=str(zoom))


class OnvifPtzAdapter:
    protocol = PtzProtocol.ONVIF

    def __init__(
        self,
        *,
        transport: OnvifTransport,
        credentials: PtzCredentialResolver | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._transport = transport
        self._credentials = credentials
        self._clock = clock

    def _session(
        self, request: PtzRecallRequest | PtzControlRequest, cancellation: PtzCancellation
    ) -> tuple[str, Callable[[ET.Element], ET.Element]]:
        cancellation.raise_if_cancelled()
        binding = request.binding
        if not isinstance(binding, OnvifPtzBinding):
            raise PtzExecutionError("ptz_binding_mismatch")
        if not binding.profile_token:
            raise PtzExecutionError("ptz_profile_token_required")
        credentials = None
        if binding.credential_ref:
            if self._credentials is None:
                raise PtzExecutionError("ptz_credentials_unavailable")
            credentials = self._credentials.resolve(binding.credential_ref)
            if credentials is None:
                raise PtzExecutionError("ptz_credentials_not_found")

        def invoke(operation: ET.Element) -> ET.Element:
            cancellation.raise_if_cancelled()
            remaining = request.remaining_seconds(self._clock)
            if not remaining:
                raise TimeoutError
            response = self._transport.call(
                endpoint=binding.endpoint,
                action=_PTZ + "/" + operation.tag.split("}")[-1],
                payload=soap_envelope(operation, credentials),
                credentials=credentials,
                timeout_seconds=remaining,
                cancellation=cancellation,
            )
            cancellation.raise_if_cancelled()
            return _response(response)

        return binding.profile_token, invoke

    def recall(self, request: PtzRecallRequest, cancellation: PtzCancellation) -> None:
        profile, invoke = self._session(request, cancellation)
        preset = request.preset
        if preset.remote_token:
            op = _operation("GotoPreset", profile)
            ET.SubElement(op, f"{{{_PTZ}}}PresetToken").text = preset.remote_token
        elif (position := preset.position) is not None:
            op = _operation("AbsoluteMove", profile)
            _axes(
                ET.SubElement(op, f"{{{_PTZ}}}Position"),
                position.pan,
                position.tilt,
                position.zoom,
                absolute=True,
            )
        else:
            raise PtzExecutionError("ptz_preset_target_required")
        invoke(op)
        # A camera may briefly report idle before it starts moving.
        consecutive = 0
        status = _operation("GetStatus", profile)
        while consecutive < 2:
            cancellation.wait(min(0.1, request.remaining_seconds(self._clock)))
            consecutive = consecutive + 1 if _idle(invoke(status)) else 0

    def control(self, request: PtzControlRequest, cancellation: PtzCancellation) -> str | None:
        profile, invoke = self._session(request, cancellation)
        if request.kind is PtzControlKind.MOVE:
            op = _operation("ContinuousMove", profile)
            _axes(
                ET.SubElement(op, f"{{{_PTZ}}}Velocity"),
                request.pan,
                request.tilt,
                request.zoom,
                absolute=False,
            )
            ET.SubElement(op, f"{{{_PTZ}}}Timeout").text = "PT0.75S"
        elif request.kind is PtzControlKind.STOP:
            op = _operation("Stop", profile)
            for axis in ("PanTilt", "Zoom"):
                ET.SubElement(op, f"{{{_PTZ}}}{axis}").text = "true"
        else:
            op = _operation("SetPreset", profile)
            preset = request.preset
            ET.SubElement(op, f"{{{_PTZ}}}PresetName").text = preset.name if preset else request.preset_name
            if preset:
                if not preset.remote_token:
                    raise PtzExecutionError("ptz_preset_target_required")
                ET.SubElement(op, f"{{{_PTZ}}}PresetToken").text = preset.remote_token
        body = invoke(op)
        if request.kind is PtzControlKind.CREATE_PRESET:
            token = (body.findtext(".//{*}SetPresetResponse/{*}PresetToken") or "").strip()
            if not token:
                raise PtzExecutionError("ptz_onvif_preset_token_missing")
            validate_text(token, 512)
            return token
        return None
