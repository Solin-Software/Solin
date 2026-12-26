"""User-initiated LAN discovery and ONVIF stream or PTZ profile resolution."""

import asyncio
import re
import socket
from datetime import UTC, datetime
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network, ip_address
from time import monotonic
from urllib.parse import SplitResult, unquote, urlsplit
from uuid import uuid4
from xml.etree import ElementTree as ET

from .ptz.engine import PtzCancellation, PtzCredentials, PtzExecutionError
from .ptz.model import validate_endpoint, validate_text
from .ptz.onvif import (
    AiohttpOnvifTransport,
    OnvifHttpResponse,
    OnvifTransport,
    authentication_fault,
    soap_envelope,
)

_DEVICE = "http://www.onvif.org/ver10/device/wsdl"
_MEDIA = "http://www.onvif.org/ver10/media/wsdl"
_SCHEMA = "{http://www.onvif.org/ver10/schema}"
_WSD = "239.255.255.250"
_LAN = tuple(IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16"))
_ULA = IPv6Network("fc00::/7")
_PROBE = """<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"
    xmlns:a="http://schemas.xmlsoap.org/ws/2004/08/addressing"
    xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery"
    xmlns:dn="http://www.onvif.org/ver10/network/wsdl">
  <s:Header>
    <a:Action s:mustUnderstand="1">http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</a:Action>
    <a:MessageID>uuid:{}</a:MessageID>
    <a:ReplyTo><a:Address>http://schemas.xmlsoap.org/ws/2004/08/addressing/role/anonymous</a:Address></a:ReplyTo>
    <a:To s:mustUnderstand="1">urn:schemas-xmlsoap-org:ws:2005:04:discovery</a:To>
  </s:Header>
  <s:Body><d:Probe><d:Types>dn:NetworkVideoTransmitter</d:Types></d:Probe></s:Body>
</s:Envelope>"""
_BARE_AMP = re.compile(rb"&(?!(?:amp|quot|apos|gt|lt|#\d+|#x[0-9a-fA-F]+);)")
_LABEL = re.compile(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?")
type _Rows = list[dict[str, str]]


class DiscoveryError(RuntimeError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _body(data: bytes, message_id: str = "") -> ET.Element | None:
    # Cameras sometimes omit XML escaping in stream query strings. Never expand a DTD.
    if b"\0" in data or b"<!DOCTYPE" in data:
        return None
    try:
        root = ET.fromstring(_BARE_AMP.sub(b"&amp;", data))
    except (ET.ParseError, ValueError, LookupError):
        return None
    if root.tag.rsplit("}", 1)[-1] != "Envelope":
        return None
    relates = root.findtext("{*}Header/{*}RelatesTo", "").strip()
    if message_id and relates and relates.removeprefix("urn:") != f"uuid:{message_id}":
        return None
    return root.find("{*}Body")


def _local(address: IPv4Address | IPv6Address) -> bool:
    if isinstance(address, IPv6Address):
        return address in _ULA
    return any(address in network for network in _LAN)


def _resolve(host: str) -> str:
    try:
        address = ip_address(host)
    except ValueError:
        if (
            len(host) > 253
            or re.fullmatch(r"[0-9.-]+", host)
            or not all(_LABEL.fullmatch(part) for part in host.split("."))
        ):
            raise ValueError from None
        # Resolve once. Never let a later DNS answer change the recipient of credentials.
        try:
            address = IPv4Address(socket.gethostbyname(host))
        except OSError:
            raise DiscoveryError("onvif_unreachable") from None
    if not _local(address):
        raise ValueError
    return str(address)


def _at_host(url: SplitResult, host: str) -> str:
    authority = f"[{host}]" if ":" in host else host
    if url.port is not None:
        authority += f":{url.port}"
    return url._replace(netloc=authority).geturl()


def _http_url(value: str) -> SplitResult:
    if any(c in value for c in "@?#%="):
        raise ValueError
    validate_endpoint(value)
    url = urlsplit(value)
    if not re.fullmatch(r"[/\w.-]*", url.path):
        raise ValueError
    return url


def stream_host(uri: str) -> str:
    """Suggest a search target without resolving it or caching RTSP credentials."""
    match = re.match(r"rtsps?://([^/?#]+)", uri.strip(), re.I)
    if not match:
        return ""
    authority = match[1].rpartition("@")[2]
    try:
        return _http_url(f"http://{authority}").hostname or ""
    except ValueError:
        return ""


def _device(text: str, *, search: bool) -> tuple[str, str, bool]:
    """Normalize a single user target. Only a bare host warrants a directed probe."""
    text = text.strip()
    bare = "://" not in text
    try:
        if bare:
            if not search or "/" in text:
                raise ValueError
            if text.count(":") > 1 and not text.startswith("["):
                text = f"[{IPv6Address(text)}]"
            text = f"http://{text}/onvif/device_service"
        url = _http_url(text)
        host = _resolve(url.hostname or "")
        if not url.path or url.path == "/":
            url = url._replace(path="/onvif/device_service")
        return _at_host(url, host), host, bare and url.port is None
    except ValueError:
        raise DiscoveryError("onvif_search_target_invalid" if search else "onvif_address_invalid") from None


def _contains_login(text: str, credentials: PtzCredentials | None) -> bool:
    if not credentials:
        return False
    for value in (credentials.username, credentials.password):
        if len(value) >= 4 and value in text:
            return True
        if value in re.split(r"\W+", text):
            return True
    return False


def _safe_text(text: str, credentials: PtzCredentials | None = None) -> bool:
    decoded = unquote(text)
    return (
        decoded.isprintable()
        and not any(c in decoded for c in ("@", "://", "=", "?", "#", "\\", "%"))
        and not _contains_login(decoded, credentials)
    )


def _service(
    value: str, host: str, *, secure: bool = False, credentials: PtzCredentials | None = None
) -> str:
    """Keep the camera's service port and path, pinned to the known peer."""
    try:
        url = _http_url(value)
        if secure and url.scheme != "https":
            return ""
        if _contains_login(url.path.removeprefix("/onvif/"), credentials):
            return ""
        return _at_host(url, host)
    except ValueError:
        return ""


def _interfaces() -> set[str]:
    from PySide6.QtNetwork import QAbstractSocket, QNetworkInterface

    flags = QNetworkInterface.InterfaceFlag
    needed = flags.IsUp | flags.IsRunning | flags.CanMulticast
    return {
        entry.ip().toString()
        for interface in QNetworkInterface.allInterfaces()
        if interface.flags() & needed == needed and not interface.flags() & flags.IsLoopBack
        for entry in interface.addressEntries()
        if entry.ip().protocol() == QAbstractSocket.NetworkLayerProtocol.IPv4Protocol
    }


def _matches(payload: bytes, sender: str, message_id: str) -> _Rows:
    body = _body(payload, message_id)
    if body is None:
        return []
    rows: _Rows = []
    for match in body.findall(".//{*}ProbeMatch"):
        endpoint = ""
        for value in match.findtext("{*}XAddrs", "").split():
            candidate = _service(value, sender)
            if candidate and urlsplit(value).hostname == sender:
                endpoint = candidate
                break
            endpoint = endpoint or candidate
        if not endpoint:
            continue
        scopes = {}
        for scope in match.findtext("{*}Scopes", "").split():
            if scope.startswith("onvif://www.onvif.org/"):
                key, _, raw = scope.removeprefix("onvif://www.onvif.org/").partition("/")
                label = unquote(raw).replace("_", " ").strip()
                if key in ("name", "hardware") and len(label) <= 120 and _safe_text(label):
                    scopes.setdefault(key, label)
        name, model = scopes.get("name", ""), scopes.get("hardware", "")
        if model.casefold() not in name.casefold():
            name = f"{name} {model}".strip()
        rows.append(dict(name=name[:120] or sender, endpoint=endpoint))
    return rows


async def _probe(host: str, cancel: PtzCancellation) -> _Rows:
    message_id = str(uuid4())
    payload = _PROBE.format(message_id).encode()
    loop = asyncio.get_running_loop()
    interfaces = {""} if host else _interfaces() or {"0.0.0.0"}
    found: dict[str, dict[str, str]] = {}
    replies = 0
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setblocking(False)
        sock.bind(("", 0))
        if not host:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
        for window in (1.0, 2.0):
            sent = False
            for interface in interfaces:
                cancel.raise_if_cancelled()
                try:
                    if interface:
                        sock.setsockopt(
                            socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(interface)
                        )
                    await loop.sock_sendto(sock, payload, (host or _WSD, 3702))
                    sent = True
                except OSError:
                    continue
            if not sent:
                if found:
                    break
                raise DiscoveryError("onvif_discovery_unavailable")
            try:
                async with asyncio.timeout(window):
                    while replies < 512:
                        cancel.raise_if_cancelled()
                        try:
                            data, source = await loop.sock_recvfrom(sock, 65535)
                        except ConnectionResetError:
                            # Windows can report ICMP port unreachable on receive.
                            break
                        replies += 1
                        peer = source[0]
                        if (host and peer != host) or not _local(IPv4Address(peer)):
                            continue
                        for row in _matches(data, peer, message_id):
                            found.setdefault(peer, row)
                        if host and found:
                            return list(found.values())
            except TimeoutError:
                continue
            if replies >= 512:
                break
    return [found[key] for key in sorted(found, key=IPv4Address)]


def _request(
    transport: OnvifTransport,
    endpoint: str,
    operation: ET.Element,
    cancel: PtzCancellation,
    timeout: float,
    credentials: PtzCredentials | None = None,
    offset: float = 0,
) -> OnvifHttpResponse:
    cancel.raise_if_cancelled()
    namespace, name = operation.tag[1:].split("}")
    try:
        response = transport.call(
            endpoint=endpoint,
            action=f"{namespace}/{name}",
            payload=soap_envelope(operation, credentials, clock_offset_seconds=offset),
            credentials=credentials,
            timeout_seconds=timeout,
            cancellation=cancel,
        )
    except OSError:
        raise DiscoveryError("onvif_unreachable") from None
    except PtzExecutionError as exc:
        if exc.error_code.startswith("ptz_tls"):
            raise DiscoveryError("onvif_tls_failed") from None
        if exc.error_code.startswith("ptz_onvif_response"):
            raise DiscoveryError("onvif_response_invalid") from None
        raise DiscoveryError("onvif_unreachable") from None
    cancel.raise_if_cancelled()
    return response


def search(target: str, cancel: PtzCancellation) -> _Rows:
    cancel.raise_if_cancelled()
    endpoint, host, probe = _device(target, search=True) if target.strip() else ("", "", True)
    if probe and ":" not in host:
        try:
            rows = asyncio.run(cancel.run(lambda: _probe(host, cancel), 5))
        except OSError:
            raise DiscoveryError("onvif_discovery_unavailable") from None
        if rows or not host:
            return rows

    # Some cameras disable WS-Discovery but answer the anonymous device clock request.
    candidates = [endpoint]
    if probe:
        candidates.extend(
            _at_host(urlsplit(f"http://camera:{port}/onvif/device_service"), host)
            for port in (8899, 2020, 8000, 8080)
        )
    transport = AiohttpOnvifTransport()
    clock = ET.Element(f"{{{_DEVICE}}}GetSystemDateAndTime")
    for address in candidates:
        try:
            reply = _request(transport, address, clock, cancel, 2)
        except DiscoveryError:
            if not probe:
                raise
            continue
        if _body(reply.body) is not None or (not probe and reply.status in (401, 403)):
            return [dict(name=host, endpoint=address)]
    return []


def _checked(response: OnvifHttpResponse) -> ET.Element:
    body = _body(response.body)
    fault = body.find("{*}Fault") if body is not None else None
    if response.status in (401, 403) or authentication_fault(fault):
        raise DiscoveryError("onvif_authentication_failed")
    if fault is not None:
        raise DiscoveryError("onvif_fault")
    if body is None or not 200 <= response.status < 300:
        raise DiscoveryError("onvif_response_invalid")
    return body


def _offset(clock: ET.Element) -> float:
    utc = clock.find(".//{*}UTCDateTime")
    if utc is None:
        return 0
    try:
        values = [
            int(utc.findtext(f"{{*}}{group}/{{*}}{key}", ""))
            for group, keys in (("Date", ("Year", "Month", "Day")), ("Time", ("Hour", "Minute", "Second")))
            for key in keys
        ]
        return (datetime(*values, tzinfo=UTC) - datetime.now(UTC)).total_seconds()
    except (ValueError, OverflowError):
        return 0


def _stream_request(token: str) -> ET.Element:
    request = ET.Element(f"{{{_MEDIA}}}GetStreamUri")
    setup = ET.SubElement(request, f"{{{_MEDIA}}}StreamSetup")
    ET.SubElement(setup, _SCHEMA + "Stream").text = "RTP-Unicast"
    transport = ET.SubElement(setup, _SCHEMA + "Transport")
    ET.SubElement(transport, _SCHEMA + "Protocol").text = "RTSP"
    ET.SubElement(request, f"{{{_MEDIA}}}ProfileToken").text = token
    return request


def _stream_uri(raw: str, host: str, credentials: PtzCredentials | None) -> str:
    try:
        validate_text(raw, 4096)
        # Strip camera-supplied userinfo before the URL parser can cache it.
        raw = re.sub(r"^(rtsps?://)[^/?#]*@", r"\1", raw, flags=re.I)
        url = urlsplit(raw)
        if (
            url.scheme not in ("rtsp", "rtsps")
            or not url.hostname
            or url.netloc.endswith(":")
            or url.port == 0
            or "#" in raw
            or "\\" in raw
            or any(c.isspace() for c in raw)
        ):
            return ""
        # Never delegate the future decoder login to another host.
        uri = _at_host(url, host)
        validate_text(uri, 2048)
        path = unquote(url.path)
        if not _safe_text(path, credentials) or "%" in path:
            return ""
        # Retain stream selectors, never opaque login or session parameters.
        if url.query:
            for parameter in url.query.split("&"):
                key, _, value = unquote(parameter).partition("=")
                if (
                    key.casefold()
                    not in {
                        "channel",
                        "channelid",
                        "subtype",
                        "type",
                        "stream",
                        "streamid",
                        "profile",
                        "trackid",
                        "unicast",
                        "multicast",
                        "transportmode",
                        "proto",
                        "video",
                        "audio",
                    }
                    or not re.fullmatch(r"[\w.-]*", value)
                    or _contains_login(value, credentials)
                ):
                    return ""
        return uri
    except ValueError:
        return ""


def streams(endpoint: str, username: str, password: str, cancel: PtzCancellation) -> _Rows:
    return _profiles(endpoint, username, password, cancel, controls_only=False)


def ptz_profiles(endpoint: str, username: str, password: str, cancel: PtzCancellation) -> _Rows:
    return _profiles(endpoint, username, password, cancel, controls_only=True)


def _profiles(
    endpoint: str, username: str, password: str, cancel: PtzCancellation, *, controls_only: bool
) -> _Rows:
    cancel.raise_if_cancelled()
    endpoint, host, _ = _device(endpoint, search=False)
    username = username.strip()
    try:
        login = PtzCredentials(username, password) if username or password else None
    except ValueError:
        raise DiscoveryError("onvif_authentication_failed") from None

    transport = AiohttpOnvifTransport()
    deadline = monotonic() + 30
    offset = 0.0

    def call(address: str, operation: ET.Element, *, anonymous: bool = False) -> ET.Element:
        timeout = min(8.0, deadline - monotonic())
        if timeout <= 0:
            raise DiscoveryError("onvif_unreachable")
        return _checked(
            _request(transport, address, operation, cancel, timeout, None if anonymous else login, offset)
        )

    # WS-Security timestamps must follow the camera clock when it is available.
    try:
        offset = _offset(call(endpoint, ET.Element(f"{{{_DEVICE}}}GetSystemDateAndTime"), anonymous=True))
    except DiscoveryError as exc:
        if exc.code in ("onvif_unreachable", "onvif_tls_failed"):
            raise

    request = ET.Element(f"{{{_DEVICE}}}GetCapabilities")
    ET.SubElement(request, f"{{{_DEVICE}}}Category").text = "All"
    capabilities = call(endpoint, request)

    def service(name: str) -> str:
        value = capabilities.findtext(f".//{{*}}{name}/{{*}}XAddr", "").strip()
        return _service(value, host, secure=endpoint.startswith("https:"), credentials=login)

    media, ptz = service("Media"), service("PTZ")
    if not media:
        raise DiscoveryError("onvif_media_service_missing")
    if controls_only and not ptz:
        raise DiscoveryError("onvif_ptz_missing")
    profiles = call(media, ET.Element(f"{{{_MEDIA}}}GetProfiles"))
    rows: _Rows = []
    seen: set[str] = set()
    for profile in profiles.iterfind(".//{*}Profiles"):
        control = ptz if profile.find("{*}PTZConfiguration") is not None else ""
        if controls_only and not control:
            continue
        token = profile.get("token", "").strip()
        if not token or len(token) > 512 or token in seen or not _safe_text(token, login):
            continue
        if len(seen) >= 32:
            break
        seen.add(token)
        name = profile.findtext("{*}Name", "").strip()
        row = dict(
            name=name if name and len(name) <= 120 and _safe_text(name, login) else token,
            endpoint=control,
            profileToken=token,
        )
        if not controls_only:
            try:
                response = call(media, _stream_request(token))
            except DiscoveryError as exc:
                if exc.code in ("onvif_fault", "onvif_response_invalid"):
                    continue
                raise
            uri = _stream_uri(response.findtext(".//{*}Uri", "").strip(), host, login)
            if not uri:
                continue
            row["uri"] = uri
        rows.append(row)
    if not rows:
        raise DiscoveryError("onvif_ptz_missing" if controls_only else "onvif_profiles_missing")
    return rows
