"""The hall's tunnel to the hub: ``solin-galene-bridge tunnel``, supervised.

The hall dials *out* to the hub (so it works behind CGNAT and firewalls that only allow web
traffic): a WebSocket to ``wss://<hub-domain>/api/tunnel`` on port 443, authenticated by the
app key, meeting code and its secret. The hub serves the meeting web server through it at
``https://<hub-domain>/<code>`` (:mod:`.hub_client`; the hub's end is ``relay/`` in the
solin-hub repository, https://github.com/Solin-Software/solin-hub).

The hub is verified like any website (its HTTPS certificate, from the system's trusted
authorities). A development hub with its own authority (``SOLIN_MEETING_SERVER``) names that
authority's certificate in ``SOLIN_MEETING_SERVER_CERT``.

"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from enum import StrEnum
from pathlib import Path

from .hub_access import USER_AGENT, api_key, development_ca, has_api_key
from .processes import ProcessState, SupervisedProcess
from .settings import HubServer

log = logging.getLogger(__name__)


class TunnelState(StrEnum):
    OFF = "off"
    CONNECTING = "connecting"
    ONLINE = "online"
    REFUSED = "refused"
    FAILED = "failed"


def tunnel_url(hub: HubServer) -> str:
    return f"wss://{hub.domain}/api/tunnel"


def tunnel_command(binary: Path, hub: HubServer, code: str, local_port: int, ca_file: Path | None = None) -> list:
    command: list = [binary, "tunnel", "--url", tunnel_url(hub), "--code", code, "--target", f"127.0.0.1:{int(local_port)}"]
    if ca_file is not None:
        command += ["--ca-file", ca_file]
    return command


class HubTunnel:
    def __init__(
        self,
        binary: Path,
        hub: HubServer,
        *,
        code: str,
        secret: str,
        local_port: int,
        on_state: Callable[[TunnelState, str], None] | None = None,
    ) -> None:
        self._binary = binary
        self._hub = hub
        self._code = code
        self._secret = secret
        self._local_port = local_port
        self._on_state = on_state
        self._process: SupervisedProcess | None = None
        self.state = TunnelState.OFF
        self.detail = ""

    def _set(self, state: TunnelState, detail: str = "") -> None:
        if state is self.state and detail == self.detail:
            return
        self.state, self.detail = state, detail
        if self._on_state is not None:
            self._on_state(state, detail)

    def _on_line(self, line: str) -> None:
        """The bridge's status lines: {"event": "state", "state": ..., "detail": ...}."""

        try:
            event = json.loads(line)
        except ValueError:
            return
        if not isinstance(event, dict) or event.get("event") != "state":
            return
        detail = str(event.get("detail") or "")
        state = {"online": TunnelState.ONLINE, "refused": TunnelState.REFUSED}.get(str(event.get("state")),
                                                                                   TunnelState.CONNECTING)
        if state is TunnelState.REFUSED:
            log.warning("hub tunnel refused: %s", detail)
        elif detail:
            log.info("hub tunnel: %s", detail)
        # While reconnecting, a refusal stays shown until the hub accepts the tunnel again.
        if state is TunnelState.CONNECTING and self.state is TunnelState.REFUSED:
            return
        self._set(state, detail)

    def _on_process(self, state: ProcessState, detail: str) -> None:
        if state in (ProcessState.RESTARTING, ProcessState.STARTING):
            self._set(TunnelState.CONNECTING, detail)
        elif state is ProcessState.FAILED:
            self._set(TunnelState.FAILED, detail)

    def _startup_input(self) -> bytes:
        return json.dumps({"apiKey": api_key(self._hub.domain), "secret": self._secret,
                           "userAgent": USER_AGENT}).encode("utf-8")

    def start(self) -> None:
        self._set(TunnelState.CONNECTING)
        if not has_api_key(self._hub.domain):
            self._set(TunnelState.FAILED, "No meeting server key configured")
            return
        command = tunnel_command(self._binary, self._hub, self._code, self._local_port, development_ca())
        self._process = SupervisedProcess(
            "tunnel", command, max_restarts=1000, startup_input=self._startup_input,
            on_state=self._on_process, on_line=self._on_line,
        )
        self._process.start(wait=False)

    def stop(self) -> None:
        process, self._process = self._process, None
        if process is not None:
            process.stop()
        self._set(TunnelState.OFF)
