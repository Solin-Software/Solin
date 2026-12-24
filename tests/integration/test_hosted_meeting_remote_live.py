"""The remote-control page (/<code>/r) against a real meeting runtime: approval, the view,
commands with role checks and a rate limit, scene pictures, removal."""

from __future__ import annotations

import asyncio
import json
import secrets
import threading
import time

import aiohttp
import pytest

from solin.core.hosted_meeting.binaries import Helper, find_helper
from solin.core.hosted_meeting.galene_server import GaleneServer
from solin.core.hosted_meeting.processes import free_tcp_port
from solin.core.hosted_meeting.remote_control import COMMAND_BURST
from solin.core.hosted_meeting.runtime import MeetingRuntime, MeetingRuntimeConfig
from solin.core.hosted_meeting.tokens import new_group_key

pytestmark = pytest.mark.skipif(find_helper(Helper.GALENE) is None, reason="Galene binary not available")

SLUG = "r7m4p2"
PASSWORD = "482913"


class FakeSolin:
    """Solin's side of /r: a view, commands it records, pictures it counts."""

    def __init__(self) -> None:
        self.state = {"media": {"ready": True, "collections": []}, "scenes": None, "timer": None}
        self.commands: list[tuple[str, dict]] = []
        self.picture_calls = 0
        self.slow = threading.Event()
        self.release = threading.Event()
        self._listeners: list = []

    def view(self) -> dict:
        return json.loads(json.dumps(self.state))

    async def command(self, family: str, payload: dict) -> dict:
        self.commands.append((family, payload))
        if payload.get("type") == "slow":
            self.slow.set()
            while not self.release.is_set():
                await asyncio.sleep(0.02)
        return {"ok": True, "error": None}

    async def thumbnails(self, items: list) -> dict:
        self.thumbnail_items = items
        return {item["thumbnailId"]: "data:image/jpeg;base64,/9j/AA==" for item in items
                if isinstance(item, dict) and "thumbnailId" in item}

    async def pictures(self) -> dict:
        self.picture_calls += 1
        return {"scene-1": "data:image/jpeg;base64,/9j/AA=="}

    def subscribe(self, callback):
        self._listeners.append(callback)
        return lambda: self._listeners.remove(callback)

    def change(self, **state) -> None:
        self.state.update(state)
        for listener in list(self._listeners):
            listener()


@pytest.fixture
def meeting(tmp_path):
    server = GaleneServer(tmp_path / "galene")
    server.start()
    key = new_group_key()
    server.layout.write_group(SLUG, key)
    devices: list[list[dict]] = []
    solin = FakeSolin()
    runtime = MeetingRuntime(
        MeetingRuntimeConfig(slug=SLUG, title="Test Hall", group_key=key, galene_port=server.port,
                             web_port=free_tcp_port(), bind_host="127.0.0.1", password=PASSWORD),
        on_devices=devices.append,
        remote=solin,
    )
    runtime.start()
    runtime.devices = devices  # type: ignore[attr-defined]
    runtime.solin = solin  # type: ignore[attr-defined]
    deadline = time.monotonic() + 10
    while not runtime.operator_connected and time.monotonic() < deadline:
        time.sleep(0.05)
    assert runtime.operator_connected, "the operator client never joined Galene"
    yield runtime
    runtime.stop()
    server.stop()


async def _staff(session, base, role, device, secret):
    ws = await session.ws_connect(f"{base}/{SLUG}/api/staff")
    await ws.send_str(json.dumps({"type": "hello", "role": role, "device": device, "secret": secret}))
    return ws


async def _next(ws, kind=None, timeout=5.0):
    while True:
        received = await asyncio.wait_for(ws.receive(), timeout)
        if received.type != aiohttp.WSMsgType.TEXT:
            raise ConnectionError("the meeting closed the connection")
        message = json.loads(received.data)
        if kind is None or message["type"] == kind:
            return message


