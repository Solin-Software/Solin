from __future__ import annotations

import asyncio
import json
import struct
from contextlib import asynccontextmanager, closing
from queue import SimpleQueue
from random import Random
from threading import Event
from unittest.mock import Mock

import pytest
from aiohttp import WSMsgType, WSServerHandshakeError, web
from aiohttp.test_utils import TestClient, TestServer
from PySide6.QtCore import QCoreApplication, QEvent, QObject
from PySide6.QtGui import QGuiApplication, QImage

from solin.core.media.sidecar.scene_previews import SIZE, STRIDE, PreviewSampler
from solin.core.remote_control.media import scene_previews
from solin.core.remote_control.media.http import MediaRemoteDependencies, MediaRemoteHttpModule
from solin.core.remote_control.media.scene_previews import (
    MAX_PREVIEW_BYTES,
    MAX_SCENES,
    PreviewProfile,
    RemoteScenePreviewHub,
)
from solin.core.remote_control.media.scenes import (
    RemoteScenesSnapshot,
    RemoteScenesState,
    SceneOutputSnapshot,
    SceneRecordingSnapshot,
    SceneRemoteOperations,
    VirtualCameraSnapshot,
)
from solin.core.remote_control.media.state import ProjectionCommandSession, RemoteControlStateStore
from solin.core.remote_control.paths import WEB_ROOT
from solin.core.remote_control.security import (
    InMemorySessionStore,
    LoginRateLimiter,
    RemoteControlCredentialsStore,
)
from solin.core.remote_control.server import MEDIA_SESSION_COOKIE_NAME, RemoteHostContext
from solin.core.remote_control.transport import configure_relay
from solin.core.remote_control.urls import RemoteProfileRoutes
from solin.features.profiles.repository import ProfileRepository
from solin.features.remote import scenes_previews
from solin.features.remote.scenes import RemoteScenesAdapter
from solin.features.remote.scenes_previews import _compress
from solin.features.scenes.presenter import Scenes
from tests.support.playback import Transport
from tests.support.qt import dispose
from tests.support.signals import wait_until

_ORIGIN = "https://192.168.1.10:8765"
_PREVIEWS_PATH = "/remote/K7M4/media/api/scenes/previews"
_STATE_PATH = "/remote/K7M4/media/api/ws"


async def _unused(*_args):
    raise AssertionError("This test uses an existing authenticated session")


@asynccontextmanager
async def _host(
    *,
    ttl: float = 60,
    previews_enabled: bool = True,
    operations: SceneRemoteOperations | None = None,
    internet: bool = False,
):
    demand_changed = asyncio.Event()
    hub = operations.previews if operations else RemoteScenePreviewHub(demand_changed.set)
    assert hub is not None
    sessions = InMemorySessionStore(idle_ttl_seconds=ttl)
    state = RemoteControlStateStore()
    output = SceneOutputSnapshot(None, None, False)
    scenes = RemoteScenesState(
        RemoteScenesSnapshot(
            context_id="context",
            revision=0,
            engine_status="ready",
            preview_enabled=previews_enabled,
            scenes=(),
            projection=output,
            virtual_camera=VirtualCameraSnapshot(output, False, "stopped", False),
            recording=SceneRecordingSnapshot("idle", False, False, False, None, None),
        )
    )
    disabled = asyncio.Event()
    scope = MediaRemoteHttpModule(
        MediaRemoteDependencies(
            state=state,
            command_session=ProjectionCommandSession(state),
            credentials=Mock(spec=RemoteControlCredentialsStore),
            sessions=sessions,
            rate_limiter=LoginRateLimiter(),
            assets_directory=WEB_ROOT / "media",
            shared_assets_directory=WEB_ROOT / "shared",
            command_handler=_unused,
            profile_id="profile-1",
            localization_provider=lambda: {"locale": "en", "messages": {}},
            enabled_predicate=lambda: not disabled.is_set(),
            scenes=operations or SceneRemoteOperations(scenes, _unused, hub if previews_enabled else None),
        )
    )
    scope.bind_host(
        RemoteHostContext(
            _ORIGIN,
            "installation",
            RemoteProfileRoutes("K7M4"),
            _unused,
            lambda: None,
            lambda: None,
        )
    )
    app = web.Application()
    if internet:
        configure_relay(app)

    async def shutdown(_application):
        await scope.shutdown()

    app.on_shutdown.append(shutdown)
    scope.register_routes(app)
    async with TestClient(TestServer(app)) as client:
        yield hub, sessions, scope, client, demand_changed, disabled


