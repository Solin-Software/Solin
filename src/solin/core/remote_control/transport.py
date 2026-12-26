"""Keep visitor identity and network policy bound to the listener that received the request."""

from dataclasses import dataclass
from ipaddress import ip_address

from aiohttp import web

from .security import RemoteScope
from .urls import RemoteProfileRoutes

_INTERNET = web.AppKey("solin.internet", bool)


@dataclass(frozen=True, slots=True)
class InternetBinding:
    """Public HTTPS origin served through a private, ephemeral HTTP listener."""

    origin: str
    routes: RemoteProfileRoutes

    @property
    def media_url(self) -> str:
        return self.routes.app_url(self.origin, RemoteScope.MEDIA)

    @property
    def timer_url(self) -> str:
        return self.routes.app_url(self.origin, RemoteScope.TIMER)


def is_internet_request(request: web.Request) -> bool:
    return request.app.get(_INTERNET, False)


def configure_relay(app: web.Application) -> None:
    app[_INTERNET] = True
    app.middlewares.append(_visitor)


@web.middleware
async def _visitor(request: web.Request, handler):
    # Only the dedicated loopback listener interprets proxy headers. Caddy replaces
    # visitor-supplied forwarding headers at the public edge before entering the tunnel.
    headers = request.headers
    addresses = headers.getall("X-Forwarded-For", [])
    if (
        request.remote != "127.0.0.1"
        or headers.getall("X-Forwarded-Proto", []) != ["https"]
        or len(addresses) != 1
        or "%" in addresses[0]
    ):
        raise web.HTTPForbidden(text="Invalid relay request")
    try:
        address = ip_address(addresses[0])
    except ValueError:
        raise web.HTTPForbidden(text="Invalid visitor address") from None
    return await handler(request.clone(remote=str(address), scheme="https"))
