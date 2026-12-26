"""Hub discovery, tunnel supervision and credential isolation."""

import hashlib
import json
import logging
import secrets
import sys
import threading
from pathlib import Path

import pytest

from solin.core.hub import binaries, hub_access
from solin.core.hub.hub_access import CERT_OVERRIDE, DEFAULT_SERVER, development_ca
from solin.core.hub.processes import ProcessState
from solin.core.hub.settings import SERVER_OVERRIDE, HubServer, clean_server, resolve_hub
from solin.core.hub.tunnel import HubTunnel, TunnelState, tunnel_command


def test_the_server_is_fixed_but_development_can_override_it(monkeypatch):
    monkeypatch.delenv(SERVER_OVERRIDE, raising=False)
    monkeypatch.delenv(hub_access.KEY_ENV, raising=False)
    assert resolve_hub() is None
    monkeypatch.setenv(hub_access.KEY_ENV, "dev-key")
    assert resolve_hub() == HubServer("meet.solin.run")
    monkeypatch.setenv(SERVER_OVERRIDE, " https://Hub.Local:8443/ ")
    assert resolve_hub() == HubServer("hub.local:8443")
    monkeypatch.setenv(SERVER_OVERRIDE, "")
    assert resolve_hub() is None
    monkeypatch.setenv(SERVER_OVERRIDE, "not a server")
    assert resolve_hub() is None
    assert clean_server("meet.solin.run/k7m4p2") == "meet.solin.run"


def test_packaged_hub_ignores_development_configuration(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv(SERVER_OVERRIDE, "other.example.test")
    monkeypatch.setenv(hub_access.KEY_ENV, "ignored")
    assert resolve_hub() is None
    monkeypatch.setattr(hub_access, "_DATA", b"test")
    assert resolve_hub() == HubServer(DEFAULT_SERVER)


def test_bridge_discovery_is_independent_of_galene(monkeypatch, tmp_path):
    monkeypatch.setenv("SOLIN_RUNTIME", str(tmp_path))
    other = tmp_path / "other"
    monkeypatch.setenv("SOLIN_GALENE_BRIDGE", str(other))
    assert binaries.find_bridge() is None
    bundled = tmp_path / "room" / binaries.executable_name(binaries.Helper.BRIDGE)
    bundled.parent.mkdir()
    bundled.touch(mode=0o755)
    assert binaries.find_bridge() == bundled
    other.touch(mode=0o755)
    assert binaries.find_bridge() == other


@pytest.mark.parametrize("code", ["k7m4p2", "0123456789abcdef" * 2])
def test_the_tunnel_runs_the_bridge_toward_the_hubs_web_address(code):
    command = tunnel_command(Path("/bin/bridge"), HubServer("meet.example.test:8443"), code, 8780)
    assert command == [
        Path("/bin/bridge"),
        "tunnel",
        "--url",
        "wss://meet.example.test:8443/api/tunnel",
        "--code",
        code,
        "--target",
        "127.0.0.1:8780",
    ]
    assert tunnel_command(Path("b"), HubServer(DEFAULT_SERVER), "k7m4p2", 1, Path("/ca.pem"))[-2:] == [
        "--ca-file",
        Path("/ca.pem"),
    ]


def test_a_development_hub_may_name_its_certificate_authority(monkeypatch, tmp_path):
    monkeypatch.delenv(CERT_OVERRIDE, raising=False)
    assert development_ca() is None
    monkeypatch.setenv(CERT_OVERRIDE, str(tmp_path / "missing.pem"))
    assert development_ca() is None
    pem = tmp_path / "hub.pem"
    pem.write_text("PEM", encoding="utf-8")
    monkeypatch.setenv(CERT_OVERRIDE, str(pem))
    assert development_ca() == pem


def test_packaged_tunnel_uses_only_the_bundled_bridge(monkeypatch, tmp_path):
    helper = binaries.Helper.BRIDGE
    executable = tmp_path / "Solin"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(executable))
    monkeypatch.setenv("SOLIN_GALENE_BRIDGE", str(tmp_path / "other"))
    assert binaries.candidates(helper) == [tmp_path / "runtime" / "room" / binaries.executable_name(helper)]


def test_tunnel_credentials_are_private_on_launch_and_restart(monkeypatch, caplog):
    key, secret = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    monkeypatch.setenv(hub_access.KEY_ENV, key)
    monkeypatch.setenv("SOLIN_TUNNEL_SECRET", "inherited")
    caplog.set_level(logging.DEBUG, logger="solin.core.hub")
    # Deliberately echo private data on both streams, then exit to exercise a second launch.
    probe = """
import hashlib, json, os, sys
if "SOLIN_HUB_API_KEY" in os.environ or "SOLIN_TUNNEL_SECRET" in os.environ:
    result = "inherited"
else:
    data = json.load(sys.stdin)
    print(data["apiKey"], file=sys.stderr)
    print(json.dumps({"event":"state", "state":"refused", "detail": data["secret"]}))
    def digest(value):
        return hashlib.sha256(value.encode()).hexdigest()
    result = [digest(data["apiKey"]), digest(data["secret"]), data["userAgent"]]
print(json.dumps({"event":"state", "state":"online", "detail": json.dumps(result)}))
"""
    messages = []
    done = threading.Event()

    def observe(state, detail):
        if state == TunnelState.ONLINE:
            messages.append(json.loads(detail))
            if len(messages) == 2:
                done.set()

    monkeypatch.setattr("solin.core.hub.tunnel.tunnel_command", lambda *args: [sys.executable, "-c", probe])
    tunnel = HubTunnel(
        Path("bridge"),
        HubServer(DEFAULT_SERVER),
        code="k7m4p2",
        secret=secret,
        local_port=8780,
        on_state=observe,
    )
    try:
        tunnel.start()
        assert done.wait(8)
    finally:
        tunnel.stop()
    assert (
        messages
        == [
            [
                hashlib.sha256(key.encode()).hexdigest(),
                hashlib.sha256(secret.encode()).hexdigest(),
                hub_access.USER_AGENT,
            ]
        ]
        * 2
    )
    assert key not in caplog.text and secret not in caplog.text


def test_the_tunnel_state_follows_the_bridge():
    seen = []
    tunnel = HubTunnel(
        Path("bridge"),
        HubServer(DEFAULT_SERVER),
        code="k7m4p2",
        secret="s",
        local_port=8780,
        on_state=lambda state, detail: seen.append((state, detail)),
    )
    tunnel._on_line("solin-galene-bridge: 2026/12/11 tunnel: connecting")  # a log line: ignored
    tunnel._on_line('{"event": "state", "state": "online", "detail": ""}')
    tunnel._on_line(
        '{"event": "state", "state": "connecting", "detail": "the connection to the hub dropped"}'
    )
    tunnel._on_line('{"event": "state", "state": "refused", "detail": "its daily limit"}')
    # Retrying after a refusal does not hide it; only the hub accepting the tunnel does.
    tunnel._on_line('{"event": "state", "state": "connecting", "detail": ""}')
    assert tunnel.state is TunnelState.REFUSED
    tunnel._on_line('{"event": "state", "state": "online", "detail": ""}')
    tunnel._on_process(ProcessState.FAILED, "exited 1")
    assert seen == [
        (TunnelState.ONLINE, ""),
        (TunnelState.CONNECTING, "the connection to the hub dropped"),
        (TunnelState.REFUSED, "its daily limit"),
        (TunnelState.ONLINE, ""),
        (TunnelState.FAILED, "exited 1"),
    ]
