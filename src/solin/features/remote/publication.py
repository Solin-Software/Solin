"""Publish one remote-control listener through the Hub, on the host's serial worker."""

from collections.abc import Callable
from threading import Event

from solin.core.hub.binaries import find_bridge
from solin.core.hub.http import HubError, HubTransport
from solin.core.hub.hub_access import has_api_key
from solin.core.hub.settings import clean_server, resolve_hub
from solin.core.hub.tunnel import HubTunnel, TunnelState
from solin.core.remote_control.server import RemoteControlServer
from solin.core.remote_control.transport import InternetBinding
from solin.core.remote_control.urls import RemoteProfileRoutes

from ..profiles.remote_links import Link, RemoteLinks


def reserve(links: RemoteLinks, client: HubTransport, *, rotate: bool = False) -> tuple[Link, str]:
    """Persist intent before contacting the Hub so interrupted requests are safe to repeat."""
    hub = client.server.domain
    link = links.acquire(hub, rotate=rotate)
    if link.retiring:
        receipt = client.post("/api/remote/revoke", {"code": link.code, "secret": link.secret})
        if not isinstance(receipt, dict) or receipt.get("ok") is not True:
            raise HubError("The Hub did not confirm revocation")
        link = links.replace(hub, link)
    for _ in range(3):
        try:
            response = client.post("/api/remote/register", {"code": link.code, "secret": link.secret})
        except HubError as error:
            if error.status != 409:
                raise
            # A collision (or a restored backup of a retired address) must never
            # take over an existing registration.
            link = links.replace(hub, link)
            continue
        domain = response.get("remoteDomain") if isinstance(response, dict) else None
        if not isinstance(domain, str) or not domain or clean_server(domain) != domain or len(domain) > 220:
            raise HubError("Invalid remote domain")
        return link, f"https://{link.code}.{domain}"
    raise HubError("Could not reserve a unique remote address", status=409)


class Publication:
    """Own exactly one bridge. Stop forwarding before releasing its loopback port."""

    def __init__(self, links: RemoteLinks, notify: Callable[[str], None]):
        self._links = links
        self._notify = notify
        self._tunnel: HubTunnel | None = None
        self.cancelled = Event()

    def start(
        self, server: RemoteControlServer, routes: RemoteProfileRoutes, *, rotate: bool
    ) -> InternetBinding | None:
        hub = resolve_hub()
        binary = find_bridge()
        if not hub or not has_api_key(hub.domain) or not binary:
            self._notify("unavailable")
            return None
        try:
            link, origin = reserve(self._links, HubTransport(hub, timeout=5), rotate=rotate)
        except HubError as error:
            self._notify("refused" if error.status in (401, 403, 409, 429) else "failed")
            return None
        if self.cancelled.is_set():
            return None
        binding = InternetBinding(origin, routes)
        server.start(binding)
        try:
            if self.cancelled.is_set():
                return None
            self._tunnel = HubTunnel(
                binary, hub, code=link.code, secret=link.secret, local_port=server.port, on_state=self._state
            )
            self._tunnel.start()
        except Exception:
            self.stop()
            server.stop()
            raise
        return binding

    def _state(self, state: TunnelState, _detail: str) -> None:
        if not self.cancelled.is_set():
            self._notify(state.value)

    def stop(self) -> None:
        self.cancelled.set()
        if self._tunnel:
            self._tunnel.stop()
            self._tunnel = None