def _headers(token: str, origin: str = _ORIGIN, cookie: str = MEDIA_SESSION_COOKIE_NAME):
    return {"Origin": origin, "Cookie": f"{cookie}={token}"}


def _relay_headers(token: str):
    return _headers(token) | {"X-Forwarded-For": "192.0.2.1", "X-Forwarded-Proto": "https"}


async def _subscribe(socket, ids, *, context="context", subscription=1, width=None):
    await socket.send_json(
        {
            "type": "subscribe",
            "contextId": context,
            "subscriptionId": subscription,
            "sceneIds": ids,
            **({"cardWidth": width} if width is not None else {}),
        }
    )


async def _demand(hub, changed, ids):
    expected = tuple(ids)
    async with asyncio.timeout(2):
        while True:
            changed.clear()
            demand = hub.take_demand()
            if demand.scene_ids == expected:
                return demand
            await changed.wait()


async def _in_flight_after_message(monkeypatch, hub, send):
    processed = asyncio.get_running_loop().create_future()
    receive = hub._receive

    def observe(client, text):
        accepted = receive(client, text)
        if not processed.done():
            processed.set_result(client.in_flight)
        return accepted

    with monkeypatch.context() as patch:
        patch.setattr(hub, "_receive", observe)
        await send
        return await asyncio.wait_for(processed, timeout=2)


def _unpack(message):
    assert message.type is WSMsgType.BINARY
    (size,) = struct.unpack_from(">I", message.data)
    header = json.loads(message.data[4 : 4 + size].decode("utf-8"))
    cursor = 4 + size
    frames = {}
    for row in header.pop("frames"):
        length = row["length"]
        frames[row["sceneId"]] = message.data[cursor : cursor + length]
        cursor += length
    assert cursor == len(message.data)
    return header, frames


def _publish_lan(hub, generation, frames):
    hub.publish(generation, {(key, PreviewProfile.LAN): data for key, data in frames.items()})


def test_detailed_preview_stays_inside_the_wire_budget_with_real_jpeg():
    width, height = 256, 144
    random = Random(42)
    pixels = b"".join(
        b"\xff" * 4 if random.getrandbits(1) else b"\x00\x00\x00\xff" for _ in range(width * height)
    )
    jpeg = _compress(pixels, PreviewProfile.LAN)
    assert 0 < len(jpeg) <= MAX_PREVIEW_BYTES
    image = QImage.fromData(jpeg)
    assert (image.width(), image.height()) == (width, height)


def test_lan_ignores_card_width():
    async def verify():
        async with _host() as (hub, sessions, _, client, changed, _):
            hub.set_context("context", ("a",), True)
            headers = _headers(sessions.create("operator").session_token)
            async with client.ws_connect(_PREVIEWS_PATH, headers=headers) as socket:
                await _subscribe(socket, ["a"], width=120)
                demand = await _demand(hub, changed, ("a",))
                assert demand.wake_at is None
                _publish_lan(hub, demand.generation, {"a": b"jpeg"})
                assert _unpack(await socket.receive(timeout=2))[1] == {"a": b"jpeg"}
                assert hub.take_demand() == demand

    asyncio.run(verify())


