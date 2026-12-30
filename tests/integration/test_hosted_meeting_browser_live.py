"""The attendee page in a real browser, with a real Galene and the hall's bridge.

Headless Chromium pages (fake camera and microphone) join through the meeting web
server: Ana, made a part-holder, turns her camera on; Bruno only watches. The hall's
``bridge receive --video-ports`` must put Ana's camera in video slot 1, while Bruno's
page gets her voice as audio only, never her camera, and keeps the main video for the
program. Then four cameras enter private preview together.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import aiohttp
import pytest

from solin.core.hosted_meeting import participant_video
from solin.core.hosted_meeting.galene_client import GaleneUser
from solin.core.hosted_meeting.galene_server import GaleneServer
from solin.core.hosted_meeting.runtime import MeetingRuntime, MeetingRuntimeConfig
from solin.core.hosted_meeting.tokens import OBSERVE, PRESENT, new_group_key, sign_token
from solin.core.hub.binaries import Helper, find_bridge, find_helper
from solin.core.hub.processes import free_tcp_port
from solin.features.room.pages import page_texts

CHROMIUM = (
    os.getenv("SOLIN_TEST_CHROMIUM")
    or shutil.which("chromium")
    or shutil.which("chromium-browser")
    or shutil.which("google-chrome")
)

pytestmark = [
    pytest.mark.skipif(
        find_helper(Helper.GALENE) is None or find_bridge() is None,
        reason="Galene and solin-galene-bridge binaries not available",
    ),
    pytest.mark.skipif(CHROMIUM is None, reason="Chromium not available"),
    # `receive` opens a playback device, which hosted CI runners lack.
    pytest.mark.skipif(
        bool(os.environ.get("CI")) and not os.environ.get("SOLIN_TEST_NATIVE_SIDECAR"),
        reason="needs an audio device",
    ),
]

SLUG = "b7rw5r"
PASSWORD = "246810"
STAFF_NAME = "Irmão Lima"


def wait_for(predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.1)
    return None


class Page:
    """One Chromium tab driven over the DevTools protocol."""

    def __init__(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        self._ws = ws
        self._ids = itertools.count(1)

    async def command(self, method: str, **params):
        message_id = next(self._ids)
        await self._ws.send_json({"id": message_id, "method": method, "params": params})
        while True:
            reply = json.loads((await self._ws.receive(timeout=15)).data)
            if reply.get("id") == message_id:
                assert "error" not in reply, reply
                return reply["result"]

    async def evaluate(self, expression: str):
        result = await self.command(
            "Runtime.evaluate", expression=expression, awaitPromise=True, returnByValue=True
        )
        if "exceptionDetails" in result:
            raise AssertionError(f"{expression}: {result['exceptionDetails']}")
        return result["result"].get("value")

    async def wait(self, expression: str, timeout: float = 15.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = await self.evaluate(expression)
            if value:
                return value
            await asyncio.sleep(0.2)
        raise AssertionError(f"timed out waiting for {expression}")


async def open_page(
    session: aiohttp.ClientSession, chromium: int, url: str
) -> tuple[Page, aiohttp.ClientWebSocketResponse]:
    async with session.put(f"http://127.0.0.1:{chromium}/json/new?{url.replace('#', '%23')}") as response:
        target = await response.json(content_type=None)
    ws = await session.ws_connect(target["webSocketDebuggerUrl"], max_msg_size=0)
    return Page(ws), ws


@pytest.fixture
def chromium(tmp_path):
    assert CHROMIUM is not None
    # Snap Chromium can only use a profile under its own common directory.
    base = Path.home() / "snap" / "chromium" / "common" if (CHROMIUM or "").startswith("/snap/") else None
    profile = (base or tmp_path) / f"solin-meeting-test-{secrets.token_hex(4)}"
    profile.mkdir(parents=True)
    process = subprocess.Popen(  # noqa: S603 - test browser
        [
            CHROMIUM,
            "--headless=new",
            "--disable-background-networking",
            "--disable-component-update",
            "--disable-sync",
            "--disable-default-apps",
            "--no-default-browser-check",
            "--disable-extensions",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
            f"--user-data-dir={profile}",
            "--remote-debugging-port=0",
            "--use-fake-ui-for-media-stream",
            "--use-fake-device-for-media-stream",
            "--autoplay-policy=no-user-gesture-required",
            "--no-first-run",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    port: list[int] = []

    def scan() -> None:
        assert process.stderr is not None
        for line in process.stderr:
            match = re.search(r"DevTools listening on ws://[^:]+:(\d+)/", line)
            if match and not port:
                port.append(int(match.group(1)))

    threading.Thread(target=scan, daemon=True).start()
    assert wait_for(lambda: port, 20), "Chromium did not start its DevTools endpoint"
    yield port[0]
    # Snap Chromium runs confined and cannot be signalled from here: ask it to quit.
    asyncio.run(_close_browser(port[0]))
    try:
        process.wait(10)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(PermissionError):
            process.kill()
    shutil.rmtree(profile, ignore_errors=True)


async def _close_browser(port: int) -> None:
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(f"http://127.0.0.1:{port}/json/version") as response:
                endpoint = (await response.json(content_type=None))["webSocketDebuggerUrl"]
            ws = await session.ws_connect(endpoint)
            await ws.send_str(json.dumps({"id": 1, "method": "Browser.close"}))
            await ws.close()
    except (aiohttp.ClientError, KeyError, OSError):
        pass


@pytest.fixture
def meeting(tmp_path, request):
    server = GaleneServer(tmp_path / "galene")
    request.addfinalizer(server.stop)
    server.start()
    key = new_group_key()
    server.layout.write_group(SLUG, key)
    snapshots: list[dict] = []
    runtime = MeetingRuntime(
        MeetingRuntimeConfig(
            slug=SLUG,
            title="Browser Hall",
            group_key=key,
            galene_port=server.port,
            web_port=free_tcp_port(),
            page_texts=page_texts,
            bind_host="127.0.0.1",
            password=PASSWORD,
        ),
        on_snapshot=snapshots.append,
    )
    request.addfinalizer(runtime.stop)
    runtime.start()
    assert wait_for(lambda: runtime.operator_connected), "the operator client never joined Galene"
    runtime.snapshots = snapshots  # type: ignore[attr-defined]
    runtime.group_key = key  # type: ignore[attr-defined]
    runtime.galene_port = server.port  # type: ignore[attr-defined]
    return runtime


@pytest.fixture
def slot_listeners(request) -> list[socket.socket]:
    """Reserve distinct private ports for every bridge slot."""
    sockets = []
    for _ in participant_video.SLOT_PORTS:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        request.addfinalizer(sock.close)
        sock.bind(("127.0.0.1", 0))
        sock.settimeout(0.5)
        sockets.append(sock)
    return sockets


@pytest.fixture
def bridge_events(meeting, slot_listeners, request) -> list[dict]:
    """Run the hall's receiving bridge and collect what it reports."""
    audience = f"https://solin.invalid/group/{SLUG}/"
    receiver = subprocess.Popen(  # noqa: S603 - test helper
        [
            str(find_bridge()),
            "receive",
            "--ws",
            f"ws://127.0.0.1:{meeting.galene_port}/ws",
            "--group",
            SLUG,
            "--token",
            sign_token(
                meeting.group_key,
                username="Solin hall",
                audience=audience,
                permissions=OBSERVE,
                ttl_seconds=600,
            ),
            "--ignore-user",
            "Solin program",
            "--video-ports",
            ",".join(str(sock.getsockname()[1]) for sock in slot_listeners),
            "--gain",
            "0",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )

    def stop() -> None:
        receiver.terminate()
        receiver.wait(5)

    request.addfinalizer(stop)
    events: list[dict] = []

    def pump() -> None:
        assert receiver.stdout is not None
        for line in receiver.stdout:
            if line.startswith("{"):
                events.append(json.loads(line))

    threading.Thread(target=pump, daemon=True).start()
    return events


class PhoneNetwork:
    """A TCP path that can vanish: the page sees its sockets die, the hall sees only silence."""

    def __init__(self, target: int) -> None:
        self._target = target
        self.meeting_down = False  # the hub still answers, but not for the meeting
        self._writers: list[asyncio.StreamWriter] = []
        self._abandoned: list[asyncio.StreamWriter] = []

    async def __aenter__(self) -> PhoneNetwork:
        self._server = await asyncio.start_server(self._accept, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *_: object) -> None:
        self._server.close()
        for writer in self._writers + self._abandoned:
            writer.close()

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self.meeting_down:
            healthy = (await reader.readuntil(b"\r\n\r\n")).startswith(b"GET /healthz ")
            status = "200 OK" if healthy else "503 Service Unavailable"
            writer.write(f"HTTP/1.1 {status}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())
            await writer.drain()
            writer.close()
            return
        hall_reader, hall_writer = await asyncio.open_connection("127.0.0.1", self._target)
        self._writers.append(writer)

        async def pump(source: asyncio.StreamReader, sink: asyncio.StreamWriter) -> None:
            with contextlib.suppress(ConnectionError):
                while data := await source.read(65536):
                    if writer not in self._abandoned:
                        sink.write(data)
                        await sink.drain()

        await asyncio.gather(pump(reader, hall_writer), pump(hall_reader, writer))
        if writer not in self._abandoned:
            hall_writer.close()
            writer.close()

    def silence(self) -> None:
        """Nothing gets through any more, and neither end is told."""
        self._abandoned += self._writers

    def switch(self) -> None:
        self.silence()
        for writer in self._writers:
            writer.transport.abort()
        self._writers = []


def test_part_holder_camera_reaches_the_hall_and_not_the_attendees(
    meeting, chromium, slot_listeners, bridge_events
):
    slot_listener = slot_listeners[0]
    base = f"http://127.0.0.1:{meeting.config.web_port}/{SLUG}"

    def lobby_device(name: str) -> str | None:
        snapshot = meeting.snapshots[-1] if meeting.snapshots else {}
        return next((a["device"] for a in snapshot.get("lobby", []) if a["name"] == name), None)

    async def scenario() -> dict:
        report: dict = {}
        async with aiohttp.ClientSession() as session:

            async def join(page: Page, name: str, *, typed_password: bool = True) -> str:
                await page.wait(
                    "document.readyState === 'complete' && (document.getElementById('view-name') || {hidden: true}).hidden === false"
                )
                if not typed_password:
                    # A link with the password after '#': the field is filled in and hidden,
                    # and the address bar no longer shows it.
                    report["link_password"] = await page.evaluate(
                        "[document.getElementById('password').hidden, location.hash]"
                    )
                await page.evaluate(
                    f"document.getElementById('name').value = {json.dumps(name)};"
                    + (
                        f"document.getElementById('password').value = {json.dumps(PASSWORD)};"
                        if typed_password
                        else ""
                    )
                    + "document.getElementById('count-plus').click();"
                    "document.getElementById('name-form').requestSubmit(); true"
                )
                loop = asyncio.get_running_loop()
                device = await loop.run_in_executor(None, lambda: wait_for(lambda: lobby_device(name), 15))
                assert device, f"{name} never reached the lobby"
                await loop.run_in_executor(None, lambda: meeting.command("admit", device).result(5))
                await page.wait("sc !== null && sc.socket && sc.socket.readyState === 1 && !!sc.id")
                return device

            ana, ana_ws = await open_page(session, chromium, base)
            bruno, bruno_ws = await open_page(session, chromium, f"{base}#{PASSWORD}")
            # Open all tabs before any one of them persists its device identity.
            others = [await open_page(session, chromium, base) for _ in range(2)]
            for page in [bruno, *(page for page, _ in others)]:
                await page.wait("document.readyState === 'complete' && !!document.getElementById('name')")
            ana_device = await join(ana, "Ana")
            bruno_device = await join(bruno, "Bruno", typed_password=False)
            assert await bruno.evaluate("upMic === null && upCam === null")

            loop = asyncio.get_running_loop()

            def stage(*slots: int) -> None:
                assert meeting.command("set_stage_slots", list(slots)).result(5)

            await loop.run_in_executor(
                None, lambda: meeting.command("set_part_holder", ana_device, True).result(5)
            )
            await ana.wait("partHolder")
            assert await ana.evaluate("!upMic && !upCam && !present")
            assert await asyncio.wrap_future(meeting.command("prepare_group", [ana_device]))
            await ana.wait("nextSlot === 1 && $('part-cam').checkVisibility() && !$('part-cam').disabled")
            assert await ana.evaluate("!upMic && !upCam && $('part-mic').hidden && !$('decline')")
            # A participant can speak without video, but only after tapping the microphone.
            await loop.run_in_executor(None, lambda: stage(1))
            await ana.wait("onStage && $('part-mic').checkVisibility()")
            assert await ana.evaluate("!micAttempt && !upMic && !camAttempt && !upCam")
            await ana.evaluate("$('part-mic').click()")
            await ana.wait("!!upMic")
            await bruno.wait("voices.size === 1")
            await loop.run_in_executor(None, lambda: stage())
            await ana.wait("!onStage && !upMic")
            await bruno.wait("voices.size === 0")
            await ana.evaluate("$('part-cam').click()")
            await ana.wait("upCam?.pc.connectionState === 'connected'")
            assert await ana.evaluate("$('part-cam').checkVisibility() && !$('part-cam').disabled")
            report["stream"] = await ana.evaluate("upCam.id")
            report["source"] = await ana.evaluate("sc.id")
            report["ana_next"] = await ana.evaluate(
                "[upMic === null, document.getElementById('status-line').textContent === T.nextUp]"
            )
            report["ana_camera"] = await ana.evaluate(
                "(() => { const s = camStream.getVideoTracks()[0].getSettings(); return [s.width, s.height, upCam.label]; })()"
            )
            # Ana sees her own camera in a corner while it is open.
            await ana.wait(
                "(v => !v.hidden && v.srcObject === camStream && v.videoWidth > 0)(document.getElementById('self-view'))"
            )
            # Her scene on air: the microphone opens; off air, it closes and the camera stays.
            await loop.run_in_executor(None, lambda: stage(1))
            await ana.wait("onStage && upMic !== null")
            await loop.run_in_executor(None, lambda: stage())
            await ana.wait("!onStage && upMic === null")
            report["ana_camera_off_air"] = await ana.evaluate("upCam !== null")
            await loop.run_in_executor(None, lambda: stage(1))
            await ana.wait("upMic !== null")

            # Bruno: Ana's voice as a hidden <audio>; the main video untouched (no program here).
            await bruno.wait("voices.size === 1")
            report["bruno_audio"] = await bruno.evaluate(
                "[...voices.values()].map(a => ({hidden: a.hidden, audio: a.srcObject.getAudioTracks().length,"
                " video: a.srcObject.getVideoTracks().length}))"
            )
            report["bruno_program_src"] = await bruno.evaluate(
                "document.getElementById('program').srcObject === null"
            )
            assert await asyncio.to_thread(
                wait_for, lambda: any(e.get("event") == "video" for e in bridge_events)
            ), bridge_events
            report["bruno_down_labels"] = await bruno.evaluate(
                "Object.values(sc.down).map(s => ({label: s.label, user: s.username,"
                " kinds: s.stream ? s.stream.getTracks().map(t => t.kind) : []}))"
            )
            # Called on, Bruno's phone mutes the meeting's sound (no echo without headphones);
            # Ana, a part-holder, keeps hearing the hall and is asked for headphones instead.
            await loop.run_in_executor(None, lambda: meeting.command("call_on", bruno_device).result(5))
            await bruno.wait("!!speakingGrant")
            report["bruno_live_sound"] = await bruno.evaluate(
                "[document.getElementById('program').muted, [...voices.values()].every(a => a.muted)]"
            )
            # Several may comment at once: calling on Ana leaves Bruno the floor.
            await loop.run_in_executor(None, lambda: meeting.command("call_on", ana_device).result(5))
            await ana.wait("!!speakingGrant")
            report["both_live"] = bool(
                await loop.run_in_executor(
                    None,
                    lambda: wait_for(
                        lambda: sorted(meeting.snapshots[-1]["live"]) == sorted([ana_device, bruno_device]), 5
                    ),
                )
            )
            report["ana_live_sound"] = await ana.evaluate(
                "[document.getElementById('program').muted, document.getElementById('live-note').textContent === T.useHeadphones]"
            )
            await loop.run_in_executor(None, lambda: meeting.command("done", bruno_device).result(5))
            await bruno.wait("!speakingGrant")
            report["bruno_after_sound"] = await bruno.evaluate(
                "[document.getElementById('program').muted, [...voices.values()].some(a => a.muted)]"
            )
            # End part: camera and microphone close, the tags drop, the self view goes.
            await loop.run_in_executor(None, lambda: meeting.command("done", ana_device).result(5))
            await loop.run_in_executor(None, lambda: meeting.command("end_part").result(5))
            await ana.wait("!partHolder && nextSlot === 0 && upCam === null && upMic === null")
            report["ana_self_view_after_end"] = await ana.evaluate(
                "(v => [v.hidden, v.srcObject])(document.getElementById('self-view'))"
            )
            participants = [ana, bruno, *(page for page, _ in others)]
            devices = [ana_device, bruno_device]
            for (page, _), name in zip(others, ("Carla", "Daniel"), strict=True):
                devices.append(await join(page, name))
            assert await asyncio.to_thread(wait_for, lambda: meeting.snapshots[-1]["connected"] == 4)
            assert await asyncio.wrap_future(meeting.command("prepare_group", devices))
            expected = {}
            for slot, page in enumerate(participants, 1):
                await page.wait(
                    f"nextSlot === {slot} && $('part-cam').checkVisibility() && !$('part-cam').disabled"
                )
                await page.evaluate("$('part-cam').click()")
                expected[slot] = await page.wait("upCam && [sc.id, upCam.id]")

            def active_sources() -> dict[int, list[str]]:
                return {
                    event["slot"]: [event["source"], event["id"]]
                    for event in bridge_events
                    if event.get("event") == "video" and event["state"] == "started"
                }

            assert await asyncio.to_thread(wait_for, lambda: active_sources() == expected), bridge_events
            for page in participants:
                assert await page.evaluate(
                    "!!upCam && !upMic && !Object.values(sc.down).some(s => s.label.startsWith('participant-'))"
                )
            await asyncio.wrap_future(meeting.command("end_part"))
            for page in participants:
                await page.wait("!upCam && !upMic && !nextSlot")
            for ws in (ana_ws, bruno_ws, *(ws for _, ws in others)):
                await ws.close()
        return report

    report = asyncio.run(scenario())
    packets = []
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and len(packets) < 20:
        try:
            packets.append(slot_listener.recv(2048))
        except TimeoutError:
            continue

    video_events = [e for e in bridge_events if e.get("event") == "video"]
    assert video_events and video_events[0]["slot"] == 1 and video_events[0]["user"] == "Ana", bridge_events
    assert len(packets) >= 20, f"only {len(packets)} RTP packets reached slot 1"
    assert all(p[1] & 0x7F == 96 for p in packets)  # rewritten to the slot's payload type
    for sock in slot_listeners[1:]:
        assert sock.recv(2048)[1] & 0x7F == 96
    assert report["link_password"] == [True, ""], report
    assert video_events[0]["source"] == report["source"]
    assert video_events[0]["id"] == report["stream"]
    assert report["ana_next"] == [True, True], report
    assert report["ana_camera_off_air"] is True, report
    assert report["both_live"] is True, report
    assert report["bruno_live_sound"] == [True, True], report
    assert report["bruno_after_sound"] == [False, False], report
    assert report["ana_live_sound"] == [False, True], report
    assert report["ana_camera"] == [640, 360, "participant-1"], report  # 360p, labelled with its slot
    assert report["ana_self_view_after_end"] == [True, None], report
    assert report["bruno_audio"] == [{"hidden": True, "audio": 1, "video": 0}], report
    assert report["bruno_program_src"] is True, report
    assert [d["label"] for d in report["bruno_down_labels"]] == ["camera"], report  # Ana's mic only
    assert participant_video.FFMPEG_OPTIONS  # the slot contract the bridge writes to


def test_camera_consent_follows_the_assignment_across_interruptions(meeting, chromium):
    """Exercise the two independent sockets, real tracks, denial and late permission replies."""
    url = f"http://127.0.0.1:{meeting.config.web_port}/{SLUG}"

    async def scenario() -> None:
        async with aiohttp.ClientSession() as session:
            page, ws = await open_page(session, chromium, url)
            await page.wait("document.getElementById('view-name')?.hidden === false")
            # Admit before the lobby response reaches the page. It cannot have
            # received the admission event on its as-yet unopened events socket.
            await page.evaluate("""
                const request = window.fetch;
                let deliverJoin;
                window.fetch = async (...args) => {
                  const response = await request(...args);
                  if (args[0].endsWith('/join')) await new Promise(resolve => { deliverJoin = resolve; });
                  return response;
                };
            """)
            await page.evaluate(
                f"$('name').value = 'Ana'; $('password').value = '{PASSWORD}'; $('name-form').requestSubmit()"
            )
            device = await page.evaluate("me.device")
            assert await asyncio.to_thread(wait_for, lambda: meeting.snapshots[-1]["lobby"])
            assert await asyncio.wrap_future(meeting.command("admit", device))
            await page.wait("!!deliverJoin")
            await page.evaluate("deliverJoin(); window.fetch = request")
            assert await asyncio.to_thread(wait_for, lambda: meeting.snapshots[-1]["connected"])
            await page.evaluate("""
                const capture = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
                let requests = 0;
                navigator.mediaDevices.getUserMedia = options => {
                  requests++;
                  if (options.video && requests === 1) return Promise.reject(new DOMException('', 'NotAllowedError'));
                  return capture(options);
                };
            """)
            assert await asyncio.wrap_future(meeting.command("prepare_group", [device]))
            await page.wait("$('part-cam').checkVisibility() && !$('part-cam').disabled")
            assert await page.evaluate("requests === 0")
            await page.evaluate("const assignment = partRequest; $('part-cam').click()")
            await page.wait("$('part-note').textContent.includes(T.noCam)")
            assert await page.evaluate("!upCam && !$('part-cam').disabled")
            await page.evaluate("events.close()")
            await page.wait("sourceAuthorized() && partRequest === assignment")
            assert await page.evaluate("requests === 1 && !upCam")

            assert await asyncio.wrap_future(meeting.command("set_stage_slots", [1]))
            await page.wait("onStage && !$('part-mic').disabled")
            for width, height in [(320, 568), (640, 360)]:
                await page.command(
                    "Emulation.setDeviceMetricsOverride",
                    width=width,
                    height=height,
                    deviceScaleFactor=1,
                    mobile=True,
                )
                assert await page.evaluate("""
                    ['part-cam', 'part-mic'].every(id => {
                      const r = $(id).getBoundingClientRect();
                      return r.top >= 0 && r.bottom <= innerHeight && r.left >= 0 && r.right <= innerWidth &&
                        r.height >= 44 && $(id).contains(document.elementFromPoint(r.x + r.width/2, r.y + r.height/2));
                    })
                """)
            await page.evaluate("$('part-mic').click(); $('part-cam').click()")
            connected = (
                "upCam?.pc.connectionState === 'connected' && upMic?.pc.connectionState === 'connected'"
            )
            await page.wait(connected)
            # Each channel failure stops both local captures. A valid replay may resume
            # the same assignment with new publications, without cancelling its spotlight.
            for disconnect in ("events.close()", "sc.close()", "events.close(); sc.close()"):
                await page.evaluate(f"""
                    window.previous = {{ video: upCam.id, audio: upMic.id, tracks: [...camStream.getTracks(), ...micStream.getTracks()] }};
                    {disconnect}
                """)
                await page.wait("previous.tracks.every(track => track.readyState === 'ended')")
                await page.wait(connected)
                assert await page.evaluate(
                    "onStage && partRequest === assignment && upCam.id !== previous.video && upMic.id !== previous.audio"
                )
                stream = await page.evaluate("upCam.id")
                assert await asyncio.to_thread(
                    wait_for,
                    lambda stream=stream: any(
                        a["cameraStream"] == stream and a["onStage"] for a in meeting.snapshots[-1]["next"]
                    ),
                )

            await page.evaluate(
                "const voice = upMic, lastVideo = camStream.getVideoTracks()[0]; $('part-cam').click()"
            )
            assert await page.evaluate(
                "onStage && upMic === voice && lastVideo.readyState === 'ended' && !upCam && !$('self-view').srcObject"
            )
            await page.evaluate("$('part-cam').click()")
            await page.wait(connected)
            assert await page.evaluate("upMic === voice")
            await page.evaluate(
                "$('part-cam').click(); $('part-mic').click(); const before = requests; sc.close()"
            )
            await page.wait("sourceAuthorized() && present && onStage")
            assert await page.evaluate("requests === before && !upCam && !upMic")

            # Resolve a real capture after the assignment was replaced. Even a new
            # assignment in the exact same slot must never receive that stream.
            await page.evaluate("""
                let releasePrompt, late;
                navigator.mediaDevices.getUserMedia = async options => {
                  late = await capture(options);
                  await new Promise(resolve => { releasePrompt = resolve; });
                  return late;
                };
                $('part-cam').click()
            """)
            await page.wait("!!releasePrompt")
            assert await asyncio.wrap_future(meeting.command("prepare_group", [device]))
            await page.wait("nextSlot === 1 && partRequest !== assignment && !$('part-cam').disabled")
            await page.evaluate("releasePrompt()")
            await page.wait("late.getTracks().every(track => track.readyState === 'ended')")
            assert await page.evaluate("!upCam && !upMic && !$('self-view').srcObject")
            await ws.close()

    asyncio.run(scenario())


def test_a_phone_that_changes_networks_returns_to_its_part(meeting, chromium, bridge_events):
    """The page is back within seconds, while its previous connections still look alive."""

    async def scenario() -> None:
        async with aiohttp.ClientSession() as session, PhoneNetwork(meeting.config.web_port) as network:
            page, ws = await open_page(session, chromium, f"http://127.0.0.1:{network.port}/{SLUG}")
            await page.wait("document.getElementById('view-name')?.hidden === false")
            await page.evaluate(
                f"$('name').value = 'Ana'; $('password').value = '{PASSWORD}'; $('name-form').requestSubmit()"
            )
            device = await page.evaluate("me.device")
            assert await asyncio.to_thread(wait_for, lambda: meeting.snapshots[-1]["lobby"])
            assert await asyncio.wrap_future(meeting.command("admit", device))
            assert await asyncio.to_thread(wait_for, lambda: meeting.snapshots[-1]["connected"])

            assert await asyncio.wrap_future(meeting.command("prepare_group", [device]))
            await page.wait("$('part-cam').checkVisibility() && !$('part-cam').disabled")
            assert await asyncio.wrap_future(meeting.command("set_stage_slots", [1]))
            await page.wait("onStage && !$('part-mic').disabled")
            await page.evaluate("$('part-mic').click(); $('part-cam').click()")
            connected = (
                "upCam?.pc.connectionState === 'connected' && upMic?.pc.connectionState === 'connected'"
            )
            await page.wait(connected)

            async def forwarded() -> None:
                stream = await page.evaluate("upCam.id")
                assert await asyncio.to_thread(
                    wait_for,
                    lambda: any(
                        e.get("event") == "video" and e["id"] == stream and e["state"] == "started"
                        for e in list(bridge_events)
                    ),
                ), bridge_events

            await forwarded()
            # Twice: a replaced connection must itself be replaceable.
            for _ in range(2):
                await page.evaluate("window.previous = [upCam.id, upMic.id]")
                network.switch()
                await page.wait(f"{connected} && upCam.id !== previous[0] && upMic.id !== previous[1]")
                await forwarded()
                (row,) = (await asyncio.wrap_future(meeting.command("snapshot")))["next"]
                assert row["onStage"] and row["cameraReady"]
                assert row["galeneIds"] == [await page.evaluate("sc.id")]

            assert await asyncio.wrap_future(meeting.command("end_part", {1: device})) == 1
            await page.wait("!nextSlot && !upCam && !upMic")
            assert await asyncio.wrap_future(meeting.command("call_on", device))
            await page.wait("upMic?.pc.connectionState === 'connected'")
            # A comment is one turn. Losing it never reopens the microphone unasked.
            network.switch()
            await page.wait("!speakingGrant && sc?.socket?.readyState === 1 && eventsReady")
            assert await page.evaluate("!upMic && !micStream")
            assert await asyncio.to_thread(wait_for, lambda: not meeting.snapshots[-1]["live"])
            await ws.close()

    asyncio.run(scenario())


async def request_staff_approval(meeting, page):
    await page.wait("document.getElementById('view-login')?.hidden === false")
    await page.evaluate(
        f"$('name').value = {json.dumps(STAFF_NAME)}; $('password').value = '{PASSWORD}';"
        "$('login-form').requestSubmit()"
    )
    await page.wait("!$('view-pending').hidden")
    snapshot = await asyncio.wrap_future(meeting.command("snapshot"))
    (request,) = snapshot["staffRequests"]
    return request["device"]


async def approve_staff(meeting, page):
    device = await request_staff_approval(meeting, page)
    assert await asyncio.wrap_future(meeting.command("approve_staff", device))
    await page.wait("!!document.querySelector('#view-console:not([hidden]), #view-board:not([hidden])')")
    return device


def test_first_screen_and_moderator_device_key_in_a_real_browser(meeting, chromium):
    """The attendee's first screen (wrong password, count), and a moderator whose browser
    keeps a non-extractable WebCrypto key: approved once, recognised again after a reload."""

    base = f"http://127.0.0.1:{meeting.config.web_port}"

    def snapshot() -> dict:
        return meeting.core.snapshot()

    async def scenario() -> dict:
        report: dict = {}
        async with aiohttp.ClientSession() as session:
            loop = asyncio.get_running_loop()
            attendee, attendee_ws = await open_page(session, chromium, f"{base}/{SLUG.upper()}")
            await attendee.wait("(document.getElementById('view-name') || {hidden: true}).hidden === false")
            await attendee.evaluate(
                "document.getElementById('name').value = 'Família Souza';"
                "document.getElementById('password').value = '999999';"
                "const c = document.getElementById('count'); c.value = '';"
                "c.dispatchEvent(new Event('input'));"
                "document.getElementById('name-form').requestSubmit(); true"
            )
            report["needs_count"] = await attendee.wait(
                "(document.getElementById('form-error') || {hidden: true}).hidden === false && document.getElementById('form-error').textContent"
            )
            await attendee.evaluate(
                "const f = document.getElementById('count'); f.value = '7';"
                "f.dispatchEvent(new Event('input')); document.getElementById('name-form').requestSubmit(); true"
            )
            await attendee.wait("document.getElementById('form-error').textContent === T.wrongPassword")
            await attendee.evaluate(
                f"document.getElementById('password').value = {json.dumps(PASSWORD)};"
                "document.getElementById('name-form').requestSubmit(); true"
            )
            assert await loop.run_in_executor(None, lambda: wait_for(lambda: snapshot()["lobby"], 15))
            report["lobby"] = [(r["name"], r["count"]) for r in snapshot()["lobby"]]
            # A reload returns to the lobby without the form (the password was already checked).
            await attendee.evaluate("window.reloading = true; location.reload(); true")
            await attendee.wait(
                "!window.reloading && document.getElementById('view-lobby')?.hidden === false"
            )

            moderator, moderator_ws = await open_page(session, chromium, f"{base}/{SLUG}/m")
            device = await approve_staff(meeting, moderator)
            report["secure"] = await moderator.evaluate("window.isSecureContext && !!crypto.subtle")
            await moderator.wait("$('lobby').children.length === 1")
            report["key_kind"] = meeting.core.devices.get(device, time.time()).key_kind.value
            report["mod_lobby"] = await moderator.evaluate("document.getElementById('lobby').textContent")
            # The moderator admits the family from the browser.
            await moderator.evaluate("document.querySelector('#lobby button.primary').click(); true")
            await attendee.wait(
                "(document.getElementById('view-meeting') || {hidden: true}).hidden === false"
            )

            # Reload: the stored key signs a fresh challenge; no login, no approval.
            await moderator.evaluate("window.reloading = true; location.reload(); true")
            await moderator.wait(
                "!window.reloading && document.getElementById('view-console')?.hidden === false"
            )
            report["login_after_reload"] = await moderator.evaluate(
                "(document.getElementById('view-login') || {hidden: true}).hidden === false"
            )
            # The admitted family is listed with how many watch on that device.
            await moderator.wait("document.getElementById('attendees').children.length === 1")
            report["attendees"] = await moderator.evaluate("document.getElementById('attendees').textContent")
            # Prepare directly from the attendee menu, then cancel from the part row.
            await moderator.wait("!!document.querySelector('#attendees .row-more')")
            await moderator.evaluate("document.querySelector('#attendees .row-more').click()")
            await moderator.evaluate(
                "[...$('row-menu').children].find(b => b.textContent === T.preparePart).click()"
            )
            await attendee.wait("$('part-cam').checkVisibility() && !$('part-cam').disabled")
            assert await attendee.evaluate("!camAttempt && !upCam && !upMic")
            await moderator.wait("!!document.querySelector('#hands .part-media svg')")
            await moderator.evaluate("document.querySelector('#hands .row-more').click()")
            await moderator.evaluate(
                "[...$('row-menu').children].find(b => b.textContent === T.cancelPreparation).click()"
            )
            await attendee.wait("!$('part-cam').checkVisibility()")
            await moderator.wait("!document.querySelector('#hands .part-media')")
            for ws in (attendee_ws, moderator_ws):
                await ws.close()
        return report

    report = asyncio.run(scenario())
    assert report["needs_count"], report
    assert report["lobby"] == [("Família Souza", 7)], report
    assert report["secure"] is True and report["key_kind"] == "ecdsa", report
    assert "Família Souza" in report["mod_lobby"], report
    assert report["login_after_reload"] is False, report
    assert "Família Souza" in report["attendees"] and "7" in report["attendees"], report


def test_delayed_removal_in_an_old_tab_preserves_moderator_reapproval(meeting, chromium):
    url = f"http://127.0.0.1:{meeting.config.web_port}/{SLUG}/m"

    async def scenario():
        async with aiohttp.ClientSession() as session:
            old, old_ws = await open_page(session, chromium, url)
            device = await approve_staff(meeting, old)
            # Suspend the first tab until the same browser has proved its key again.
            await old.command("Debugger.enable")
            await old.command("Debugger.pause")
            assert await asyncio.wrap_future(meeting.command("remove_device", device))
            fresh, fresh_ws = await open_page(session, chromium, url)
            assert await approve_staff(meeting, fresh) == device
            await old.command("Debugger.resume")
            await old.wait("$('view-console').hidden")
            await fresh.evaluate("window.reloading = true; location.reload(); true")
            await fresh.wait(
                "!window.reloading && (document.getElementById('view-console')?.hidden === false"
                " || document.getElementById('view-login')?.hidden === false)"
            )
            assert await fresh.evaluate("!$('view-console').hidden")
            await old_ws.close()
            await fresh_ws.close()

    asyncio.run(scenario())


def test_commenter_keeps_only_the_current_turn_when_events_disconnect(meeting, chromium):
    """The listener must hear the same stream across an events-only interruption."""
    url = f"http://127.0.0.1:{meeting.config.web_port}/{SLUG}"

    async def scenario() -> None:
        async with aiohttp.ClientSession() as session:
            speaker, speaker_ws = await open_page(session, chromium, url)
            listener, listener_ws = await open_page(session, chromium, url)
            for page in (speaker, listener):
                await page.wait("document.getElementById('view-name')?.hidden === false")
            for page, name in ((speaker, "Ana"), (listener, "Bruno")):
                await page.evaluate(
                    f"$('name').value = '{name}'; $('password').value = '{PASSWORD}'; $('name-form').requestSubmit()"
                )
                device = await page.evaluate("me.device")
                assert await asyncio.to_thread(
                    wait_for,
                    lambda device=device: any(a["device"] == device for a in meeting.snapshots[-1]["lobby"]),
                )
                assert await asyncio.wrap_future(meeting.command("admit", device))
            assert await asyncio.to_thread(wait_for, lambda: meeting.snapshots[-1]["connected"] == 2)
            device = await speaker.evaluate("me.device")
            await speaker.evaluate("""
                // Hold only the replacement events socket's authentication. Media
                // must keep flowing while the operator cannot reach this channel.
                const send = WebSocket.prototype.send;
                let authenticate, replayed, captures = 0;
                WebSocket.prototype.send = function(data) {
                  if (JSON.parse(data).type !== 'auth') return send.call(this, data);
                  this.addEventListener('message', e => {
                    if (JSON.parse(e.data).type === 'next') replayed = true;
                  });
                  authenticate = () => send.call(this, data);
                };
                const captureAudio = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
                navigator.mediaDevices.getUserMedia = options => {
                  captures++;
                  return captureAudio(options);
                };
                function interruptEvents() {
                  authenticate = null;
                  replayed = false;
                  events.close();
                }
            """)
            # A new turn must reach the page. Reconnect alone must not start capture.
            await speaker.evaluate("interruptEvents()")
            await speaker.wait("!!authenticate")
            assert not await asyncio.wrap_future(meeting.command("call_on", device))
            assert not (await asyncio.wrap_future(meeting.command("snapshot")))["live"]
            await speaker.evaluate("authenticate()")
            await speaker.wait("replayed")
            assert await speaker.evaluate("captures === 0 && !speakingGrant")

            assert await asyncio.wrap_future(meeting.command("call_on", device))
            await speaker.wait("upMic?.pc.connectionState === 'connected'")
            await listener.wait("voices.size === 1")
            await listener.evaluate("const original = [...voices.values()][0]")
            await speaker.evaluate("const track = micStream.getAudioTracks()[0]; interruptEvents()")
            await speaker.wait("!!authenticate")
            assert (await asyncio.wrap_future(meeting.command("snapshot")))["live"] == [device]
            assert await speaker.evaluate("track.readyState === 'live' && $('done').checkVisibility()")
            await speaker.evaluate("authenticate()")
            await speaker.wait("replayed")
            assert await speaker.evaluate("captures === 1 && track.readyState === 'live'")
            assert await listener.evaluate("original.isConnected && original.srcObject.active")

            # The operator can end an ongoing turn without delivering an event or
            # withdrawing Galene's general permission to publish.
            await asyncio.wrap_future(meeting.command("lock_mics", False))
            await speaker.evaluate("interruptEvents()")
            await speaker.wait("!!authenticate")
            assert await asyncio.wrap_future(meeting.command("done", device))
            await speaker.wait("track.readyState === 'ended' && !$('done').checkVisibility()")
            await listener.wait("voices.size === 0")
            assert await speaker.evaluate("present")
            await speaker.evaluate("authenticate()")
            await speaker.wait("replayed")
            assert await speaker.evaluate("captures === 1 && !upMic && !$('program').muted")

            # Before the invitation to speak, Done must release the actual track immediately
            # and reach the hall even if the events channel is still down.
            assert await asyncio.wrap_future(meeting.command("call_on", device))
            await listener.wait("voices.size === 1")
            await speaker.evaluate("const second = micStream.getAudioTracks()[0]; interruptEvents()")
            await speaker.wait("!!authenticate")
            assert await speaker.evaluate(
                "setVoice('connecting'); $('done').click(); second.readyState === 'ended'"
            )
            await listener.wait("voices.size === 0")
            assert not (await asyncio.wrap_future(meeting.command("snapshot")))["live"]
            await speaker.evaluate("authenticate()")
            await speaker.wait("replayed")
            assert await speaker.evaluate("captures === 2 && !upMic")

            # A denied microphone ends the grant. Neither reconnect nor a
            # later unlock may repeat the permission request.
            await speaker.evaluate("""
                navigator.mediaDevices.getUserMedia = () => {
                  captures++;
                  return Promise.reject(new DOMException('', 'NotAllowedError'));
                };
            """)
            assert await asyncio.wrap_future(meeting.command("call_on", device))
            await speaker.wait("captures === 3 && !$('done').checkVisibility()")
            await speaker.evaluate("interruptEvents()")
            await speaker.wait("!!authenticate")
            await speaker.evaluate("authenticate()")
            await speaker.wait("replayed")
            await asyncio.wrap_future(meeting.command("lock_mics", True))
            await speaker.wait("!present")
            await asyncio.wrap_future(meeting.command("lock_mics", False))
            await speaker.wait("present")
            assert await speaker.evaluate("captures === 3 && !upMic && !micStream")
            assert not (await asyncio.wrap_future(meeting.command("snapshot")))["live"]
            await speaker_ws.close()
            await listener_ws.close()

    asyncio.run(scenario())


def test_a_comment_is_heard_from_the_invitation_to_the_last_word(meeting, chromium, request):
    base = f"http://127.0.0.1:{meeting.config.web_port}"

    async def scenario() -> None:
        async with aiohttp.ClientSession() as session:
            page, ws = await open_page(session, chromium, f"{base}/{SLUG}")
            await page.wait("document.getElementById('view-name')?.hidden === false")
            await page.evaluate(
                f"$('name').value = 'Ana'; $('password').value = '{PASSWORD}'; $('name-form').requestSubmit()"
            )
            device = await page.evaluate("me.device")
            assert await asyncio.to_thread(
                wait_for, lambda: any(a["device"] == device for a in meeting.snapshots[-1]["lobby"])
            )
            assert await asyncio.wrap_future(meeting.command("admit", device))
            await page.wait("sc && eventsReady")
            assert await asyncio.to_thread(wait_for, lambda: meeting.snapshots[-1]["connected"] == 1)
            # Record each state of the invitation and when the microphone really closes.
            await page.evaluate("""
                const log = [];
                const note = event => log.push([event, performance.now()]);
                const applyState = setVoice;
                setVoice = state => { applyState(state); note(state); };
                const heardBy = voiceHeard;
                voiceHeard = grant => { note('heard'); heardBy(grant); };
                const at = name => log.findLast(([event]) => event === name)?.[1];
                const invited = () => $('live-banner').checkVisibility() && $('live-text').textContent === T.youAreLive;
            """)
            call_on = lambda: asyncio.wrap_future(meeting.command("call_on", device))  # noqa: E731

            # Without the hall's report, a connected microphone still gets its invitation.
            assert await call_on()
            await page.wait("$('live-banner').checkVisibility()")
            assert await page.evaluate("!invited()")
            await page.wait("invited()")
            assert await page.evaluate("at('heard') === undefined")
            assert await asyncio.wrap_future(meeting.command("done", device))
            await page.wait("!micStream && !$('live-banner').checkVisibility()")

            events = request.getfixturevalue("bridge_events")
            assert await asyncio.to_thread(
                wait_for, lambda: any(e.get("state") == "connected" for e in events)
            )

            def relay(state: str, count: int) -> None:
                def reports() -> list[dict]:
                    return [e for e in events if e.get("event") == "stream" and e["state"] == state]

                assert wait_for(lambda: len(reports()) == count), events
                report = reports()[-1]
                meeting.set_voice_heard(report["source"], report["id"], state == "started")

            await page.evaluate("log.length = 0")
            assert await call_on()
            await asyncio.to_thread(relay, "started", 1)
            await page.wait("invited()")
            assert await page.evaluate("at('open') - at('heard') >= HEARD_MARGIN_MS - 20")

            # Done keeps the sound until the last word is out, then ends the turn in the hall.
            await page.evaluate("const voiceTrack = micStream.getAudioTracks()[0]; $('done').click()")
            assert await page.evaluate("voiceTrack.readyState === 'live' && $('done').disabled")
            assert (await asyncio.wrap_future(meeting.command("snapshot")))["live"] == [device]
            await page.wait("voiceTrack.readyState === 'ended' && !$('live-banner').checkVisibility()")
            assert await page.evaluate("at('connecting') - at('finishing') >= FINISH_MS - 20")
            await asyncio.to_thread(relay, "stopped", 1)
            assert not (await asyncio.wrap_future(meeting.command("snapshot")))["live"]

            # The operator can still cut the sound at once, even while it is finishing.
            assert await call_on()
            await asyncio.to_thread(relay, "started", 2)
            await page.wait("invited()")
            await page.evaluate("const cut = micStream.getAudioTracks()[0]; $('done').click()")
            assert await asyncio.wrap_future(meeting.command("done", device))
            await page.wait("cut.readyState === 'ended'")
            assert await page.evaluate("performance.now() - at('finishing') < FINISH_MS && !voiceTimer")
            await ws.close()

    asyncio.run(scenario())


def test_commenters_keep_the_meeting_sound_when_the_hall_cancels_the_echo(meeting, chromium):
    """The page's speaker rule: muted while commenting only when the hall does not remove
    remote voices from the program (Solin's echo cancellation, told in the hello message)."""

    base = f"http://127.0.0.1:{meeting.config.web_port}"

    async def scenario() -> dict:
        async with aiohttp.ClientSession() as session:
            page, ws = await open_page(session, chromium, f"{base}/{SLUG}")
            await page.wait(
                "typeof updateSpeakerSound === 'function' && !!document.getElementById('live-note')"
            )
            state = (
                "[document.getElementById('program').muted, document.getElementById('live-note').hidden,"
                " document.getElementById('live-note').textContent]"
            )
            report = {}
            for cancelled in (False, True):
                await page.evaluate(
                    f"onHallEvent({{type: 'hello', hall_echo_cancelled: {json.dumps(cancelled)}}}); true"
                )
                await page.evaluate("speakingGrant = 'turn'; onStage = false; updateSpeakerSound(); true")
                report[f"commenter_{cancelled}"] = await page.evaluate(state)
                await page.evaluate("onStage = true; updateSpeakerSound(); true")
                report[f"on_stage_{cancelled}"] = await page.evaluate(state)
                await page.evaluate("speakingGrant = ''; onStage = false; updateSpeakerSound(); true")
            report["texts"] = await page.evaluate("[T.soundPaused, T.useHeadphones]")
            await ws.close()
            return report

    report = asyncio.run(scenario())
    paused, headphones = report["texts"]
    # No echo cancellation: a commenter's device mutes; a part-holder on stage is asked for headphones.
    assert report["commenter_False"] == [True, False, paused], report
    assert report["on_stage_False"] == [False, False, headphones], report
    # The hall removes their voices: nothing is muted and no warning is needed.
    assert report["commenter_True"] == [False, True, ""], report
    assert report["on_stage_True"] == [False, True, ""], report


async def publish_program(
    session: aiohttp.ClientSession, page: Page, meeting, username: str = "Solin program"
) -> None:
    """Publish moving video and sound as the hall's program, over WHIP like the bridge."""
    offer = await page.evaluate(
        """(async () => {
          const canvas = document.createElement('canvas');
          canvas.width = 640; canvas.height = 360;
          const g = canvas.getContext('2d');
          let n = 0;
          setInterval(() => { g.fillStyle = `hsl(${n++ % 360} 80% 50%)`; g.fillRect(0, 0, 640, 360); }, 40);
          const audio = new AudioContext(), tone = audio.createOscillator(), out = audio.createMediaStreamDestination();
          tone.connect(out); tone.start();
          const pc = window.programPc = new RTCPeerConnection();
          (window.published ||= []).push(pc);  // kept alive when another follows
          for (const track of [...canvas.captureStream(25).getTracks(), ...out.stream.getTracks()])
            pc.addTransceiver(track, { direction: 'sendonly' });
          await pc.setLocalDescription();
          while (pc.iceGatheringState !== 'complete') await new Promise(r => setTimeout(r, 50));
          return pc.localDescription.sdp;
        })()"""
    )
    token = sign_token(
        meeting.group_key,
        username=username,
        audience=f"https://solin.invalid/group/{SLUG}/",
        permissions=PRESENT,
    )
    async with session.post(
        f"http://127.0.0.1:{meeting.galene_port}/group/{SLUG}/.whip",
        data=offer,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/sdp"},
    ) as response:
        assert response.status == 201, await response.text()
        answer = await response.text()
    await page.evaluate(
        f"programPc.setRemoteDescription({{type: 'answer', sdp: {json.dumps(answer)}}}).then(() => true)"
    )
    await page.wait("programPc.connectionState === 'connected'")


async def check_moderator_lobby(page: Page, session: aiohttp.ClientSession, base: str) -> None:
    await page.command(
        "Emulation.setDeviceMetricsOverride", width=390, height=760, deviceScaleFactor=1, mobile=True
    )
    for i in range(4):
        guest = dict(device=f"guest-{i}", secret=secrets.token_hex(16), name=f"Guest {i}", count=1)
        async with session.post(f"{base}/api/join", json=dict(guest, password=PASSWORD)) as response:
            assert (await response.json())["status"] == "lobby"
    await page.wait("document.querySelectorAll('#lobby li').length === 4")
    await page.wait("""(() => {
        if ($('lobby-panel').getAnimations().length || $('meeting-video').getAnimations().length) return false;
        const video = $('meeting-video-picture').getBoundingClientRect();
        const lobby = $('lobby-panel').getBoundingClientRect();
        const admit = document.querySelector('#lobby button.primary');
        const button = admit.getBoundingClientRect();
        return video.height > 0 && video.top >= 0 && video.bottom <= innerHeight &&
            (video.bottom <= lobby.top || lobby.bottom <= video.top) &&
            document.elementFromPoint(button.x + button.width / 2, button.y + button.height / 2) === admit;
    })()""")
    await page.evaluate("document.querySelector('#lobby button.primary').click()")
    await page.wait("document.querySelectorAll('#lobby li').length === 3")
    await page.command("Emulation.clearDeviceMetricsOverride")


@pytest.mark.parametrize(("path", "board"), [("m", "view-console"), ("s", "view-board")])
def test_staff_page_resumes_pending_approval_after_a_silent_drop(meeting, chromium, path, board):
    async def scenario() -> None:
        async with PhoneNetwork(meeting.config.web_port) as network, aiohttp.ClientSession() as session:
            page, ws = await open_page(session, chromium, f"http://127.0.0.1:{network.port}/{SLUG}/{path}")
            device = await request_staff_approval(meeting, page)
            network.meeting_down = True
            network.silence()
            await page.evaluate("window.dispatchEvent(new Event('offline'))")
            await page.wait("!$('connection-alert').hidden")
            network.meeting_down = False
            await page.wait("$('connection-alert').hidden")
            assert await page.evaluate(f"!$('view-pending').hidden && $('{board}').hidden")
            assert await asyncio.wrap_future(meeting.command("approve_staff", device))
            await page.wait(f"!$('{board}').hidden")
            await ws.close()

    asyncio.run(scenario())


def test_staff_alert_ignores_a_late_health_check(meeting, chromium):
    async def scenario() -> None:
        async with PhoneNetwork(meeting.config.web_port) as network, aiohttp.ClientSession() as session:
            page, ws = await open_page(session, chromium, f"http://127.0.0.1:{network.port}/{SLUG}/s")
            await page.wait("document.getElementById('view-login')?.hidden === false")
            # Hold the first probe while the next attempt reaches the hub.
            await page.evaluate("""
                const fetchNow = window.fetch;
                window.fetch = (...args) => {
                  if (args[0] !== '/healthz') return fetchNow(...args);
                  window.fetch = fetchNow;
                  return new Promise(resolve => { window.finishOldProbe = () => resolve({ok: false}); });
                };
                true
            """)
            network.meeting_down = True
            network.switch()
            await page.wait(
                "!$('connection-alert').hidden && $('connection-cause').textContent === T.lostMeeting"
            )
            await page.evaluate("finishOldProbe()")
            assert await page.evaluate("$('connection-cause').textContent === T.lostMeeting")
            network.meeting_down = False
            await page.wait("$('connection-alert').hidden && !$('view-login').hidden")
            await ws.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("path", ["s", "m"])
def test_staff_pages_warn_when_the_connection_is_lost(meeting, chromium, path):
    alert = "$('connection-alert')"
    cause = "$('connection-cause').textContent"
    base = f"http://127.0.0.1:{meeting.config.web_port}/{SLUG}"

    async def scenario() -> None:
        async with PhoneNetwork(meeting.config.web_port) as network, aiohttp.ClientSession() as session:
            page, ws = await open_page(session, chromium, f"http://127.0.0.1:{network.port}/{SLUG}/{path}")
            await approve_staff(meeting, page)
            assert await page.evaluate(f"{alert}.hidden")
            guest = {"device": "guest-device", "secret": "s" * 32, "name": "Ana", "password": PASSWORD}
            async with session.post(f"{base}/api/join", json=guest | {"count": 1}) as response:
                assert response.ok
            assert await asyncio.wrap_future(meeting.command("admit", "guest-device"))
            user = GaleneUser("guest-peer", "Ana", data={"device": "guest-device", "raisehand": "1"})
            await asyncio.wrap_future(meeting.command("on_galene_user", "add", user))
            await page.wait("$('hands').textContent.includes('Ana')")
            if path == "s":
                assert await page.evaluate("!!$('hands').querySelector('li svg')")
            else:
                # Delay the returning moderator's proof. The socket can already answer a ping.
                await page.evaluate("""
                    const send = WebSocket.prototype.send;
                    let pong = false, commands = 0;
                    WebSocket.prototype.send = function(data) {
                      const {type} = JSON.parse(data);
                      if (type === 'command') commands++;
                      if (type !== 'proof') return send.call(this, data);
                      this.addEventListener('message', e => { if (JSON.parse(e.data).type === 'pong') pong = true; });
                      window.authenticate = () => { WebSocket.prototype.send = send; send.call(this, data); };
                      send.call(this, JSON.stringify({type: 'ping'}));
                    };
                    true
                """)

            network.meeting_down = True
            network.switch()
            await page.wait(f"!{alert}.hidden && {cause} === T.lostMeeting")
            assert await asyncio.wrap_future(meeting.command("rename", "guest-device", "Bruno"))
            network.meeting_down = False
            if path == "m":
                await page.wait("pong")
                await page.evaluate("$('hands').querySelector('.lower').click()")
                assert await page.evaluate(f"!{alert}.hidden && commands === 0")
                await page.evaluate("authenticate()")
            await page.wait(f"{alert}.hidden && $('hands').textContent.includes('Bruno')")

            # Exercise both a network event and a silent path with only the periodic heartbeat.
            await page.evaluate("window.fetch = () => Promise.reject(new TypeError('offline')); true")
            network.meeting_down = True
            network.silence()
            if path == "m":
                await page.evaluate("window.dispatchEvent(new Event('offline'))")
            await page.wait(f"!{alert}.hidden && {cause} === T.lostDevice", timeout=25)
            assert await asyncio.wrap_future(meeting.command("rename", "guest-device", "Clara"))
            network.meeting_down = False
            await page.wait(f"{alert}.hidden && $('hands').textContent.includes('Clara')")
            if path == "m":
                await page.evaluate("$('hands').querySelector('.lower').click()")
                await page.wait("!$('hands').children.length")
            await ws.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(("path", "toggle"), [("s", "video-toggle"), ("m", "show-video")])
def test_staff_pages_show_the_program_only_on_request(meeting, chromium, path, toggle):
    base = f"http://127.0.0.1:{meeting.config.web_port}/{SLUG}"
    click = f"document.getElementById('{toggle}').click()"
    playing = "(v => v.videoWidth > 0 && v.currentTime > 0)(document.getElementById('meeting-video-picture'))"
    box_hidden = "document.getElementById('meeting-video').hidden"
    ready = "document.readyState === 'complete' && typeof video !== 'undefined'"

    media = "[...document.querySelectorAll('video, audio')]"
    badge = "document.getElementById('meeting-video-sound')"
    silent = f"{media}.every(m => m.muted) && !{badge}.hidden && !{badge}.classList.contains('on')"
    audible = f"{media}.every(m => !m.muted && !m.paused) && {badge}.classList.contains('on')"

    def watchers() -> list[str]:
        client = meeting._client
        return [u.id for u in client.users.values() if u.username == STAFF_NAME] if client else []

    async def scenario() -> None:
        async with aiohttp.ClientSession() as session:
            program, _ = await open_page(session, chromium, base)
            await program.wait("document.readyState === 'complete' && !!document.getElementById('name')")
            await publish_program(session, program, meeting)

            page, _ = await open_page(session, chromium, f"{base}/{path}")
            device = await approve_staff(meeting, page)
            assert await page.evaluate(box_hidden)
            assert not watchers()  # off until asked: no connection at all

            await page.evaluate(click)
            await page.wait(playing)
            await page.wait(
                "document.getElementById('meeting-video-picture').srcObject.getAudioTracks().length === 1"
            )
            assert await page.evaluate(silent)
            assert len(watchers()) == 1
            snapshot = await asyncio.wrap_future(meeting.command("snapshot"))
            assert snapshot["attendees"] == [] and snapshot["people"] == 0
            if path == "m":
                await check_moderator_lobby(page, session, base)

            # The badge turns the sound on, remote speakers included: they are not in the program.
            await publish_program(session, program, meeting, username="Remote speaker")
            await page.wait("document.querySelectorAll('audio').length === 1")
            assert await page.evaluate(silent)
            await page.evaluate(f"{badge}.click()")
            await page.wait(audible)

            # In the background (or with the phone locked) nothing streams; it returns by
            # itself, muted again, as does every picture after it.
            for state in ("hidden", "visible"):
                await page.evaluate(
                    f"Object.defineProperty(document, 'visibilityState', {{value: '{state}', configurable: true}});"
                    "document.dispatchEvent(new Event('visibilitychange'))"
                )
                if state == "hidden":
                    assert await asyncio.to_thread(wait_for, lambda: not watchers())
            await page.wait(playing)
            await page.wait("document.querySelectorAll('audio').length === 1")
            assert await page.evaluate(silent)
            await page.evaluate(f"{badge}.click()")
            await page.wait(audible)

            # The choice is remembered on this device.
            await page.evaluate("window.beforeReload = true; location.reload()")
            await page.wait(f"!window.beforeReload && {ready} && {playing}")
            await page.wait("document.querySelectorAll('audio').length === 1")
            assert await page.evaluate(silent)
            assert await asyncio.to_thread(wait_for, lambda: len(watchers()) == 1)

            await page.evaluate(click)
            assert await page.evaluate(box_hidden)
            assert await asyncio.to_thread(wait_for, lambda: not watchers())

            await page.evaluate(click)
            await page.wait(playing)
            assert await asyncio.wrap_future(meeting.command("remove_device", device))
            await page.wait("document.getElementById('meeting-video-picture').srcObject === null")
            assert await asyncio.to_thread(wait_for, lambda: not watchers())

    asyncio.run(scenario())
