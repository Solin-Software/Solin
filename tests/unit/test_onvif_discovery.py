"""WS-Discovery and camera queries with simulated datagrams and SOAP exchanges only."""

import asyncio
from unittest.mock import AsyncMock, Mock, patch
from xml.etree import ElementTree as ET

import pytest

from solin.core.cameras import onvif_discovery as discovery
from solin.core.cameras.ptz.engine import PtzCancellation, PtzCancelledError, PtzExecutionError
from solin.core.cameras.ptz.onvif import OnvifHttpResponse

_HOST = "192.168.4.10"
_DEVICE = f"http://{_HOST}/onvif/device_service"


def _soap(body: str, status: int = 200) -> OnvifHttpResponse:
    return OnvifHttpResponse(status, f'<Envelope xmlns="urn:soap"><Body>{body}</Body></Envelope>'.encode())


_CAPS = _soap("""
    <Capabilities>
      <Media><XAddr>http://other:8080/media</XAddr></Media>
      <PTZ><XAddr>http://other/ptz</XAddr></PTZ>
    </Capabilities>
""")
_PROFILE = _soap('<Profiles token="main"><PTZConfiguration/></Profiles>')


@pytest.fixture(autouse=True)
def transport(monkeypatch):
    client = Mock()
    monkeypatch.setattr(discovery, "AiohttpOnvifTransport", lambda: client)
    monkeypatch.setattr(discovery, "_interfaces", lambda: {"192.168.4.1", "192.168.5.1"})
    monkeypatch.setattr(discovery, "_probe", AsyncMock(return_value=[]))
    monkeypatch.setattr(discovery.socket, "gethostbyname", Mock(side_effect=AssertionError("unexpected DNS")))
    return client.call


_REAL_PROBE = discovery._probe


def test_multicast_selects_safe_replies_and_retries_on_each_interface(monkeypatch):
    sent = []
    match = _soap("""
        <ProbeMatches><ProbeMatch>
          <Scopes>onvif://www.onvif.org/name/Hall_Cam onvif://www.onvif.org/hardware/Model</Scopes>
          <XAddrs>http://secret:login@other/one http://other:81/device http://192.168.4.10/device</XAddrs>
        </ProbeMatch></ProbeMatches>
    """).body
    replies = [
        (match, (_HOST, 3702)),
        (match, (_HOST, 3702)),
        (match, ("192.168.4.2", 3702)),
        (match, ("8.8.8.8", 3702)),
        (b"<invalid", ("192.168.4.3", 3702)),
        (
            match.replace(b"<Body>", b"<Header><RelatesTo>uuid:old</RelatesTo></Header><Body>"),
            ("192.168.4.4", 3702),
        ),
        TimeoutError(),
        TimeoutError(),
    ]

    async def simulate(host, cancel):
        loop = asyncio.get_running_loop()

        async def send(sock, data, address):
            sent.append((data, address))

        with (
            patch.object(discovery.socket, "socket") as sock,
            patch.object(loop, "sock_sendto", send),
            patch.object(loop, "sock_recvfrom", AsyncMock(side_effect=replies)),
        ):
            rows = await _REAL_PROBE(host, cancel)
            assert sock.return_value.__exit__.called
            return rows

    monkeypatch.setattr(discovery, "_probe", simulate)
    assert discovery.search("", PtzCancellation()) == [
        dict(name="Hall Cam Model", endpoint="http://192.168.4.2:81/device"),
        dict(name="Hall Cam Model", endpoint=f"http://{_HOST}/device"),
    ]
    assert len(sent) == 4 and {address for _, address in sent} == {("239.255.255.250", 3702)}
    assert ET.fromstring(sent[0][0]).findtext(".//{*}Types") == "dn:NetworkVideoTransmitter"


@pytest.mark.parametrize(
    "target",
    [
        "192.168.1.0/24",
        "192.168.1.1-99",
        "192.168.1.1-192.168.1.2",
        "10.0.0.1,10.0.0.2",
        "http://login:private@192.168.1.10/cam",
        "https://192.168.1.10/secret=private",
        "http://192.168.1.10?auth=private",
        "rtsp://192.168.1.10",
        "8.8.8.8",
        "127.0.0.1",
        "224.0.0.1",
        "0.0.0.1",
        "192.168.1.10:0",
        "1.1.1.1:99999",
        "http://[broken",
    ],
)
def test_only_single_local_targets_without_login_are_accepted(target, transport):
    with pytest.raises(discovery.DiscoveryError, match="onvif_search_target_invalid"):
        discovery.search(target, PtzCancellation())
    transport.assert_not_called()