def test_wan_shares_by_size_and_refreshes_only_changed_visible_frames(monkeypatch):
    now = 100.0
    monkeypatch.setattr(scene_previews, "monotonic", lambda: now)
    small = ("a", PreviewProfile.SMALL)
    large = ("a", PreviewProfile.LARGE)

    async def verify():
        nonlocal now
        async with _host(internet=True) as (hub, sessions, _, client, changed, _):
            hub.set_context("context", ("a", "b"), True)
            headers = _relay_headers(sessions.create("operator").session_token)
            async with (
                client.ws_connect(_PREVIEWS_PATH, headers=headers) as phone,
                client.ws_connect(_PREVIEWS_PATH, headers=headers) as desktop,
            ):
                await _subscribe(phone, ["a", "a", "hidden"], width=120)
                first = await _demand(hub, changed, ("a",))
                assert first.variants == (small,)
                await _in_flight_after_message(monkeypatch, hub, _subscribe(desktop, ["a"], width=121))
                both = hub.take_demand()
                assert both.scene_ids == ("a",) and set(both.variants) == {small, large}
                hub.publish(first.generation, {small: b"obsolete"})
                hub.publish(both.generation, {small: b"phone", large: b"desktop"})
                for socket, expected in ((phone, b"phone"), (desktop, b"desktop")):
                    header, frames = _unpack(await socket.receive(timeout=2))
                    assert header["mimeType"] == "image/webp" and frames == {"a": expected}
                    await _in_flight_after_message(
                        monkeypatch, hub, socket.send_json(dict(type="ack", sequence=1))
                    )

                idle = hub.take_demand()
                assert not idle.scene_ids and idle.wake_at == 115
                async with client.ws_connect(_PREVIEWS_PATH, headers=headers) as late:
                    await _subscribe(late, ["a"])
                    assert _unpack(await late.receive(timeout=2))[1] == {"a": b"phone"}
                    assert hub.take_demand() == idle

                now = 114.99
                await _in_flight_after_message(
                    monkeypatch, hub, _subscribe(phone, ["a"], subscription=2, width=80)
                )
                assert hub.take_demand() == idle
                hub.publish(idle.generation, {small: b"early"})
                now = 115
                refresh = hub.take_demand()
                assert refresh.variants == (small,) and refresh.wake_at == 140
                hub.publish(refresh.generation, {small: b"phone", large: b"early"})
                assert hub.take_demand().wake_at == 130
                now = 130
                hub.publish(hub.take_demand().generation, {small: b"changed"})
                header, frames = _unpack(await phone.receive(timeout=2))
                assert frames == {"a": b"changed"} and header["subscriptionId"] == 2
                assert hub.take_demand().wake_at == 140
                now = 140
                refresh = hub.take_demand()
                assert refresh.variants == (large,)
                hub.publish(refresh.generation, {large: b""})
                assert _unpack(await desktop.receive(timeout=2))[1] == {"a": b""}

            async with asyncio.timeout(2):
                while hub.take_demand().wake_at is not None:
                    changed.clear()
                    await changed.wait()
            async with client.ws_connect(_PREVIEWS_PATH, headers=headers) as reopened:
                await _subscribe(reopened, ["a"], width=80)
                assert _unpack(await reopened.receive(timeout=2))[1] == {"a": b"changed"}
                hub.set_context("next", ("a",), True)
                await _subscribe(reopened, ["a"], context="next", subscription=2, width=80)
                assert (await _demand(hub, changed, ("a",))).variants == (small,)

    asyncio.run(verify())


@pytest.mark.parametrize("refreshed", [b"old", b"new"])
def test_wan_expired_frames_wait_for_a_new_sample_on_reentry(monkeypatch, refreshed):
    now = 100.0
    monkeypatch.setattr(scene_previews, "monotonic", lambda: now)

    async def verify():
        nonlocal now
        async with _host(internet=True) as (hub, sessions, _, client, changed, _):
            hub.set_context("context", ("a",), True)
            headers = _relay_headers(sessions.create("operator").session_token)
            async with client.ws_connect(_PREVIEWS_PATH, headers=headers) as socket:
                await _subscribe(socket, ["a"])
                first = await _demand(hub, changed, ("a",))
                key = ("a", PreviewProfile.SMALL)
                hub.publish(first.generation, {key: b"old"})
                assert _unpack(await socket.receive(timeout=2))[1] == {"a": b"old"}
                await _in_flight_after_message(
                    monkeypatch, hub, socket.send_json(dict(type="ack", sequence=1))
                )
                await _in_flight_after_message(monkeypatch, hub, _subscribe(socket, [], subscription=2))
                now += 16
                checked = asyncio.get_running_loop().create_future()
                take_batch = hub._take_batch

                def observe(client):
                    batch = take_batch(client)
                    if client.subscription_id == 3 and not checked.done():
                        checked.set_result(batch)
                    return batch

                monkeypatch.setattr(hub, "_take_batch", observe)
                await _subscribe(socket, ["a"], subscription=3)
                assert await asyncio.wait_for(checked, timeout=2) is None
                current = await _demand(hub, changed, ("a",))
                hub.publish(current.generation, {key: refreshed})
                assert _unpack(await socket.receive(timeout=2))[1] == {"a": refreshed}

    asyncio.run(verify())


