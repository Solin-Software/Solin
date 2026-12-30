"""Exercise the two independent browser sockets over TCP without Galene or capture devices."""

import asyncio
import logging
from contextlib import asynccontextmanager
from functools import partial
from unittest.mock import patch

import aiohttp
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestServer

from solin.core.hosted_meeting import runtime
from solin.core.hosted_meeting.devices import (
    APPROVAL_LIFETIME_S,
    ApprovedDevice,
    KeyKind,
    StaffRole,
    secret_hash,
)
from solin.core.hosted_meeting.galene_client import GaleneUser
from solin.core.hosted_meeting.runtime import MeetingRuntime, MeetingRuntimeConfig
from solin.core.hub.processes import free_tcp_port

DEVICE = "private-device"
SECRET = "s" * 32
PEER = GaleneUser("private-source", "Guest", data={"device": DEVICE})


@asynccontextmanager
async def hall(*, approved=(), runtimes=None):
    async def media(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for message in ws:
            await ws.send_str(message.data)
        return ws

    app = web.Application()
    app.router.add_get("/ws", media)
    async with asyncio.timeout(10), TestServer(app) as server, aiohttp.ClientSession() as client:
        assert server.port
        config = MeetingRuntimeConfig(
            slug="b7rw5r",
            title="Test",
            group_key=b"key",
            galene_port=server.port,
            web_port=free_tcp_port(),
            page_texts=lambda *_: {},
            devices=tuple(device.to_json() for device in approved),
        )
        meeting = MeetingRuntime(config)
        if runtimes is not None:
            runtimes.append(meeting)
        base = f"http://127.0.0.1:{config.web_port}/{config.slug}"

        async def command(name, *args):
            return await asyncio.wrap_future(meeting.command(name, *args))

        async def events():
            ws = await client.ws_connect(base + "/api/events")
            await ws.send_json(dict(type="auth", device=DEVICE, secret=SECRET))
            assert (await ws.receive_json())["type"] == "hello"
            return ws

        async def staff(secret="", *, page="", autoping=True):
            ws = await client.ws_connect(base + "/api/staff", autoping=autoping)
            await ws.send_json(dict(type="hello", device="staff", role="moderator", secret=secret, page=page))
            return ws

        async def join(peer, page):
            socket = await client.ws_connect(base + "/ws")
            token = (await command("token_for", DEVICE, SECRET)).token
            for packet in (
                dict(type="handshake", id=peer.id),
                dict(type="join", kind="join", token=token, group=config.slug, data={"page": page}),
            ):
                await socket.send_json(packet)
                reply = await socket.receive_json()
                assert reply["type"] == packet["type"]
            assert reply["data"] == {"device": DEVICE}
            await command("on_galene_user", "add", peer)
            return socket

        with patch.object(meeting, "_operator_loop"):
            meeting.start()
            try:
                await command("request_join", DEVICE, SECRET, PEER.username)
                assert await command("admit", DEVICE)
                yield command, events, join, staff
            finally:
                await asyncio.to_thread(meeting.stop)


@asynccontextmanager
async def room(*, runtimes=None):
    async with hall(runtimes=runtimes) as (command, events, join, _):
        yield command, events, await join(PEER, "page")


async def receive(ws, kind):
    while True:
        message = await ws.receive_json()
        if message["type"] == kind:
            return message


async def prepare(command, events):
    ws = await events()
    assert not (await receive(ws, "next"))["value"]
    assert await command("prepare_group", [DEVICE])
    assignment = await receive(ws, "next")
    assert assignment["sources"] == [PEER.id]
    return ws, assignment["request"]


def test_pending_staff_reconnect_before_the_old_socket_closes():
    async def scenario():
        async with hall() as (command, _, _, staff):
            page = "a" * 32
            first = await staff(SECRET, page=page)
            assert (await first.receive_json())["type"] == "login"
            await first.send_json(dict(type="login", name="Hall", keyKind="secret", key=SECRET))
            assert (await first.receive_json())["type"] == "pending"
            requests = (await command("snapshot"))["staffRequests"]

            # Another tab, a missing page identifier or a different credential cannot take over.
            for other, secret in (("b" * 32, SECRET), ("", SECRET), (page, "wrong" * 8)):
                stranger = await staff(secret, page=other)
                assert (await stranger.receive_json())["type"] == "login"
                await stranger.close()

            current = await staff(SECRET, page=page)
            assert (await current.receive_json())["type"] == "pending"
            assert (await first.receive()).type == WSMsgType.CLOSE
            assert (await command("snapshot"))["staffRequests"] == requests
            await current.send_json(dict(type="command", name="lock_mics", args=[False]))
            await current.send_json(dict(type="ping"))
            assert (await current.receive_json())["type"] == "pong"
            assert await command("approve_staff", "staff")
            assert (await receive(current, "view"))["micsLocked"]
            await current.close()

    asyncio.run(scenario())


def test_only_verified_staff_connections_receive_views_and_revocation():
    async def scenario():
        async with hall() as (command, _, _, staff):
            first = await staff()
            assert (await first.receive_json())["type"] == "login"
            login = dict(type="login", name="Hall", keyKind="secret", key=SECRET)
            await first.send_json(login)
            assert (await first.receive_json())["type"] == "pending"
            assert await command("approve_staff", "staff")
            assert (await receive(first, "view"))["staff"] == [{"name": "Hall", "role": "moderator"}]

            other = await staff()
            assert (await other.receive_json())["type"] == "login"
            await other.send_json(login)
            assert (await other.receive_json())["type"] == "refused"
            assert not await command("approve_staff", "staff")

            second = await staff(SECRET)
            await receive(second, "ready")
            await first.send_json(dict(type="command", name="lock_mics", args=[False]))
            while (await receive(second, "view"))["micsLocked"]:
                pass
            assert await command("remove_device", "staff")
            for ws in (first, second):
                await receive(ws, "removed")
                assert (await ws.receive()).type == WSMsgType.CLOSE

    asyncio.run(scenario())


def test_offline_comment_revocation_closes_media_even_if_the_browser_ignores_it():
    async def scenario():
        async with room() as (command, events, media):
            ws = await events()
            await receive(ws, "next")
            await command("lock_mics", False)
            assert await command("call_on", DEVICE)
            grant = (await receive(ws, "called_on"))["grant"]
            offer = dict(type="offer", label=f"comment:{grant}", id="voice", sdp="m=audio 9")
            await media.send_json(offer)
            assert await media.receive_json() == offer | {"label": "camera"}
            await ws.close()
            # The echo server proves that the proxy itself closes the upstream.
            # The fake browser never handles the downstream revocation.
            assert await command("done", DEVICE)
            assert await receive(media, "close") == dict(type="close", id="voice")
            again = await events()
            await receive(again, "next")
            await media.send_json(offer)
            assert (await receive(media, "abort"))["id"] == "voice"
            await again.close()

    asyncio.run(scenario())


def test_commenter_learns_once_per_turn_that_the_hall_hears_them():
    async def scenario():
        runtimes: list[MeetingRuntime] = []
        async with room(runtimes=runtimes) as (command, events, media):
            meeting = runtimes[0]
            ws = await events()
            await receive(ws, "next")
            assert await command("call_on", DEVICE)
            grant = (await receive(ws, "called_on"))["grant"]
            offer = dict(type="offer", label=f"comment:{grant}", id="voice", sdp="m=audio 9")
            await media.send_json(offer)
            await media.receive_json()
            # Another stream's report is not this turn's.
            meeting.set_voice_heard(PEER.id, "other", True)
            meeting.set_voice_heard("other", "voice", True)
            await command("lock_mics", False)
            meeting.set_voice_heard(PEER.id, "voice", True)
            meeting.set_voice_heard(PEER.id, "voice", True)
            assert await command("done", DEVICE)
            seen = []
            while (message := await ws.receive_json())["type"] != "done":
                seen.append(message)
            assert seen == [dict(type="voice_heard", grant=grant)]

            # A microphone already open while unlocked is heard before the turn begins.
            await media.send_json(dict(type="offer", label="camera", id="open", sdp="m=audio 9"))
            await receive(media, "offer")
            meeting.set_voice_heard(PEER.id, "open", True)
            assert await command("call_on", DEVICE)
            grant = (await receive(ws, "called_on"))["grant"]
            assert (await receive(ws, "voice_heard"))["grant"] == grant
            await ws.close()

    asyncio.run(scenario())


def test_events_reconnect_revokes_publication_and_replays_assignment_and_stage(caplog):
    async def scenario():
        async with room() as (command, events, media):
            ws, request = await prepare(command, events)
            assert await command("set_stage_slots", [1], {1: DEVICE})
            assert (await receive(ws, "on_stage"))["request"] == request
            camera = dict(type="camera", source=PEER.id, request=request, state="ready", stream="first")
            offer = dict(type="offer", label="participant-1", id="first", sdp="m=video 9")
            await media.send_json(offer)
            assert (await media.receive_json())["type"] == "abort"
            await ws.send_json(camera)
            assert await receive(ws, "camera") == camera
            await media.send_json(offer)
            assert await media.receive_json() == offer
            await ws.close()
            assert await media.receive_json() == dict(type="close", id="first")
            again = await events()
            replay = await receive(again, "next")
            assert replay["request"] == request and replay["onStage"]
            assert replay["cameraState"] == "interrupted"
            await media.send_json(offer)
            assert (await media.receive_json())["type"] == "abort"
            await again.send_json(camera | {"request": "stale"})
            assert (await receive(again, "camera"))["state"] == "failed"
            await again.send_json(camera | {"stream": "second"})
            assert (await receive(again, "camera"))["state"] == "ready"
            await again.send_json(camera | {"state": "failed", "stream": "second"})
            await again.close()
            assert await command("end_part", {1: DEVICE}) == 1
            final = await events()
            assert not (await receive(final, "next"))["value"]
            await final.close()

    with caplog.at_level(logging.INFO, logger="solin.events"):
        asyncio.run(scenario())
    assert "room.camera.failed" in caplog.text and "room.part.events_disconnected" in caplog.text
    assert DEVICE not in caplog.text and PEER.id not in caplog.text and SECRET not in caplog.text


def test_media_reconnect_and_bounded_expiry_leave_unrelated_sockets_alone():
    async def scenario():
        async with room() as (command, events, media):
            ws, request = await prepare(command, events)
            assert await command("set_stage_slots", [1])
            await command("on_galene_user", "delete", PEER)
            assert not (await receive(ws, "next"))["sources"]
            await command("on_galene_user", "add", PEER)
            replay = await receive(ws, "next")
            assert replay["source"] == PEER.id and replay["request"] == request and replay["onStage"]
            audio = dict(type="offer", label="camera", id="voice", sdp="m=audio 9")
            await media.send_json(audio)
            assert await media.receive_json() == audio
            other = await events()
            assert (await receive(other, "next"))["request"] == request
            await other.close()
            with patch.object(runtime, "_PART_RECONNECT_GRACE_S", 0):
                await command("on_galene_user", "delete", PEER)
                assert await media.receive_json() == dict(type="close", id="voice")
                assert not (await receive(ws, "next"))["sources"]
                assert not (await receive(ws, "next"))["value"]
            await command("on_galene_user", "add", PEER)
            assert not (await command("snapshot"))["next"]
            await ws.close()

    asyncio.run(scenario())


def test_end_part_closes_only_the_original_stage_publications_even_with_unlocked_mics():
    async def scenario():
        async with room() as (command, events, media):
            ws, request = await prepare(command, events)
            await command("lock_mics", False)
            assert await command("set_stage_slots", [1])
            await ws.send_json(
                dict(type="camera", source=PEER.id, request=request, state="ready", stream="v")
            )
            assert (await receive(ws, "camera"))["state"] == "ready"
            for offer in (
                dict(type="offer", label="participant-1", id="v", sdp="m=video 9"),
                dict(type="offer", label="camera", id="a", sdp="m=audio 9"),
            ):
                await media.send_json(offer)
                assert await media.receive_json() == offer
            await ws.send_json(dict(type="camera", source=PEER.id, request=request, state="off", stream="v"))
            assert await media.receive_json() == dict(type="close", id="v")
            assert await command("end_part", {1: "someone-else"}) == 0
            assert (await command("snapshot"))["stageSlots"] == [1]
            assert await command("end_part", {1: DEVICE}) == 1
            assert await media.receive_json() == dict(type="close", id="a")
            await ws.close()

    asyncio.run(scenario())


def test_overlapping_events_recovery_replaces_only_the_old_publication():
    async def scenario():
        async with room() as (command, events, media):
            ws, request = await prepare(command, events)
            camera = dict(type="camera", source=PEER.id, request=request, state="ready", stream="first")
            await ws.send_json(camera)
            assert await receive(ws, "camera") == camera
            again = await events()
            assert (await receive(again, "next"))["request"] == request
            await again.send_json(camera | {"stream": "new"})
            assert (await receive(again, "camera"))["state"] == "ready"
            await ws.close()
            offer = dict(type="offer", label="participant-1", id="new", sdp="m=video 9")
            await media.send_json(offer)
            assert await media.receive_json() == offer
            await again.close()
            assert await media.receive_json() == dict(type="close", id="new")

    asyncio.run(scenario())


def test_a_page_replaces_only_its_own_stale_connection():
    """A phone that changes networks returns before the hall notices the old socket is dead."""
    moved = GaleneUser("moved-source", "Guest", data={"device": DEVICE})
    tab = GaleneUser("tab-source", "Guest", data={"device": DEVICE})

    async def scenario():
        async with hall() as (command, events, join, _):
            stale = await join(PEER, "page")
            ws, request = await prepare(command, events)
            assert await command("set_stage_slots", [1])
            camera = dict(type="camera", source=PEER.id, request=request, state="ready", stream="old")
            await ws.send_json(camera)
            assert (await receive(ws, "camera"))["state"] == "ready"

            other = await join(tab, "another-page")
            await ws.send_json(camera | {"source": tab.id, "stream": "copy"})
            assert (await receive(ws, "camera"))["state"] == "failed"
            assert (await command("snapshot"))["next"][0]["cameraStream"] == "old"

            fresh = await join(moved, "page")
            while (await stale.receive()).type not in (WSMsgType.CLOSE, WSMsgType.CLOSED):
                pass
            (row,) = (await command("snapshot"))["next"]
            assert row["galeneIds"] == sorted([moved.id, tab.id]) and row["onStage"]
            await ws.send_json(camera | {"source": moved.id, "stream": "new"})
            assert (await receive(ws, "camera"))["state"] == "ready"
            offer = dict(type="offer", label="participant-1", id="new", sdp="m=video 9")
            await fresh.send_json(offer)
            assert await fresh.receive_json() == offer
            # Galene confirms the retired client only later.
            await command("on_galene_user", "delete", PEER)
            assert (await command("snapshot"))["next"][0]["cameraStream"] == "new"
            assert not other.closed
            await ws.close()

    asyncio.run(scenario())


def test_a_replaced_connection_ends_the_speaking_turn_in_the_hall():
    async def scenario():
        async with hall() as (command, events, join, _):
            ws = await events()
            await receive(ws, "next")
            stale = await join(PEER, "page")
            assert await command("call_on", DEVICE)
            fresh = await join(GaleneUser("moved-source", "Guest", data={"device": DEVICE}), "page")
            snapshot = await command("snapshot")
            assert not snapshot["live"] and snapshot["connected"] == 1
            await stale.close()
            await fresh.close()

    asyncio.run(scenario())


async def watch_staff_video(client, page, token):
    address = str(page._response.url).replace("/api/staff", "/ws")
    media = await client.ws_connect(address)
    await media.send_json(dict(type="handshake", id="staff-source"))
    await media.receive_json()
    await media.send_json(dict(type="join", kind="join", token=token, group="b7rw5r"))
    return media


def test_expiry_closes_staff_and_video_sockets_in_an_idle_room():
    async def scenario():
        now = 1_000_000.0
        # Keep the last fraction of the approval lifetime frozen until both sockets are ready.
        device = ApprovedDevice(
            "staff",
            StaffRole.MODERATOR,
            "Hall",
            KeyKind.SECRET,
            secret_hash(SECRET),
            approved_at=now - APPROVAL_LIFETIME_S + 0.25,
        )
        with patch.object(runtime, "MeetingCore", partial(runtime.MeetingCore, clock=lambda: now)):
            async with hall(approved=[device]) as (command, _, _, staff), aiohttp.ClientSession() as client:
                page = await staff(SECRET)
                await receive(page, "ready")
                await page.send_json(dict(type="video"))
                token = (await receive(page, "video"))["token"]
                media = await watch_staff_video(client, page, token)
                assert (await media.receive_json())["type"] == "join"
                now = device.expires_at
                await receive(page, "removed")
                assert (await media.receive()).type in (WSMsgType.CLOSE, WSMsgType.CLOSED)
                assert (await page.receive()).type in (WSMsgType.CLOSE, WSMsgType.CLOSED)
                assert not (await command("snapshot"))["staff"]

    asyncio.run(scenario())


def test_staff_video_needs_approval_and_ends_with_it():
    async def scenario():
        async with hall() as (command, _, _, staff), aiohttp.ClientSession() as client:
            page = await staff(autoping=False)
            assert (await page.receive_json())["type"] == "login"
            # Ignored before approval: the next answer is the login's.
            await page.send_json(dict(type="video"))
            await page.send_json(dict(type="login", name="Hall", keyKind="secret", key=SECRET))
            assert (await page.receive_json())["type"] == "pending"
            await page.send_json(dict(type="video"))
            # The operator command runs independently of this socket. A pong must be
            # the next reply once the server has ignored the pending video request.
            await page.ping()
            assert (await page.receive()).type == WSMsgType.PONG
            assert await command("approve_staff", "staff")
            assert (await page.receive_json())["type"] == "ready"
            await page.send_json(dict(type="video"))
            token = (await receive(page, "video"))["token"]
            media = await watch_staff_video(client, page, token)
            assert (await media.receive_json())["type"] == "join"
            # Watching never allows publishing.
            await media.send_json(dict(type="offer", id="mine", label="camera", sdp="m=audio 9"))
            assert await media.receive_json() == {"type": "abort", "id": "mine"}
            assert (await command("snapshot"))["attendees"][0]["connected"] is False

            # Removing the device ends its video, even while its staff connection is down.
            await page.close()
            while (await command("snapshot"))["staff"]:
                await asyncio.sleep(0.01)
            assert not media.closed
            assert await command("remove_device", "staff")
            assert (await media.receive()).type in (WSMsgType.CLOSE, WSMsgType.CLOSED)
            # The token it still holds opens nothing.
            again = await watch_staff_video(client, page, token)
            assert (await again.receive()).type in (WSMsgType.CLOSE, WSMsgType.CLOSED)

    asyncio.run(scenario())