async def _quiet(ws, kind, seconds):
    """True when no message of ``kind`` arrives within ``seconds``."""

    try:
        await _next(ws, kind, seconds)
    except (TimeoutError, ConnectionError):
        return True
    return False


async def _approved_remote(session, base, meeting, name="Phone"):
    device, secret = secrets.token_hex(16), secrets.token_hex(24)
    ws = await _staff(session, base, "remote", device, secret)
    await _next(ws, "login")
    await ws.send_str(json.dumps({"type": "login", "name": name, "password": PASSWORD,
                                  "keyKind": "secret", "key": secret}))
    await _next(ws, "pending")
    meeting.command("approve_staff", device).result(5)
    await _next(ws, "ready")
    return ws, device


def test_remote_device_is_approved_and_controls_solin(meeting):
    base = f"http://127.0.0.1:{meeting.config.web_port}"
    solin = meeting.solin

    async def scenario() -> dict:
        results: dict = {}
        async with aiohttp.ClientSession() as session:
            async with session.get(f"{base}/{SLUG}/r") as page:
                results["page"] = page.status
                results["page_text"] = await page.text()
            device, secret = secrets.token_hex(16), secrets.token_hex(24)
            ws = await _staff(session, base, "remote", device, secret)
            await _next(ws, "login")
            await ws.send_str(json.dumps({"type": "login", "name": "Phone", "password": PASSWORD,
                                          "keyKind": "secret", "key": secret}))
            await _next(ws, "pending")
            await asyncio.sleep(0.2)
            results["requests"] = [r["role"] for r in meeting.core.snapshot()["staffRequests"]]
            # Not approved yet: no command reaches Solin.
            await ws.send_str(json.dumps({"type": "remote", "id": "early", "family": "media",
                                          "payload": {"type": "stop"}}))
            results["early"] = (await _next(ws, "result"))["error"]["code"]
            meeting.command("approve_staff", device).result(5)
            await _next(ws, "ready")
            view = await _next(ws, "view")
            results["view"] = view
            results["persisted"] = sorted(d["role"] for d in meeting.devices[-1])
            results["staff"] = [s["role"] for s in meeting.core.snapshot()["staff"]]

            await ws.send_str(json.dumps({"type": "remote", "id": "c1", "family": "media",
                                          "payload": {"commandId": "x", "type": "stop"}}))
            results["result"] = await _next(ws, "result")

            # A change in Solin is pushed; the same view is not sent twice.
            solin.change(timer={"scheduleRevision": 3, "parts": [], "live": {"active": False}})
            results["pushed"] = (await _next(ws, "view"))["remote"]["timer"]["scheduleRevision"]
            solin.change()
            results["deduped"] = await _quiet(ws, "view", 0.6)

            # Too many commands at once.
            for i in range(COMMAND_BURST + 2):
                await ws.send_str(json.dumps({"type": "remote", "id": f"b{i}", "family": "timer",
                                              "payload": {"type": "stop_part"}}))
            codes = []
            for _ in range(COMMAND_BURST + 2):
                message = await _next(ws, "result")
                codes.append((message.get("error") or {}).get("code"))
            results["busy"] = codes.count("busy")

            # Pictures: taken once and shared; asking again too soon gets the same ones.
            await ws.send_str(json.dumps({"type": "pictures"}))
            first = await _next(ws, "pictures")
            await ws.send_str(json.dumps({"type": "pictures"}))
            second = await _next(ws, "pictures")
            results["pictures"] = (first["pictures"], second.get("early"), solin.picture_calls)

            # Media thumbnails the page lacks.
            await ws.send_str(json.dumps({"type": "thumbnails", "items": [
                {"collectionId": "c", "nodeId": "n", "thumbnailId": "t1"}]}))
            results["thumbnails"] = (await _next(ws, "thumbnails"))["thumbnails"]
            await ws.close()
        return results

    results = asyncio.run(scenario())
    assert results["page"] == 200 and "remote.js" in results["page_text"]
    assert results["requests"] == ["remote"]
    assert results["early"] == "forbidden"
    view = results["view"]
    assert view["role"] == "remote" and view["ended"] is False
    assert view["remote"]["media"]["ready"] is True and isinstance(view["now"], int)
    assert results["persisted"] == ["remote"] and results["staff"] == ["remote"]
    assert results["result"] == {"type": "result", "id": "c1", "ok": True, "error": None}
    assert solin.commands[0] == ("media", {"commandId": "x", "type": "stop"})
    assert results["pushed"] == 3 and results["deduped"] is True
    assert results["busy"] >= 2
    pictures, early, calls = results["pictures"]
    assert pictures == {"scene-1": "data:image/jpeg;base64,/9j/AA=="} and early is True and calls == 1
    assert results["thumbnails"] == {"t1": "data:image/jpeg;base64,/9j/AA=="}