def test_latest_only_batches_enforce_ack_order_and_invalidate_context_and_readiness(monkeypatch):
    async def verify():
        async with _host() as (hub, sessions, _scope, client, changed, _disabled):
            headers = _headers(sessions.create("operator").session_token)
            hub.set_context("context", ("a", "b"), True)
            async with client.ws_connect(_PREVIEWS_PATH, headers=headers) as socket:
                await _subscribe(socket, ["a", "unauthorized", "b", "a"])
                first = await _demand(hub, changed, ("a", "b"))
                _publish_lan(
                    hub,
                    first.generation,
                    {
                        "a": b"first",
                        "b": b"x" * (MAX_PREVIEW_BYTES + 1),
                        "unauthorized": b"hidden",
                    },
                )
                header, frames = _unpack(await socket.receive(timeout=2))
                assert header == {"contextId": "context", "subscriptionId": 1, "sequence": 1}
                assert frames == {"a": b"first"}

                hub.set_context("context", ("a", "b"), True)
                assert not changed.is_set()
                _publish_lan(hub, first.generation, {"a": b"skipped"})
                _publish_lan(hub, first.generation, {"a": b"latest", "b": b"second"})
                outstanding = await _in_flight_after_message(
                    monkeypatch,
                    hub,
                    socket.send_json({"type": "ack", "sequence": 2}),
                )
                assert outstanding == 1
                await socket.send_json({"type": "ack", "sequence": 1})
                header, frames = _unpack(await socket.receive(timeout=2))
                assert header["sequence"] == 2 and frames == {"a": b"latest", "b": b"second"}

                hub.set_context("context", ("a", "b"), False)
                assert hub.take_demand().scene_ids == ()
                hub.set_context("context", ("a", "b"), True)
                reopened = hub.take_demand()
                assert reopened.generation != first.generation
                _publish_lan(hub, first.generation, {"a": b"stale"})
                await socket.send_json({"type": "ack", "sequence": 2})
                header, frames = _unpack(await socket.receive(timeout=2))
                assert header["sequence"] == 3 and frames == {"a": b"", "b": b""}
                await socket.send_json({"type": "ack", "sequence": 3})
                _publish_lan(hub, reopened.generation, {"b": b"ready"})
                header, frames = _unpack(await socket.receive(timeout=2))
                assert header["sequence"] == 4 and frames == {"b": b"ready"}

                hub.set_context("next", ("b",), True)
                assert hub.take_demand().scene_ids == ()
                await _in_flight_after_message(monkeypatch, hub, _subscribe(socket, ["b"], subscription=2))
                assert hub.take_demand().scene_ids == ()
                await _subscribe(socket, ["b"], context="next", subscription=3)
                current = await _demand(hub, changed, ("b",))
                outstanding = await _in_flight_after_message(
                    monkeypatch,
                    hub,
                    _subscribe(socket, [], context="next", subscription=2),
                )
                assert outstanding == 4
                assert hub.take_demand() == current
                _publish_lan(hub, current.generation, {"b": b"current collection"})
                await socket.send_json({"type": "ack", "sequence": 4})
                header, frames = _unpack(await socket.receive(timeout=2))
                assert header == {"contextId": "next", "subscriptionId": 3, "sequence": 5}
                assert frames == {"b": b"current collection"}

    asyncio.run(verify())


