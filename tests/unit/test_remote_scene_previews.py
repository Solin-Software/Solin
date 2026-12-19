from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from io import BytesIO
import json
from random import Random
import struct
from unittest.mock import Mock

from aiohttp import WSMsgType, WSServerHandshakeError, web
from aiohttp.test_utils import TestClient, TestServer
from PIL import Image
import pytest

from solin.controllers.remote_scene_previews import _encode_atlas
from solin.core.foundation.resources import application_resource_path
from solin.core.remote_control.media import scene_previews
from solin.core.remote_control.media.http import MediaRemoteDependencies, MediaRemoteHttpModule
from solin.core.remote_control.media.scene_previews import (
    MAX_PREVIEW_JPEG_BYTES,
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
from solin.core.remote_control.security import (
    InMemorySessionStore,
    LoginRateLimiter,
    RemoteControlCredentialsStore,
)
from solin.core.remote_control.server import MEDIA_SESSION_COOKIE_NAME, RemoteHostContext
from solin.core.remote_control.urls import RemoteProfileRoutes
from solin.core.scenes.content_frame_channel import ContentFrame
from solin.core.scenes.model import MAX_SCENES


_ORIGIN = "https://192.168.1.10:8765"
_PREVIEWS_PATH = "/remote/K7M4/media/api/scenes/previews"
_STATE_PATH = "/remote/K7M4/media/api/ws"


async def _unused(*_args):
    raise AssertionError("This test uses an existing authenticated session")


@asynccontextmanager
async def _host(*, ttl: float = 60, previews_enabled: bool = True):
    demand_changed = asyncio.Event()
    hub = RemoteScenePreviewHub(demand_changed.set)
    sessions = InMemorySessionStore(idle_ttl_seconds=ttl)
    state = RemoteControlStateStore()
    output = SceneOutputSnapshot(None, None, False)
    scenes = RemoteScenesState(RemoteScenesSnapshot(
        context_id="context",
        revision=0,
        engine_status="ready",
        preview_enabled=previews_enabled,
        scenes=(),
        projection=output,
        virtual_camera=VirtualCameraSnapshot(output, False, "stopped", False),
        recording=SceneRecordingSnapshot("idle", False, False, False, None, None),
    ))
    disabled = asyncio.Event()
    scope = MediaRemoteHttpModule(
        MediaRemoteDependencies(
            state=state,
            command_session=ProjectionCommandSession(state),
            credentials=Mock(spec=RemoteControlCredentialsStore),
            sessions=sessions,
            rate_limiter=LoginRateLimiter(),
            assets_directory=application_resource_path("remote_control", "media"),
            shared_assets_directory=application_resource_path("remote_control", "shared"),
            command_handler=_unused,
            profile_id="profile-1",
            localization_provider=lambda: {"locale": "en", "messages": {}},
            enabled_predicate=lambda: not disabled.is_set(),
            scenes=SceneRemoteOperations(scenes, _unused, hub if previews_enabled else None),
        )
    )
    scope.bind_host(RemoteHostContext(
        _ORIGIN, "installation", RemoteProfileRoutes("K7M4"), _unused, lambda: None, lambda: None,
    ))
    app = web.Application()

    async def shutdown(_application):
        await scope.shutdown()

    app.on_shutdown.append(shutdown)
    scope.register_routes(app)
    async with TestClient(TestServer(app)) as client:
        yield hub, sessions, scope, client, demand_changed, disabled


def _headers(token: str, origin: str = _ORIGIN, cookie: str = MEDIA_SESSION_COOKIE_NAME):
    return {"Origin": origin, "Cookie": f"{cookie}={token}"}


async def _subscribe(socket, ids, *, context="context", subscription=1):
    await socket.send_json(
        {
            "type": "subscribe",
            "contextId": context,
            "subscriptionId": subscription,
            "sceneIds": ids,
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


def test_detailed_preview_stays_inside_the_wire_budget_with_real_jpeg():
    width, height = 256, 144
    random = Random(42)
    pixels = b"".join(
        b"\xff" * 4 if random.getrandbits(1) else b"\x00\x00\x00\xff" for _ in range(width * height)
    )
    frame = ContentFrame(pixels, width, height, width * 4, 0, atlas_valid_cells=1)
    jpeg = _encode_atlas(frame, ("scene",))["scene"]
    assert len(jpeg) <= MAX_PREVIEW_JPEG_BYTES
    with Image.open(BytesIO(jpeg)) as image:
        assert image.format == "JPEG" and image.size == (width, height)
        image.load()


def test_latest_only_batches_enforce_ack_order_and_invalidate_context_and_readiness(monkeypatch):
    async def verify():
        async with _host() as (hub, sessions, _scope, client, changed, _disabled):
            headers = _headers(sessions.create("operator").session_token)
            hub.set_context("context", ("a", "b"), True)
            async with client.ws_connect(_PREVIEWS_PATH, headers=headers) as socket:
                await _subscribe(socket, ["a", "unauthorized", "b", "a"])
                first = await _demand(hub, changed, ("a", "b"))
                hub.publish(
                    first.generation,
                    {
                        "a": b"first",
                        "b": b"x" * (MAX_PREVIEW_JPEG_BYTES + 1),
                        "unauthorized": b"hidden",
                    },
                )
                header, frames = _unpack(await socket.receive(timeout=2))
                assert header == {"contextId": "context", "subscriptionId": 1, "sequence": 1}
                assert frames == {"a": b"first"}

                hub.set_context("context", ("a", "b"), True)
                assert not changed.is_set()
                hub.publish(first.generation, {"a": b"skipped"})
                hub.publish(first.generation, {"a": b"latest", "b": b"second"})
                outstanding = await _in_flight_after_message(
                    monkeypatch, hub, socket.send_json({"type": "ack", "sequence": 2}),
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
                hub.publish(first.generation, {"a": b"stale"})
                await socket.send_json({"type": "ack", "sequence": 2})
                header, frames = _unpack(await socket.receive(timeout=2))
                assert header["sequence"] == 3 and frames == {"a": b"", "b": b""}
                await socket.send_json({"type": "ack", "sequence": 3})
                hub.publish(reopened.generation, {"b": b"ready"})
                header, frames = _unpack(await socket.receive(timeout=2))
                assert header["sequence"] == 4 and frames == {"b": b"ready"}

                hub.set_context("next", ("b",), True)
                assert hub.take_demand().scene_ids == ()
                await _in_flight_after_message(monkeypatch, hub, _subscribe(socket, ["b"], subscription=2))
                assert hub.take_demand().scene_ids == ()
                await _subscribe(socket, ["b"], context="next", subscription=3)
                current = await _demand(hub, changed, ("b",))
                outstanding = await _in_flight_after_message(
                    monkeypatch, hub, _subscribe(socket, [], context="next", subscription=2),
                )
                assert outstanding == 4
                assert hub.take_demand() == current
                hub.publish(current.generation, {"b": b"current collection"})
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
                hub.publish(demand.generation, first)
                header, frames = _unpack(await large.receive(timeout=2))
                assert frames == first

                hub.publish(demand.generation, second)
                assert _unpack(await small.receive(timeout=2))[1] == {
                    name: second[name] for name in names[18:]
                }
                hub.publish(demand.generation, {"s0": b"latest", "s1": b""})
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
                hub.publish(demand.generation, {"s1": b""})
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
                hub.publish(demand.generation, {"a": b"first"})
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
            sockets = [
                await client.ws_connect(_PREVIEWS_PATH, headers=headers) for _ in range(3)
            ]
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

            for index, socket in enumerate(sockets[:3]):
                await _subscribe(socket, [f"s{i}" for i in range(index * 8, (index + 1) * 8)])
                demand = await _demand(hub, changed, (f"s{i}" for i in range((index + 1) * 8)))
            await _subscribe(sockets[3], ["s1"])
            await scope.publish_profile()
            assert (await state_socket.receive_json(timeout=2))["type"] == "profile.snapshot"
            hub.publish(
                demand.generation, {scene: b"same worker sample" for scene in demand.scene_ids[:16]}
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
        {"type": "subscribe", "contextId": "context", "subscriptionId": 1, "sceneIds": ["s"] * (MAX_SCENES + 1)},
        {"type": "ack", "sequence": 0},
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


# ── one-shot pictures (the hosted meeting's remote page) ──────────────────


def test_capture_demands_the_scenes_until_their_pictures_arrive():
    async def scenario():
        hub = RemoteScenePreviewHub(lambda: None)
        hub.set_context("ctx", ("a", "b"), True)
        task = asyncio.ensure_future(hub.capture(("a", "b", "unknown"), 2.0))
        await asyncio.sleep(0.05)
        demand = hub.take_demand()
        assert demand.scene_ids == ("a", "b")
        hub.publish(demand.generation, {"a": b"jpeg-a"})
        await asyncio.sleep(0.05)
        assert not task.done()
        hub.publish(demand.generation, {"b": b"jpeg-b"})
        frames = await asyncio.wait_for(task, 1.0)
        return frames, hub.take_demand().scene_ids

    frames, demand_after = asyncio.run(scenario())
    assert frames == {"a": b"jpeg-a", "b": b"jpeg-b"}
    assert demand_after == ()


def test_capture_returns_what_it_has_at_the_deadline():
    async def scenario():
        hub = RemoteScenePreviewHub(lambda: None)
        hub.set_context("ctx", ("a", "b"), True)
        task = asyncio.ensure_future(hub.capture(("a", "b"), 0.2))
        await asyncio.sleep(0.05)
        demand = hub.take_demand()
        hub.publish(demand.generation, {"a": b"jpeg-a"})
        return await task

    assert asyncio.run(scenario()) == {"a": b"jpeg-a"}


def test_capture_is_empty_when_scenes_are_not_ready_or_the_hub_stops():
    async def scenario():
        idle = RemoteScenePreviewHub(lambda: None)
        not_ready = await idle.capture(("a",), 0.1)
        hub = RemoteScenePreviewHub(lambda: None)
        hub.set_context("ctx", ("a",), True)
        task = asyncio.ensure_future(hub.capture(("a",), 5.0))
        await asyncio.sleep(0.05)
        hub.stop()
        return not_ready, await asyncio.wait_for(task, 1.0)

    not_ready, stopped = asyncio.run(scenario())
    assert not_ready == {} and stopped == {}