def test_stage_and_moderator_devices_cannot_control_solin(meeting):
    base = f"http://127.0.0.1:{meeting.config.web_port}"

    async def scenario() -> list:
        codes = []
        async with aiohttp.ClientSession() as session:
            for role in ("stage", "moderator"):
                device, secret = secrets.token_hex(16), secrets.token_hex(24)
                ws = await _staff(session, base, role, device, secret)
                await _next(ws, "login")
                await ws.send_str(json.dumps({"type": "login", "name": role, "password": PASSWORD,
                                              "keyKind": "secret", "key": secret}))
                await _next(ws, "pending")
                meeting.command("approve_staff", device).result(5)
                await _next(ws, "ready")
                view = await _next(ws, "view")
                assert "remote" not in view
                await ws.send_str(json.dumps({"type": "remote", "id": "x", "family": "media",
                                              "payload": {"type": "stop"}}))
                codes.append((await _next(ws, "result"))["error"]["code"])
                await ws.send_str(json.dumps({"type": "pictures"}))
                assert await _quiet(ws, "pictures", 0.4)
                await ws.send_str(json.dumps({"type": "thumbnails", "items": [{"thumbnailId": "t"}]}))
                assert await _quiet(ws, "thumbnails", 0.4)
                await ws.close()
        return codes

    assert asyncio.run(scenario()) == ["forbidden", "forbidden"]
    assert meeting.solin.commands == [] and meeting.solin.picture_calls == 0


def test_a_removed_device_gets_no_answer_and_no_more_views(meeting):
    base = f"http://127.0.0.1:{meeting.config.web_port}"
    solin = meeting.solin

    async def scenario() -> dict:
        results: dict = {}
        async with aiohttp.ClientSession() as session:
            ws, device = await _approved_remote(session, base, meeting)
            await _next(ws, "view")
            await ws.send_str(json.dumps({"type": "remote", "id": "slow", "family": "media",
                                          "payload": {"type": "slow"}}))
            await asyncio.get_running_loop().run_in_executor(None, solin.slow.wait, 5)
            meeting.command("remove_device", device).result(5)
            results["removed"] = (await _next(ws, "removed"))["type"]
            solin.release.set()
            results["no_result"] = await _quiet(ws, "result", 0.5)
            results["devices"] = [d["role"] for d in meeting.devices[-1]]
        return results

    results = asyncio.run(scenario())
    assert results["removed"] == "removed"
    assert results["no_result"] is True
    assert results["devices"] == []


def test_without_solin_the_page_says_it_is_unavailable(meeting):
    base = f"http://127.0.0.1:{meeting.config.web_port}"
    meeting.set_remote_control(None)

    async def scenario() -> tuple:
        async with aiohttp.ClientSession() as session:
            ws, _device = await _approved_remote(session, base, meeting)
            view = await _next(ws, "view")
            await ws.send_str(json.dumps({"type": "remote", "id": "x", "family": "media",
                                          "payload": {"type": "stop"}}))
            code = (await _next(ws, "result"))["error"]["code"]
            await ws.close()
            return view["remote"], code

    remote, code = asyncio.run(scenario())
    assert remote is None and code == "unavailable"