def test_preview_batches_cover_all_subscribed_scenes_without_clearing_unsampled_cards(monkeypatch):
    async def verify():
        async with _host() as (hub, sessions, _scope, client, changed, _disabled):
            headers = _headers(sessions.create("operator").session_token)
            names = tuple(f"s{i}" for i in range(24))
            hub.set_context("context", names, True)
            async with (
                client.ws_connect(_PREVIEWS_PATH, headers=headers) as large,
                client.ws_connect(_PREVIEWS_PATH, headers=headers) as small,
            ):
                await _subscribe(large, names[:20])
                await _demand(hub, changed, names[:20])
                await _subscribe(small, names[18:])
                demand = await _demand(hub, changed, names)

                first = dict.fromkeys(names[:16], b"first group")
                second = dict.fromkeys(names[16:], b"second group")
                _publish_lan(hub, demand.generation, first)
                header, frames = _unpack(await large.receive(timeout=2))
                assert frames == first

                _publish_lan(hub, demand.generation, second)
                assert _unpack(await small.receive(timeout=2))[1] == {
                    name: second[name] for name in names[18:]
                }
                _publish_lan(hub, demand.generation, {"s0": b"latest", "s1": b""})
                await large.send_json({"type": "ack", "sequence": header["sequence"]})
                header, frames = _unpack(await large.receive(timeout=2))
                expected = {name: second[name] for name in names[16:20]}
                assert frames == {**expected, "s0": b"latest", "s1": b""}
                sequence = header["sequence"]
                after_ack = asyncio.get_running_loop().create_future()
                take_batch = hub._take_batch

                def observe(client):
                    can_send = client.sequence == sequence and not client.in_flight
                    batch = take_batch(client)
                    if can_send and not after_ack.done():
                        after_ack.set_result(batch)
                    return batch

                monkeypatch.setattr(hub, "_take_batch", observe)
                _publish_lan(hub, demand.generation, {"s1": b""})
                await large.send_json({"type": "ack", "sequence": sequence})
                assert await asyncio.wait_for(after_ack, timeout=2) is None

    asyncio.run(verify())


def test_ack_deadline_releases_native_demand_without_closing_media_state(monkeypatch):
    async def verify():
        async with _host() as (hub, sessions, scope, client, changed, _disabled):
            headers = _headers(sessions.create("operator").session_token)
            hub.set_context("context", ("a",), True)
            async with (
                client.ws_connect(_STATE_PATH, headers=headers) as state_socket,
                client.ws_connect(_PREVIEWS_PATH, headers=headers) as socket,
            ):
                assert (await state_socket.receive_json(timeout=2))["type"] == "session.snapshot"
                await _subscribe(socket, ["a"])
                demand = await _demand(hub, changed, ("a",))
                _publish_lan(hub, demand.generation, {"a": b"first"})
                header, frames = _unpack(await socket.receive(timeout=2))
                assert header["sequence"] == 1 and frames == {"a": b"first"}

                # Advance the clock used by both the hub and its scheduled timeout.
                loop = asyncio.get_running_loop()
                monotonic = loop.time
                monkeypatch.setattr(loop, "time", lambda: monotonic() + scene_previews._ACK_TIMEOUT_SECONDS)
                await _demand(hub, changed, ())  # Released before the client echoes close.
                message = await socket.receive(timeout=2)
                assert message.type is WSMsgType.CLOSE and message.data == 1008
                await scope.publish_profile()
                assert (await state_socket.receive_json(timeout=2))["type"] == "profile.snapshot"

    asyncio.run(verify())


