"""Run the Internet binding against the real loopback HTTP server."""

import asyncio
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

import aiohttp
import pytest
from aiohttp import web

from solin.core.hub.http import HubError, HubTransport
from solin.core.hub.settings import HubServer
from solin.core.remote_control.security import RemoteScope
from solin.core.remote_control.server import (
    RemoteControlHostDependencies,
    RemoteControlServer,
    RemoteRouteModule,
)
from solin.core.remote_control.transport import InternetBinding, is_internet_request
from solin.core.remote_control.urls import TRUST_CERTIFICATE_ROUTE, RemoteProfileRoutes
from solin.features.profiles.remote_links import RemoteLinks
from solin.features.profiles.repository import ProfileRepository
from solin.features.remote.publication import reserve

_HOST = "a" * 32 + ".remote.example"
_BINDING = InternetBinding("https://" + _HOST, RemoteProfileRoutes("3AXY"))
_HEADERS = {"Host": _HOST, "X-Forwarded-Proto": "https", "X-Forwarded-For": "192.0.2.1"}


@pytest.fixture
def relay() -> Iterator[str]:
    async def echo(request: web.Request) -> web.Response:
        return web.json_response([request.remote, request.scheme, is_internet_request(request)])

    module = Mock(spec=RemoteRouteModule, scope=RemoteScope.TIMER, cookie_name="timer")
    module.register_routes.side_effect = lambda app: app.router.add_get("/echo", echo)
    server = RemoteControlServer(RemoteControlHostDependencies((module,), lambda: {}))
    server.start(_BINDING)
    try:
        assert server.is_running
        yield f"http://127.0.0.1:{server.port}"
    finally:
        server.stop()
    assert not server.is_running


def test_relay_preserves_visitor_identity_without_offering_local_setup(relay):
    async def exercise():
        async with aiohttp.ClientSession(base_url=relay, headers=_HEADERS) as client:
            async with client.get("/echo") as response:
                assert await response.json() == ["192.0.2.1", "https", True]
            for path in (TRUST_CERTIFICATE_ROUTE, _BINDING.routes.setup_path):
                async with client.get(path) as response:
                    assert response.status == 404
            for header in (
                {"Host": "other.remote.example"},
                {"X-Forwarded-Proto": "http"},
                {"X-Forwarded-For": "192.0.2.1, 192.0.2.2"},
                {"X-Forwarded-For": "invalid"},
            ):
                async with client.get("/echo", headers=header) as response:
                    assert response.status == 403

    asyncio.run(exercise())


@pytest.fixture
def profile(tmp_path: Path):
    database = tmp_path / "solin.sqlite"
    with closing(ProfileRepository(database)) as repository:
        owner = repository.create("Operator")
        other = repository.create("Other")
    return database, owner, other


def _hub():
    client = Mock(spec=HubTransport, server=HubServer("hub.example"))
    client.post.return_value = {"remoteDomain": "remote.example"}
    return client


def test_link_survives_reopen_but_is_unique_per_hub_and_profile(profile):
    db, owner, other = profile
    client = _hub()
    old, origin = reserve(RemoteLinks(db, owner), client)
    assert origin == f"https://{old.code}.remote.example"
    assert old.secret not in origin and old.secret not in repr(old)
    assert reserve(RemoteLinks(db, owner), client) == (old, origin)
    assert reserve(RemoteLinks(db, other), client)[0] != old
    client.server = HubServer("local.example")
    assert reserve(RemoteLinks(db, owner), client)[0] != old
    with closing(ProfileRepository(db)) as repo:
        repo.remove(owner)
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT profile_id FROM remote_links").fetchall() == [(other,)]


def test_rotation_must_finish_retiring_old_address_before_any_new_publication(profile):
    db, owner, _ = profile
    client = _hub()
    old, _ = reserve(RemoteLinks(db, owner), client)
    client.post.side_effect = HubError("offline")
    with pytest.raises(HubError):
        reserve(RemoteLinks(db, owner), client, rotate=True)
    assert RemoteLinks(db, owner).acquire(client.server.domain).retiring
    client.post.reset_mock()
    client.post.side_effect = [{"ok": True}, {"remoteDomain": "remote.example"}]
    new, _ = reserve(RemoteLinks(db, owner), client)
    assert new != old and not new.retiring
    revoke, register = client.post.call_args_list
    assert revoke.args == ("/api/remote/revoke", {"code": old.code, "secret": old.secret})
    assert register.args[1]["code"] == new.code


def test_rotation_requires_confirmation_before_replacing_the_link(profile):
    db, owner, _ = profile
    links = RemoteLinks(db, owner)
    client = _hub()
    old, _ = reserve(links, client)
    client.post.return_value = {}
    with pytest.raises(HubError):
        reserve(links, client, rotate=True)
    pending = links.acquire(client.server.domain)
    assert pending.retiring and pending.code == old.code


def test_only_conflicts_replace_an_address(profile):
    db, owner, _ = profile
    client = _hub()
    links = RemoteLinks(db, owner)
    old = links.acquire(client.server.domain)
    client.post.side_effect = [
        HubError("busy", status=429),
        HubError("collision", status=409),
        {"remoteDomain": "remote.example:8443"},
    ]
    with pytest.raises(HubError):
        reserve(links, client)
    assert links.acquire(client.server.domain) == old
    new, origin = reserve(links, client)
    assert origin == f"https://{new.code}.remote.example:8443"
    assert new.code != old.code and new.secret != old.secret


@pytest.mark.parametrize("domain", [None, "", "https://wrong.example", "host/path", "host@remote.example"])
def test_invalid_origin_from_hub_fails_closed(profile, domain):
    db, owner, _ = profile
    client = _hub()
    client.post.return_value = {"remoteDomain": domain}
    with pytest.raises(HubError):
        reserve(RemoteLinks(db, owner), client)