def test_single_host_fallback_is_anonymous_and_pinned(monkeypatch, transport):
    monkeypatch.setattr(discovery.socket, "gethostbyname", lambda _: _HOST)
    probe = AsyncMock(return_value=[])
    monkeypatch.setattr(discovery, "_probe", probe)
    transport.side_effect = [TimeoutError(), _soap("<Fault/>", 401)]
    cancel = PtzCancellation()
    assert discovery.search("hall-camera.local", cancel) == [
        dict(name=_HOST, endpoint=f"http://{_HOST}:8899/onvif/device_service")
    ]
    probe.assert_awaited_once_with(_HOST, cancel)
    for call in transport.call_args_list:
        assert call.kwargs["credentials"] is None
        assert call.kwargs["action"].endswith("/GetSystemDateAndTime")


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        (f"{_HOST}:8080", f"http://{_HOST}:8080/onvif/device_service"),
        (f"https://{_HOST}/device", f"https://{_HOST}/device"),
    ],
)
def test_explicit_address_queries_only_that_service(target, expected, transport):
    transport.return_value = _soap("<GetSystemDateAndTimeResponse/>")
    assert discovery.search(target, PtzCancellation()) == [dict(name=_HOST, endpoint=expected)]
    assert transport.call_count == 1


@pytest.mark.parametrize(
    ("uri", "host"),
    [
        ("rtsp://user:private@hall.local:554/live?channel=1", "hall.local"),
        ("rtsps://[fd00::2]:7441/main", "fd00::2"),
        ("rtsp://[broken", ""),
        ("rtsp://camera:invalid/live", ""),
        ("rtsp:///live", ""),
        ("https://other/device", ""),
    ],
)
def test_control_target_suggests_only_the_stream_host_without_io(uri, host, transport):
    assert discovery.stream_host(uri) == host
    transport.assert_not_called()


def test_control_profiles_need_no_stream_uri_and_keep_only_safe_ptz_choices(transport):
    transport.side_effect = [
        _soap(""),
        _CAPS,
        _soap("""
            <Profiles token="fixed"/>
            <Profiles token="wide"><Name>Wide shot</Name><PTZConfiguration/></Profiles>
            <Profiles token="wide"><PTZConfiguration/></Profiles>
            <Profiles token="private"><PTZConfiguration/></Profiles>
            <Profiles token="close"><Name>operator:private</Name><PTZConfiguration/></Profiles>
        """),
    ]
    assert discovery.ptz_profiles(_DEVICE, "operator", "private", PtzCancellation()) == [
        dict(name="Wide shot", endpoint=f"http://{_HOST}/ptz", profileToken="wide"),
        dict(name="close", endpoint=f"http://{_HOST}/ptz", profileToken="close"),
    ]
    calls = [call.kwargs for call in transport.call_args_list]
    assert [call["action"].split("/")[-1] for call in calls] == [
        "GetSystemDateAndTime",
        "GetCapabilities",
        "GetProfiles",
    ]
    assert calls[-1]["endpoint"] == f"http://{_HOST}:8080/media"


@pytest.mark.parametrize(
    "replies",
    [
        [_soap("<Media><XAddr>http://camera/media</XAddr></Media>")],
        [_CAPS, _soap('<Profiles token="fixed"/>')],
    ],
)
def test_control_query_rejects_missing_service_or_no_movable_profiles(replies, transport):
    transport.side_effect = [_soap(""), *replies]
    with pytest.raises(discovery.DiscoveryError, match="onvif_ptz_missing"):
        discovery.ptz_profiles(_DEVICE, "", "", PtzCancellation())


def test_streams_use_clock_digest_and_pin_services_and_streams_to_selected_device(transport):
    transport.side_effect = [
        _soap("""<UTCDateTime><Date><Year>2022</Year><Month>4</Month><Day>8</Day></Date>
            <Time><Hour>9</Hour><Minute>30</Minute><Second>15</Second></Time></UTCDateTime>"""),
        _CAPS,
        _soap("""<Profiles token="main"><Name>Hall</Name><PTZConfiguration/></Profiles>
                <Profiles token="main"/><Profiles token="metadata"/><Profiles token="sub"/>"""),
        _soap("<Uri>rtsp://embedded:private@other:554/live?channel=1&stream=0</Uri>"),
        _soap("<Fault/>", 500),
        _soap("<Uri>rtsps://other/sub</Uri>"),
    ]
    rows = discovery.streams(_DEVICE, "operator", "sensitive", PtzCancellation())
    assert rows == [
        dict(
            name="Hall",
            endpoint=f"http://{_HOST}/ptz",
            profileToken="main",
            uri=f"rtsp://{_HOST}:554/live?channel=1&stream=0",
        ),
        dict(name="sub", endpoint="", profileToken="sub", uri=f"rtsps://{_HOST}/sub"),
    ]
    calls = [call.kwargs for call in transport.call_args_list]
    assert calls[0]["credentials"] is None and b"UsernameToken" not in calls[0]["payload"]
    assert [call["endpoint"] for call in calls] == [_DEVICE] * 2 + [f"http://{_HOST}:8080/media"] * 4
    assert all(b"sensitive" not in call["payload"] for call in calls)
    assert ET.fromstring(calls[1]["payload"]).findtext(".//{*}Created", "").startswith("2022-04-08T09:30:")
    assert ET.fromstring(calls[-1]["payload"]).findtext(".//{*}ProfileToken") == "sub"