def test_preview_socket_capacity_preserves_state_capacity_and_session_revocation():
    async def verify():
        async with _host() as (hub, sessions, scope, client, changed, _disabled):
            owner = sessions.create("owner")
            headers = _headers(owner.session_token)
            other = _headers(sessions.create("other").session_token)
            hub.set_context("context", tuple(f"s{i}" for i in range(24)), True)
            for bad, status in (
                (_headers(owner.session_token, "https://elsewhere.test"), 403),
                (_headers(owner.session_token, cookie="__Host-solin_remote_timer"), 401),
            ):
                with pytest.raises(WSServerHandshakeError) as caught:
                    await client.ws_connect(_PREVIEWS_PATH, headers=bad)
                assert caught.value.status == status

            state_socket = await client.ws_connect(_STATE_PATH, headers=headers)
            assert (await state_socket.receive_json(timeout=2))["type"] == "session.snapshot"
            sockets = [await client.ws_connect(_PREVIEWS_PATH, headers=headers) for _ in range(3)]
            with pytest.raises(WSServerHandshakeError) as caught:
                await client.ws_connect(_PREVIEWS_PATH, headers=headers)
            assert caught.value.status == 429
            sockets.append(await client.ws_connect(_PREVIEWS_PATH, headers=other))
            with pytest.raises(WSServerHandshakeError) as caught:
                await client.ws_connect(_PREVIEWS_PATH, headers=other)
            assert caught.value.status == 503

            for _ in range(3):
                state = await client.ws_connect(_STATE_PATH, headers=headers)
                assert (await state.receive_json(timeout=2))["type"] == "session.snapshot"
            with pytest.raises(WSServerHandshakeError) as caught:
                await client.ws_connect(_STATE_PATH, headers=headers)
            assert caught.value.status == 429

            demand = hub.take_demand()
            for index, socket in enumerate(sockets[:3]):
                await _subscribe(socket, [f"s{i}" for i in range(index * 8, (index + 1) * 8)])
                demand = await _demand(hub, changed, (f"s{i}" for i in range((index + 1) * 8)))
            await _subscribe(sockets[3], ["s1"])
            await scope.publish_profile()
            assert (await state_socket.receive_json(timeout=2))["type"] == "profile.snapshot"
            _publish_lan(
                hub, demand.generation, {scene: b"same worker sample" for scene in demand.scene_ids[:16]}
            )
            _, frames = _unpack(await sockets[0].receive(timeout=2))
            _, shared = _unpack(await sockets[3].receive(timeout=2))
            assert len(frames) == 8 and shared == {"s1": frames["s1"]}

            assert await scope.revoke_session(owner.management_id)
            for socket in sockets[:3]:
                # The second socket may already have one binary batch buffered.
                message = await socket.receive(timeout=2)
                if message.type is WSMsgType.BINARY:
                    message = await socket.receive(timeout=2)
                assert message.type is WSMsgType.CLOSE and message.data == 4401
            await _demand(hub, changed, ("s1",))
            hub.stop()
            message = await sockets[3].receive(timeout=2)
            assert message.type is WSMsgType.CLOSE and message.data == 1001
            assert hub.take_demand().scene_ids == ()

    asyncio.run(verify())


def test_pending_preview_handshake_does_not_block_state_snapshot(monkeypatch):
    async def verify():
        preview_started = asyncio.Event()
        release_preview = asyncio.Event()
        prepare = web.WebSocketResponse.prepare

        async def delay_preview(socket, request):
            if request.path == _PREVIEWS_PATH:
                preview_started.set()
                await release_preview.wait()
            return await prepare(socket, request)

        monkeypatch.setattr(web.WebSocketResponse, "prepare", delay_preview)
        async with _host() as (hub, sessions, _, client, _, _):
            hub.set_context("context", ("a",), True)
            headers = _headers(sessions.create("operator").session_token)

            async def open_preview():
                async with client.ws_connect(_PREVIEWS_PATH, headers=headers):
                    pass

            preview = asyncio.create_task(open_preview())
            try:
                await asyncio.wait_for(preview_started.wait(), timeout=2)
                async with client.ws_connect(_STATE_PATH, headers=headers) as state:
                    assert (await state.receive_json(timeout=2))["type"] == "session.snapshot"
            finally:
                release_preview.set()
                await preview

    asyncio.run(verify())


def test_preview_feature_flag_omits_production_route():
    async def verify():
        async with _host(previews_enabled=False) as (_, sessions, _, client, _, _):
            headers = _headers(sessions.create("operator").session_token)
            async with client.ws_connect(_STATE_PATH, headers=headers) as socket:
                snapshot = await socket.receive_json(timeout=2)
                assert snapshot["payload"]["scenes"]["previewEnabled"] is False
            with pytest.raises(WSServerHandshakeError) as caught:
                await client.ws_connect(_PREVIEWS_PATH, headers=headers)
            assert caught.value.status == 404

    asyncio.run(verify())


