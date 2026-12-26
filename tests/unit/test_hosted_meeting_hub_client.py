"""Meeting code registration, sync and TURN over the shared Hub transport."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from solin.core.hosted_meeting.galene_config import GaleneLayout, TurnServer
from solin.core.hosted_meeting.hub_client import CodeState, HubClient, owner_of
from solin.core.hosted_meeting.links import LinksState
from solin.core.hub import hub_access
from solin.core.hub.http import HubError, HubTransport
from solin.core.hub.settings import HubServer
from solin.features.meetings.model import Meeting, Schedule

TZ = timezone(timedelta(hours=-3))
NOW = datetime(2026, 11, 16, 12, 0, tzinfo=TZ)
SCHEDULE = Schedule(midweek=Meeting(3, "19:30"), weekend=Meeting(0, "09:00"))


class _Server(BaseHTTPRequestHandler):
    """A stand-in for the meeting server's API: answers are set per path."""

    answers: dict[str, tuple[int, dict | bytes]] = {}
    received: list = []

    def _answer(self) -> None:
        if (
            self.headers.get("Authorization") != "Bearer dev-key"
            or self.headers.get("User-Agent") != hub_access.USER_AGENT
        ):
            self.send_error(403)
            return
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length)) if length else None
        type(self).received.append((self.command, self.path, body))
        status, data = type(self).answers.get(self.path, (404, {"error": "not found"}))
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_GET = do_POST = _answer

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setenv(hub_access.KEY_ENV, "dev-key")
    _Server.answers, _Server.received = {}, []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Server)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    # The real server is HTTPS; point the client at this plain-HTTP stand-in.
    monkeypatch.setattr(HubServer, "public_origin", property(lambda self: f"http://127.0.0.1:{port}"))
    yield HubServer("meet.example.test")
    server.shutdown()
    server.server_close()


@pytest.fixture
def client(server):
    return HubClient(server, timeout=3)


def test_transport_handles_empty_success_and_preserves_http_status(server, caplog):
    transport = HubTransport(server, timeout=3)
    path = "/api/test"
    _Server.answers[path] = (204, b"")
    assert transport.post(path, {"value": "test"}) == {}
    assert _Server.received == [("POST", path, {"value": "test"})]
    for status, data in [(409, {"error": "private refusal"}), (409, b"not JSON"), (307, b""), (200, b"{")]:
        _Server.answers[path] = (status, data)
        with pytest.raises(HubError) as failure:
            transport.post(path, {})
        assert failure.value.status == status
    assert "private refusal" not in caplog.text


def test_create_code_sends_only_the_secrets_hash(client):
    _Server.answers["/api/codes"] = (201, {"code": "k7m4p2"})
    assert (
        client.create_code("my-secret", "2026-11-18T19:30:00-03:00", title="Central", kind="midweek")
        == "k7m4p2"
    )
    method, path, body = _Server.received[0]
    assert (method, path) == ("POST", "/api/codes")
    assert body == {
        "owner": owner_of("my-secret"),
        "startsAt": "2026-11-18T19:30:00-03:00",
        "title": "Central",
        "kind": "midweek",
    }
    assert "my-secret" not in json.dumps(body)


def test_sync_access_denial_never_retires_codes(client):
    for status in (403, 429, 307):
        _Server.answers["/api/codes/sync"] = (status, {"rejected": ["k7m4p2"]})
        with pytest.raises(HubError):
            client.sync_codes([CodeState("k7m4p2", "secret", "", True)])


def test_sync_codes_and_rejections(client):
    _Server.answers["/api/codes/sync"] = (200, {"rejected": ["b2c3d4"]})
    states = [
        CodeState("k7m4p2", "s1", "2026-11-18T19:30:00-03:00", True, title="Central", kind="weekend"),
        CodeState("b2c3d4", "s2", "", False),
    ]
    assert client.sync_codes(states) == {"b2c3d4"}
    assert _Server.received[0][2] == {
        "codes": [
            {
                "code": "k7m4p2",
                "secret": "s1",
                "startsAt": "2026-11-18T19:30:00-03:00",
                "active": True,
                "title": "Central",
                "kind": "weekend",
            },
            {"code": "b2c3d4", "secret": "s2", "startsAt": "", "active": False, "title": "", "kind": ""},
        ]
    }


def test_turn(client):
    _Server.answers["/api/turn"] = (
        200,
        {
            "urls": ["turn:meet.example.test:3478?transport=udp"],
            "username": "1800000000:k7m4p2",
            "credential": "c",
            "ttl": 43200,
        },
    )
    turn = client.turn_credentials("k7m4p2", "s1")
    assert turn is not None and turn.username == "1800000000:k7m4p2"
    assert _Server.received[-1][2] == {"code": "k7m4p2", "secret": "s1"}
    _Server.answers["/api/turn"] = (404, {"error": "this hub has no TURN relay"})
    assert client.turn_credentials("k7m4p2", "s1") is None
    _Server.answers["/api/turn"] = (403, {"error": "upstream answered 404"})
    with pytest.raises(HubError) as failure:
        client.turn_credentials("k7m4p2", "s1")
    assert failure.value.status == 403


def test_errors_are_readable(client, monkeypatch):
    _Server.answers["/api/codes"] = (429, {"error": "too many new codes from this address; try again later"})
    with pytest.raises(HubError, match="429: too many new codes"):
        client.create_code("s")
    monkeypatch.setattr(HubServer, "public_origin", property(lambda self: "http://127.0.0.1:9"))
    with pytest.raises(HubError, match="cannot be reached") as failure:
        client.create_code("s")
    assert failure.value.status is None


def test_issued_codes_keep_their_secret_and_passwords():
    state = LinksState().with_permanent().top_up(SCHEDULE, NOW, with_links=True)
    assert state.permanent is not None and not state.issued(state.permanent.code)
    local = state.meetings[1].code
    issued = state.issue(local, "q2q2q2", "secret-1")
    assert issued.meetings[1].code == "q2q2q2" and issued.meetings[1].password == state.meetings[1].password
    assert issued.issued("q2q2q2") and not issued.issued(local)
    assert LinksState.from_json(issued.to_json()).secrets == {"q2q2q2": "secret-1"}
    assert not issued.forget_secrets({"q2q2q2"}).issued("q2q2q2")
    # A code that is gone (and not retired) loses its secret on the next top-up.
    gone = issued.remove_meeting(issued.meetings[1].id, NOW)
    assert gone.issued("q2q2q2")  # retired: the server must hear it is no longer valid
    later = gone.top_up(SCHEDULE, NOW + timedelta(days=500), with_links=True)
    assert not later.issued("q2q2q2")


def test_turn_credentials_from_the_server_are_handed_out_as_they_are(tmp_path):
    layout = GaleneLayout(tmp_path)
    layout.write_ice_servers(
        TurnServer(
            urls=("turn:h:3478?transport=udp",), secret="cred", username="1800:k7m4p2", credential_type=""
        )
    )
    servers = json.loads((tmp_path / "data" / "ice-servers.json").read_text())
    assert servers[-1] == {
        "urls": ["turn:h:3478?transport=udp"],
        "username": "1800:k7m4p2",
        "credential": "cred",
    }