@pytest.mark.parametrize(
    "value",
    [
        "rtsp://cam/?%70assword=private",
        "rtsp://cam/user=admin_password=private",
        "rtsp://cam/?api-key=private",
        "rtsp://cam/?key=private",
        "rtsp://cam/?session=private",
        "rtsp://cam/%2570assword=private",
        "rtsp://cam/live#private",
        "http://cam/live",
        "rtsp://[broken",
        "rtsp://cam:0/",
    ],
)
def test_unsafe_streams_never_reach_results(value, transport):
    transport.side_effect = [_soap("", 401), _CAPS, _PROFILE, _soap(f"<Uri>{value}</Uri>")]
    with pytest.raises(discovery.DiscoveryError, match="onvif_profiles_missing"):
        discovery.streams(_DEVICE, "", "", PtzCancellation())


@pytest.mark.parametrize(
    "service",
    [
        "http://user:private@cam/device",
        "https://cam/device?token=private",
        "https://cam/username=private",
        "https://cam/password%3Dprivate",
    ],
)
def test_unsafe_device_and_service_addresses_never_receive_requests(service, transport):
    with pytest.raises(discovery.DiscoveryError, match="onvif_address_invalid"):
        discovery.streams(service, "operator", "private", PtzCancellation())
    transport.assert_not_called()
    transport.side_effect = [_soap(""), _soap(f"<Media><XAddr>{service}</XAddr></Media>")]
    with pytest.raises(discovery.DiscoveryError, match="onvif_media_service_missing"):
        discovery.streams(_DEVICE, "operator", "private", PtzCancellation())
    assert transport.call_count == 2


@pytest.mark.parametrize(
    ("reply", "error"),
    [
        (TimeoutError(), "onvif_unreachable"),
        (PtzExecutionError("ptz_tls_failed"), "onvif_tls_failed"),
        (_soap("", 403), "onvif_authentication_failed"),
        (_soap("<Fault>ter:NotAuthorized</Fault>", 500), "onvif_authentication_failed"),
        (_soap("<Fault>private</Fault>"), "onvif_fault"),
        (
            OnvifHttpResponse(200, b"<!DOCTYPE Envelope><Envelope><Body/></Envelope>"),
            "onvif_response_invalid",
        ),
    ],
)
def test_failures_have_stable_codes(reply, error, transport):
    transport.side_effect = [_soap(""), reply]
    with pytest.raises(discovery.DiscoveryError, match=error):
        discovery.streams(_DEVICE, "operator", "private", PtzCancellation())


def test_cancellation_during_clock_prevents_authenticated_calls(transport):
    cancel = PtzCancellation()

    def clock(**kwargs):
        cancel.cancel()
        return _soap("")

    transport.side_effect = clock
    with pytest.raises(PtzCancelledError):
        discovery.streams(_DEVICE, "operator", "private", cancel)
    assert transport.call_count == 1


def test_authenticated_device_with_anonymous_clock_denied_and_no_ptz(transport):
    transport.side_effect = [
        OnvifHttpResponse(401, b""),
        OnvifHttpResponse(401, b""),
        _soap("<Media><XAddr>http://camera/onvif/media</XAddr></Media>"),
        _soap('<Profiles token="main"><Name>operator:private</Name><PTZConfiguration/></Profiles>'),
        _soap("<Uri>rtsp://camera/live</Uri>"),
    ]
    cancel = PtzCancellation()
    (device,) = discovery.search(_DEVICE, cancel)
    assert discovery.streams(device["endpoint"], "onvif", "private", cancel) == [
        dict(name="main", endpoint="", profileToken="main", uri=f"rtsp://{_HOST}/live")
    ]


def test_https_never_downgrades_for_media_or_ptz(transport):
    transport.side_effect = [_soap(""), _CAPS]
    with pytest.raises(discovery.DiscoveryError, match="onvif_media_service_missing"):
        discovery.streams(f"https://{_HOST}/device", "operator", "private", PtzCancellation())
    assert all(call.kwargs["endpoint"].startswith("https://") for call in transport.call_args_list)


def test_public_hostname_answer_is_rejected_before_device_io(monkeypatch, transport):
    monkeypatch.setattr(discovery.socket, "gethostbyname", lambda _: "8.8.8.8")
    with pytest.raises(discovery.DiscoveryError, match="onvif_address_invalid"):
        discovery.streams("https://hall.local/device", "operator", "private", PtzCancellation())
    transport.assert_not_called()