# ── in a real browser ─────────────────────────────────────────────────────

from tests.integration.test_hosted_meeting_browser_live import CHROMIUM, Page, chromium  # noqa: E402,F401


def _playlist() -> dict:
    node = {"id": "song-1", "kind": "media", "title": "Song 76", "children": [], "color": None,
            "collapsed": False, "mediaKind": "audio", "durationMs": 200000, "thumbnailId": None,
            "available": True, "unavailableReason": None}
    return {"ready": True, "catalogRevision": 5,
            "collections": [{"id": "pl-1", "kind": "playlist", "title": "Songs", "subtitle": "",
                             "thumbnailId": None, "weekStart": None, "meetingType": None, "nodes": [node]}],
            "playback": {"state": "idle", "sessionId": None, "title": "", "mediaKind": None, "origin": None,
                         "canPause": False, "canResume": False, "canStop": False}}


@pytest.mark.integration
@pytest.mark.skipif(CHROMIUM is None, reason="Chromium not available")
def test_the_remote_page_in_a_real_browser(meeting, chromium):  # noqa: F811 (the imported fixture)
    """A phone's browser keeps its own key for /r: approved once, back after a reload without
    the password; a tap on Play reaches Solin as the LAN remote's play command."""

    base = f"http://127.0.0.1:{meeting.config.web_port}"
    solin = meeting.solin
    solin.state["media"] = _playlist()

    async def scenario() -> dict:
        report: dict = {}
        loop = asyncio.get_running_loop()
        async with aiohttp.ClientSession() as session:
            async with session.put(f"http://127.0.0.1:{chromium}/json/new?{base}/{SLUG}/r") as response:
                target = await response.json(content_type=None)
            ws = await session.ws_connect(target["webSocketDebuggerUrl"], max_msg_size=0)
            page = Page(ws)
            await page.wait("(document.getElementById('view-login') || {hidden: true}).hidden === false")
            await page.evaluate(f"document.getElementById('name').value = 'Phone';"
                                f"document.getElementById('password').value = {json.dumps(PASSWORD)};"
                                "document.getElementById('login-form').requestSubmit(); true")
            await page.wait("(document.getElementById('view-pending') || {hidden: true}).hidden === false")

            def request():
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    requests = meeting.core.snapshot()["staffRequests"]
                    if requests:
                        return requests[0]
                    time.sleep(0.1)
                return None

            pending = await loop.run_in_executor(None, request)
            assert pending and pending["role"] == "remote"
            device = pending["device"]
            await loop.run_in_executor(None, lambda: meeting.command("approve_staff", device).result(5))
            await page.wait("(document.getElementById('view-console') || {hidden: true}).hidden === false"
                            " && document.querySelectorAll('#collections .media-item').length === 1")
            report["key_kind"] = meeting.core.devices.get(device, time.time()).key_kind.value
            await page.evaluate("document.querySelector('#collections .media-item button').click(); true")
            await loop.run_in_executor(None, lambda: wait_for(lambda: solin.commands, 5))
            report["command"] = solin.commands[0] if solin.commands else None

            await page.evaluate("location.reload(); true")
            await asyncio.sleep(1.0)
            await page.wait("(document.getElementById('view-console') || {hidden: true}).hidden === false")
            report["login_after_reload"] = await page.evaluate(
                "(document.getElementById('view-login') || {hidden: true}).hidden === false")
            await ws.close()
        return report

    report = asyncio.run(scenario())
    assert report["key_kind"] == "ecdsa", report
    family, payload = report["command"]
    assert family == "media" and payload["type"] == "play", report
    assert payload["origin"] == {"source": "playlist", "collectionId": "pl-1", "nodeId": "song-1"}
    assert payload["catalogRevision"] == 5 and payload["commandId"]
    assert report["login_after_reload"] is False, report


def wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False