@pytest.mark.parametrize(
    "payload",
    [
        {"type": "subscribe", "contextId": "context", "subscriptionId": True, "sceneIds": []},
        {
            "type": "subscribe",
            "contextId": "context",
            "subscriptionId": 1,
            "sceneIds": ["s"] * (MAX_SCENES + 1),
        },
        {"type": "ack", "sequence": 0},
        {
            "type": "subscribe",
            "contextId": "context",
            "subscriptionId": 1,
            "sceneIds": ["s"],
            "cardWidth": True,
        },
        {"type": "subscribe", "contextId": "context", "subscriptionId": 1, "sceneIds": ["s"], "cardWidth": 0},
        {"type": "subscribe", "contextId": "context", "subscriptionId": 1, "sceneIds": ["s"], "interval": 1},
    ],
)
def test_invalid_client_messages_close_socket(payload):
    async def verify():
        async with _host() as (hub, sessions, _scope, client, _changed, _disabled):
            hub.set_context("context", ("s",), True)
            headers = _headers(sessions.create("operator").session_token)
            async with client.ws_connect(_PREVIEWS_PATH, headers=headers) as socket:
                await socket.send_json(payload)
                message = await socket.receive(timeout=2)
                assert message.type is WSMsgType.CLOSE and message.data == 1008
                assert hub.take_demand().scene_ids == ()

    asyncio.run(verify())


@pytest.mark.parametrize("action", ["expire", "disable", "shutdown"])
def test_lifecycle_closes_an_idle_socket_with_outstanding_demand(action):
    async def verify():
        async with _host(ttl=0.5 if action == "expire" else 60) as (
            hub,
            sessions,
            scope,
            client,
            changed,
            disabled,
        ):
            hub.set_context("context", ("s",), True)
            headers = _headers(sessions.create("operator").session_token)
            async with client.ws_connect(_PREVIEWS_PATH, headers=headers) as socket:
                await _subscribe(socket, ["s"])
                await _demand(hub, changed, ("s",))
                if action == "disable":
                    disabled.set()
                    await scope.close_disabled_connections()
                if action == "shutdown":
                    await scope.shutdown()
                message = await socket.receive(timeout=2)
                assert message.type is WSMsgType.CLOSE
                assert message.data == (1001 if action == "shutdown" else 4401)
            await _demand(hub, changed, ())

    asyncio.run(verify())


@pytest.mark.parametrize("source", ["lan", "warming", "offline"])
def test_subscription_owns_preview_work_and_drains_on_retirement(tmp_path, monkeypatch, source):
    internet = source != "lan"
    app = QGuiApplication.instance() or QGuiApplication([])
    root = QObject(app)
    database = tmp_path / "profile.sqlite"
    with closing(ProfileRepository(database)) as profiles:
        profile = profiles.create("Test")
    engine = Transport(root)
    player = Mock(projecting=False, epoch=1, visual_state=False, engine=engine)
    scenes = Scenes(database, profile, player, root)
    adapter = RemoteScenesAdapter(Mock(scenes=scenes), root)
    operations = adapter.operations
    samples = SimpleQueue()
    pixels = bytes((230, 40, 20, 255)) * SIZE[0] * SIZE[1]
    ready = Event()
    if not internet:
        ready.set()
    sampler = PreviewSampler(lambda *_: (pixels, STRIDE) if ready.is_set() else None, samples.put)
    encoding, release = Event(), Event()

    def hold(pixels, profile):
        encoding.set()
        assert release.wait(5)
        return _compress(pixels, profile)

    async def verify():
        async with _host(operations=operations, internet=internet) as (hub, sessions, _, client, _, _):
            token = sessions.create("operator").session_token
            headers = _relay_headers(token) if internet else _headers(token)
            async with client.ws_connect(_PREVIEWS_PATH, headers=headers) as socket:
                snapshot = operations.state.snapshot()
                key = snapshot.scenes[0][0]
                assert not engine.commands and not scenes.needs_idle
                await _in_flight_after_message(
                    monkeypatch, hub, _subscribe(socket, [key, "gone"], context=snapshot.context_id)
                )
                QCoreApplication.sendPostedEvents(None, QEvent.Type.MetaCall)
                assert scenes.needs_idle
                config = engine.commands[-1]
                assert list(config["feeds"].values()) == [key]
                engine.sceneEvent.emit(dict(type="scene_result", serial=config["serial"]))
                sampler.configure(config)
                now = 100.0
                if internet:
                    monkeypatch.setattr(scene_previews, "monotonic", lambda: now)
                    monkeypatch.setattr(scenes_previews, "monotonic", lambda: now)
                    first = samples.get(timeout=3)
                    if source == "warming":
                        ready.set()
                    engine.sceneEvent.emit(dict(type="scene_status", preview=first))
                    assert wait_until(adapter.idle, lambda: not adapter.running)
                    assert scenes.needs_idle and hub.take_demand().scene_ids == (key,)
                    if source == "offline":
                        now += scenes_previews._SOURCE_WARMUP_SECONDS
                engine.sceneEvent.emit(dict(type="scene_status", preview=samples.get(timeout=3)))
                assert wait_until(adapter.idle, lambda: not adapter.running)
                if source == "offline":
                    QCoreApplication.sendPostedEvents(None, QEvent.Type.MetaCall)
                    assert not scenes.needs_idle and hub.take_demand().wake_at == now + 15
                    return
                header, frames = _unpack(await socket.receive(timeout=2))
                image = QImage.fromData(frames[key])
                assert image.pixelColor(10, 10).blue() > 200
                assert (image.width(), image.height()) == ((144, 81) if internet else SIZE)
                if internet:
                    assert frames[key][8:12] == b"WEBP"
                    QCoreApplication.sendPostedEvents(None, QEvent.Type.MetaCall)
                    assert not scenes.needs_idle and not engine.commands[-1]["feeds"]
                    # The sampler can fill its one slot again before retirement reaches it.
                    # Hold that notification across the subscription change.
                    late = samples.get(timeout=3)
                    assert late["token"] == config["previewToken"]
                    sampler.configure(engine.commands[-1])
                    engine.sceneEvent.emit(dict(type="scene_result", serial=engine.commands[-1]["serial"]))
                    await _in_flight_after_message(
                        monkeypatch,
                        hub,
                        _subscribe(socket, [key], context=snapshot.context_id, subscription=2, width=121),
                    )
                    QCoreApplication.sendPostedEvents(None, QEvent.Type.MetaCall)
                    config = engine.commands[-1]
                    assert scenes.needs_idle and list(config["feeds"].values()) == [key]
                    engine.sceneEvent.emit(dict(type="scene_result", serial=config["serial"]))
                    sampler.configure(config)
                    engine.sceneEvent.emit(dict(type="scene_status", preview=late))
                    assert not adapter.running
                    current = samples.get(timeout=3)
                    assert current["token"] == config["previewToken"]
                    engine.sceneEvent.emit(dict(type="scene_status", preview=current))
                    assert wait_until(adapter.idle, lambda: not adapter.running)
                    await socket.send_json(dict(type="ack", sequence=header["sequence"]))
                    header, frames = _unpack(await socket.receive(timeout=2))
                    assert header["subscriptionId"] == 2 and frames[key][8:12] == b"WEBP"
                    image = QImage.fromData(frames[key])
                    assert (image.width(), image.height()) == SIZE
                    adapter.stop()
                    assert not scenes.needs_idle
                    assert (await socket.receive(timeout=2)).type is WSMsgType.CLOSE
                    return
                await socket.send_json(dict(type="ack", sequence=header["sequence"]))
                monkeypatch.setattr(scenes_previews, "_compress", hold)
                engine.sceneEvent.emit(dict(type="scene_status", preview=samples.get(timeout=3)))
                assert encoding.wait(3)
                adapter.stop()
                assert adapter.running and not scenes.needs_idle and not engine.commands[-1]["feeds"]
                release.set()
                assert wait_until(adapter.idle, lambda: not adapter.running)
                assert (await socket.receive(timeout=2)).type is WSMsgType.CLOSE

    try:
        scenes.start("Default", "Media", "Camera")
        adapter.set_active(True)
        assert wait_until(
            adapter.snapshot_updated, lambda: operations.state.snapshot().engine_status == "ready"
        )
        asyncio.run(verify())
    finally:
        release.set()
        sampler.close()
        adapter.shutdown()
        scenes.shutdown()
        dispose(root)
