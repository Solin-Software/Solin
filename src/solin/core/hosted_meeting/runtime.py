"""The live meeting: web server, Galene operator client and meeting rules on one loop.

``MeetingRuntime`` owns a dedicated asyncio thread. On it run:

* the **meeting web server** (aiohttp, plain HTTP on the hall; the hub terminates TLS).
  Everything lives under the meeting's short code, so the hub can route
  ``meet.<domain>/<code>/…`` to this hall without rewriting anything:

  ============================== ==================================================
  ``GET  /<code>``               attendee app (name, password, count → lobby → program)
  ``GET  /<code>/s``             stage page (raised hands, read-only; approved device)
  ``GET  /<code>/m``             remote moderator page (approved device)
  ``GET  /<code>/assets/<file>`` the pages' scripts and styles
  ``GET  /<code>/api/info``      title, start time, whether the code is still valid
  ``POST /<code>/api/join``      ask to join (device id + secret + name + password + count)
  ``POST /<code>/api/token``     a fresh Galene join token for an admitted device
  ``GET  /<code>/api/events``    WebSocket: lobby/admit/hand/rename/removed/ended
  ``GET  /<code>/api/staff``     WebSocket: stage and moderator pages (approval, views, commands)
  ``GET  /<code>/ws``            Galene's WebSocket, proxied (one origin for every page)
  ============================== ==================================================

  A code that is not this meeting's (an old or mistyped link) gets the attendee page,
  which then says the link is no longer valid. Wrong passwords are rate-limited per
  client address (behind the hub, the address Caddy forwards).

* the **Galene operator client** (``op`` token), reconnecting if Galene restarts;
* the :class:`~solin.core.hosted_meeting.meeting_core.MeetingCore`.

Operator commands from Qt are thread-safe (:meth:`MeetingRuntime.command`); the
operator snapshot is delivered through ``on_snapshot`` on the loop thread.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import logging
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from concurrent.futures import Future
from dataclasses import dataclass, field
from html import escape
from pathlib import Path
from typing import Any
from weakref import WeakSet

import aiohttp
from aiohttp import WSMsgType, web

from solin.core.diagnostics import report
from solin.core.languages import accepted_locale

from .devices import DeviceRegistry, StaffRole, network_of
from .galene_client import PROGRAM_USERNAME, GaleneClient, GaleneUser
from .links import normalize_code
from .meeting_core import (
    STAFF_VIDEO_PREFIX,
    JoinStatus,
    MeetingCore,
    StaffConnection,
    StaffDecision,
    StaffStatus,
)
from .participant_video import SLOT_COUNT
from .tokens import OPERATOR, decode_claims, sign_token, verify_token

log = logging.getLogger(__name__)

_MAX_BODY = 4096
# Coalesces bursts of Galene user events; short enough that the console reacts to a
# click without a visible delay (the console updates its rows in place).
_SNAPSHOT_DEBOUNCE_S = 0.05
_OPERATOR_RETRY_S = 2.0
_PART_RECONNECT_GRACE_S = 30.0
# Refreshes the snapshot now and then: people who dropped stop counting after a grace period.
_TOTALS_REFRESH_S = 15.0
# Wrong passwords: per client address, and for the whole meeting (addresses can rotate).
_FAILURES_PER_CLIENT = 10
_FAILURES_PER_MEETING = 200
_FAILURE_WINDOW_S = 600.0

_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "media-src 'self' blob:; connect-src 'self' ws: wss:; frame-ancestors 'none'; "
    "base-uri 'none'; form-action 'none'"
)
_HEADERS = {
    "Content-Security-Policy": _CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(self), microphone=(self), screen-wake-lock=(self)",
    "Cache-Control": "no-store",
}
_ASSET_TYPES = {
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".json": "application/json",
}


def default_assets_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "resources" / "hosted_meeting_web"


@dataclass(frozen=True, slots=True)
class MeetingRuntimeConfig:
    slug: str  # the meeting's short code (also its Galene group)
    title: str
    group_key: bytes
    galene_port: int
    web_port: int
    page_texts: Callable[[str, str], Mapping[str, str]]  # by page file and interface locale
    password: str = ""
    starts_at: str = ""  # ISO start of a scheduled meeting (the attendee countdown)
    devices: tuple[dict[str, Any], ...] = ()  # approved stage/moderator devices (JSON)
    admitted: tuple[dict[str, Any], ...] = ()  # restored after Solin restarted mid-meeting
    # The hall removes remote voices from the program (echo cancellation): commenters' devices
    # can keep the meeting's sound on while they speak.
    hall_echo_cancelled: bool = False
    bind_host: str = "127.0.0.1"
    assets_dir: Path = field(default_factory=default_assets_dir)

    @property
    def galene_ws(self) -> str:
        return f"ws://127.0.0.1:{self.galene_port}/ws"

    @property
    def galene_origin(self) -> str:
        return f"http://127.0.0.1:{self.galene_port}"

    @property
    def audience(self) -> str:
        # Galene matches only the path when no canonical host is configured.
        return f"https://solin.invalid/group/{self.slug}/"


@dataclass(slots=True)
class _PartConnection:
    deadline: asyncio.TimerHandle | None = None
    publisher: web.WebSocketResponse | None = None


@dataclass(slots=True)
class _MediaConnection:
    source: str
    upstream: aiohttp.ClientWebSocketResponse


@dataclass(slots=True)
class _Publication:
    device: str
    request: str
    comment_grant: str
    label: str
    upstream: aiohttp.ClientWebSocketResponse
    browser: web.WebSocketResponse
    heard: bool = False  # the hall's bridge is receiving its audio
    announced_grant: str = ""  # the turn already told that the hall hears it


class _Effects:
    """CoreEffects on the loop thread."""

    def __init__(self, runtime: MeetingRuntime) -> None:
        self._rt = runtime

    def can_notify(self, device_id: str) -> bool:
        return any(not ws.closed for ws in self._rt._device_sockets.get(device_id, ()))

    def notify(self, device_id: str, message: dict[str, Any]) -> None:
        self._rt._push_device(device_id, message)

    def notify_staff(self, device_id: str, message: dict[str, Any]) -> None:
        self._rt._push_staff(device_id, message)

    def devices_changed(self, devices: list[dict[str, Any]]) -> None:
        self._rt._devices_changed(devices)

    def present(self, galene_id: str) -> None:
        self._rt._galene_action("present", galene_id)

    def unpresent(self, galene_id: str) -> None:
        self._rt._galene_action("unpresent", galene_id)

    def kick(self, galene_id: str, reason: str) -> None:
        self._rt._galene_action("kick", galene_id, reason)

    def changed(self) -> None:
        self._rt._sync_parts()
        self._rt._sync_staff_video()
        self._rt._schedule_snapshot()


class MeetingRuntime:
    def __init__(
        self,
        config: MeetingRuntimeConfig,
        *,
        on_snapshot: Callable[[dict[str, Any]], None] | None = None,
        on_operator_state: Callable[[bool], None] | None = None,
        on_devices: Callable[[list[dict[str, Any]]], None] | None = None,
        on_admitted: Callable[[list[dict[str, Any]]], None] | None = None,
    ) -> None:
        self.config = config
        self._on_snapshot = on_snapshot
        self._on_operator_state = on_operator_state
        self._on_devices = on_devices
        self._on_admitted = on_admitted
        self._last_admitted: list[dict[str, Any]] | None = None
        self._failures: dict[str, deque[float]] = {}
        self._all_failures: deque[float] = deque()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._started = threading.Event()
        self._stop_requested = threading.Event()
        self._sockets: WeakSet[web.WebSocketResponse] = WeakSet()
        self._start_error: BaseException | None = None
        self._runner: web.AppRunner | None = None
        self._stopping: asyncio.Event | None = None
        self.core: MeetingCore | None = None
        self._client: GaleneClient | None = None
        self._operator_task: asyncio.Task[None] | None = None
        self._parts: dict[str, _PartConnection] = {}
        self._publications: dict[tuple[str, str], _Publication] = {}
        self._pages: dict[tuple[str, str], _MediaConnection] = {}  # by device and loaded page
        self._staff_video: dict[aiohttp.ClientWebSocketResponse, str] = {}  # by device
        self._device_sockets: dict[str, set[web.WebSocketResponse]] = {}
        self._staff_sockets: dict[str, dict[StaffConnection, web.WebSocketResponse]] = {}
        self._snapshot_handle: asyncio.TimerHandle | None = None
        self._device_expiry: asyncio.TimerHandle | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self.operator_connected = False
        # Solin is closing, not ending the meeting: browsers keep retrying instead of "ended".
        self.keep_attendees_waiting = False

    # ── lifecycle (any thread) ────────────────────────────────────────────

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and self._start_error is None

    def start(self, timeout: float = 10.0) -> None:
        if self.running:
            return
        self._started.clear()
        self._stop_requested.clear()
        self._start_error = None
        self._thread = threading.Thread(target=self._thread_main, name="solin-hosted-meeting", daemon=True)
        self._thread.start()
        if not self._started.wait(timeout):
            self.stop()
            raise TimeoutError("timed out starting the meeting web server")
        if self._start_error is not None:
            error = self._start_error
            self.stop()
            raise RuntimeError(f"could not start the meeting web server: {error}") from error

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_requested.set()
        loop, stopping = self._loop, self._stopping
        if loop is not None and stopping is not None and loop.is_running():
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(stopping.set)
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)
        if thread is not None and not thread.is_alive():
            self._thread = None

    def command(self, name: str, *args: Any) -> Future[Any]:
        """Run ``MeetingCore.<name>(*args)`` on the loop; the future holds its result."""

        future: Future[Any] = Future()
        loop = self._loop
        if self._stop_requested.is_set() or loop is None or not loop.is_running() or self.core is None:
            future.set_exception(RuntimeError("the meeting is not running"))
            return future

        def run() -> None:
            if not future.set_running_or_notify_cancel():
                return
            try:
                future.set_result(getattr(self.core, name)(*args))
            except Exception as error:  # noqa: BLE001 - delivered to the caller
                future.set_exception(error)

        try:
            loop.call_soon_threadsafe(run)
        except RuntimeError as error:
            future.set_exception(error)
        return future

    def set_voice_heard(self, source: str, stream: str, heard: bool) -> None:
        """The hall's bridge started or stopped receiving this publication's audio."""

        loop = self._loop
        if self._stop_requested.is_set() or loop is None:
            return

        def apply() -> None:
            if publication := self._publications.get((source, stream)):
                publication.heard = heard
                self._announce_voice(publication)

        with contextlib.suppress(RuntimeError):  # the loop closed meanwhile
            loop.call_soon_threadsafe(apply)

    # ── loop thread ───────────────────────────────────────────────────────

    def _thread_main(self) -> None:
        try:
            asyncio.run(self._main())
        except BaseException as error:  # noqa: BLE001 - report startup failure to the owner
            if not self._started.is_set():
                self._start_error = error
                self._started.set()
            else:
                log.exception("meeting runtime crashed")
        finally:
            self._loop = None
            self._snapshot_handle = None

    async def _main(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._stopping = asyncio.Event()
        self.core = MeetingCore(
            _Effects(self),
            self._mint,
            password=self.config.password,
            devices=DeviceRegistry.from_json(list(self.config.devices)),
        )
        self._expire_devices()
        self.core.restore_admitted(self.config.admitted)
        app = web.Application(client_max_size=_MAX_BODY, middlewares=[self._security_headers])
        app.router.add_get("/healthz", self._health)
        app.router.add_get("/{code}", self._page("index.html"))
        app.router.add_get("/{code}/s", self._page("stage.html"))
        app.router.add_get("/{code}/m", self._page("moderator.html"))
        app.router.add_get("/{code}/assets/{name}", self._asset)
        app.router.add_get("/{code}/api/info", self._info)
        app.router.add_post("/{code}/api/join", self._join)
        app.router.add_post("/{code}/api/token", self._token)
        app.router.add_get("/{code}/api/events", self._events)
        app.router.add_get("/{code}/api/staff", self._staff_events)
        app.router.add_get("/{code}/ws", self._galene_proxy)
        self._runner = web.AppRunner(app, access_log=None, handle_signals=False, shutdown_timeout=1.0)
        await self._runner.setup()
        site = web.TCPSite(self._runner, self.config.bind_host, self.config.web_port, reuse_address=True)
        try:
            await site.start()
        except OSError:
            await self._runner.cleanup()
            raise
        self._operator_task = asyncio.create_task(self._operator_loop())
        refresher = asyncio.create_task(self._refresh_totals())
        self._started.set()
        self._schedule_snapshot()
        if not self._stop_requested.is_set():
            await self._stopping.wait()
        refresher.cancel()
        await self._shutdown()

    async def _refresh_totals(self) -> None:
        while True:
            await asyncio.sleep(_TOTALS_REFRESH_S)
            self._schedule_snapshot()

    async def _shutdown(self) -> None:
        if self._device_expiry is not None:
            self._device_expiry.cancel()
            self._device_expiry = None
        if self.core is not None and not self.keep_attendees_waiting:
            self.core.end()
            if self._tasks:
                await asyncio.wait(self._tasks, timeout=1.0)
        for part in self._parts.values():
            if part.deadline:
                part.deadline.cancel()
        self._parts.clear()
        self._publications.clear()
        self._pages.clear()
        self._staff_video.clear()
        if self._operator_task is not None:
            self._operator_task.cancel()
        if self._client is not None:
            await self._client.close()
        # Include sockets still waiting for authentication and open Galene proxies.
        await asyncio.gather(*(ws.close() for ws in list(self._sockets)), return_exceptions=True)
        if self._runner is not None:
            await self._runner.cleanup()

    def _mint(self, username: str, permissions: tuple[str, ...], device_id: str) -> str:
        return sign_token(
            self.config.group_key,
            username=username,
            audience=self.config.audience,
            permissions=permissions,
            device_id=device_id,
        )

    # ── operator client ───────────────────────────────────────────────────

    async def _operator_loop(self) -> None:
        while True:
            token = sign_token(
                self.config.group_key, username="Solin", audience=self.config.audience, permissions=OPERATOR
            )
            closed = asyncio.Event()
            client = GaleneClient(
                self.config.galene_ws,
                self.config.slug,
                token,
                on_user=self._on_galene_user,
                on_closed=lambda _r, event=closed: event.set(),
            )
            try:
                await client.connect()
            except Exception as error:  # noqa: BLE001 - Galene may still be starting
                log.debug("operator client could not join yet: %s", error)
                await asyncio.sleep(_OPERATOR_RETRY_S)
                continue
            self._client = client
            self._set_operator(True)
            for user in list(client.users.values()):
                self._on_galene_user("add", user)
            await closed.wait()
            self._client = None
            self._set_operator(False)
            for user in list(client.users.values()):
                self._on_galene_user("delete", user)
            await client.close()
            await asyncio.sleep(_OPERATOR_RETRY_S)

    def _set_operator(self, connected: bool) -> None:
        self.operator_connected = connected
        if self._on_operator_state is not None:
            self._on_operator_state(connected)
        self._schedule_snapshot()

    def _on_galene_user(self, kind: str, user: GaleneUser) -> None:
        if self.core is not None:
            self.core.on_galene_user(kind, user)

    def _galene_action(self, kind: str, galene_id: str, value: Any = None) -> None:
        client = self._client
        if client is None:
            return

        async def act() -> None:
            try:
                if kind == "kick":
                    await client.kick(galene_id, str(value or ""))
                else:
                    await client.user_action(kind, galene_id)
            except ConnectionError:
                log.debug("Galene action %s dropped: not connected", kind)

        self._spawn(act())

    def _spawn(self, coro: Any) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # ── snapshots ─────────────────────────────────────────────────────────

    def _schedule_snapshot(self, *, urgent: bool = False) -> None:
        loop = self._loop
        if loop is None:
            return
        if self._snapshot_handle is not None:
            if not urgent:
                return
            self._snapshot_handle.cancel()
        delay = 0 if urgent else _SNAPSHOT_DEBOUNCE_S
        self._snapshot_handle = loop.call_later(delay, self._emit_snapshot)

    def _emit_snapshot(self) -> None:
        self._snapshot_handle = None
        if self.core is None:
            return
        snapshot = self.core.snapshot()
        snapshot["operatorConnected"] = self.operator_connected
        if self._on_snapshot is not None:
            try:
                self._on_snapshot(snapshot)
            except Exception:  # noqa: BLE001 - observer boundary
                log.exception("snapshot observer failed")
        admitted = self.core.export_admitted()
        if admitted != self._last_admitted:
            self._last_admitted = admitted
            if self._on_admitted is not None:
                try:
                    self._on_admitted(admitted)
                except Exception:  # noqa: BLE001 - observer boundary
                    log.exception("admitted observer failed")
        for device_id in list(self._staff_sockets):
            self._send_staff_view(device_id)

    def _send_staff_view(self, device_id: str) -> None:
        if self.core is None:
            return
        text = None
        for connection, ws in self._staff_sockets.get(device_id, {}).items():
            role = self.core.staff_role(connection)
            if role is None:
                continue
            if text is None:
                view = self.core.moderator_view() if role is StaffRole.MODERATOR else self.core.stage_view()
                text = json.dumps({"type": "view", "role": role.value, **view})
            self._spawn(self._send_quiet(ws, text))

    def _schedule_device_expiry(self) -> None:
        if self._device_expiry is not None:
            self._device_expiry.cancel()
            self._device_expiry = None
        if self.core is None or self._stop_requested.is_set():
            return
        delay = self.core.device_expiry_delay()
        if delay is not None:
            self._device_expiry = asyncio.get_running_loop().call_later(delay, self._expire_devices)

    def _expire_devices(self) -> None:
        self._device_expiry = None
        if self.core is not None:
            self.core.expire_devices()
            # Startup or an early wakeup may leave the registry unchanged.
            if self._device_expiry is None:
                self._schedule_device_expiry()

    def _devices_changed(self, devices: list[dict[str, Any]]) -> None:
        self._schedule_device_expiry()
        if self._on_devices is not None:
            try:
                self._on_devices(devices)
            except Exception:  # noqa: BLE001 - observer boundary
                log.exception("devices observer failed")

    @staticmethod
    async def _send_quiet(ws: web.WebSocketResponse, text: str) -> None:
        with contextlib.suppress(ConnectionError, RuntimeError):
            await ws.send_str(text)

    def _push_device(self, device_id: str, message: dict[str, Any]) -> None:
        if message["type"] == "next":
            if message["value"]:
                self._parts.setdefault(device_id, _PartConnection())
            elif part := self._parts.pop(device_id, None):
                if part.deadline:
                    part.deadline.cancel()
                self._schedule_snapshot(urgent=True)
        text = json.dumps(message)
        for ws in list(self._device_sockets.get(device_id, ())):
            self._spawn(self._send_quiet(ws, text))

    def _sync_parts(self) -> None:
        """Retire lost part media and revoked speaking turns independently."""
        if not self.core:
            return
        for device, part in self._parts.items():
            attendee = self.core.attendees[device]
            if part.publisher is not None and not attendee.camera_source:
                part.publisher = None
                self._schedule_snapshot(urgent=True)
            if attendee.connected and self._device_sockets.get(device):
                if part.deadline:
                    part.deadline.cancel()
                    part.deadline = None
            elif not part.deadline:
                part.deadline = asyncio.get_running_loop().call_later(
                    _PART_RECONNECT_GRACE_S, self._expire_part, device, part
                )
        # Revoking one track must not unpresent the other. Close the publication at
        # Galene too, including when the browser never receives the revocation.
        for key, publication in list(self._publications.items()):
            source, stream = key
            attendee = self.core.attendees[publication.device]
            # Calling on someone who already unmuted while mics were unlocked
            # takes ownership of that stream until this particular turn ends.
            if not publication.request and not publication.comment_grant:
                publication.comment_grant = attendee.comment_grant
            if (
                (publication.comment_grant or self._device_sockets.get(publication.device))
                and publication.comment_grant == attendee.comment_grant
                and attendee.part_request == publication.request
                and self.core.may_publish(source, publication.label, stream)
            ):
                self._announce_voice(publication)
                continue
            del self._publications[key]
            self._spawn(self._close_publication(publication.upstream, stream))
            if publication.comment_grant:
                # The events channel may be unavailable, and an unlocked room
                # keeps Galene's present permission even after the turn ends.
                self._spawn(
                    self._send_quiet(
                        publication.browser,
                        json.dumps(
                            {
                                "type": "usermessage",
                                "kind": "comment-ended",
                                "privileged": True,
                                "value": publication.comment_grant,
                            }
                        ),
                    )
                )

    def _announce_voice(self, publication: _Publication) -> None:
        """Tell a commenter, once per turn, that the hall hears them: speech before that is lost."""
        grant = publication.comment_grant
        if publication.heard and grant and grant != publication.announced_grant:
            publication.announced_grant = grant
            self._push_device(publication.device, {"type": "voice_heard", "grant": grant})

    def _sync_staff_video(self) -> None:
        """Stop the video of devices no longer approved, even without their staff socket."""
        for upstream, device in list(self._staff_video.items()):
            if self.core and not self.core.staff_may_watch(device):
                del self._staff_video[upstream]
                self._spawn(upstream.close())

    @staticmethod
    async def _close_publication(upstream: aiohttp.ClientWebSocketResponse, stream: str) -> None:
        with contextlib.suppress(ConnectionError, RuntimeError):
            await upstream.send_json({"type": "close", "id": stream})

    def _expire_part(self, device_id: str, part: _PartConnection) -> None:
        if self.core and self._parts.get(device_id) is part:
            report("room.part.reconnect_expired")
            self.core.set_next(device_id, False)

    def _push_staff(self, device_id: str, message: dict[str, Any]) -> None:
        kind = message["type"]
        closing = kind in ("removed", "refused", "ended")
        sockets = self._staff_sockets.get(device_id, {})
        if closing:
            self._staff_sockets.pop(device_id, None)
        text = json.dumps(message)
        for connection, ws in sockets.items():
            if (
                not closing
                and kind != "challenge"
                and (not self.core or not self.core.staff_role(connection))
            ):
                continue
            self._spawn(self._send_quiet(ws, text))
            if closing:
                self._spawn(self._close_quiet(ws))
        if kind == "ready":
            self._send_staff_view(device_id)

    @staticmethod
    async def _close_quiet(ws: web.WebSocketResponse) -> None:
        await asyncio.sleep(0.1)  # let the last message out first
        with contextlib.suppress(ConnectionError, RuntimeError):
            await ws.close()

    # ── HTTP ──────────────────────────────────────────────────────────────

    @web.middleware
    async def _security_headers(self, request: web.Request, handler: Any) -> web.StreamResponse:
        response = await handler(request)
        if not isinstance(response, web.WebSocketResponse):
            for key, value in _HEADERS.items():
                response.headers.setdefault(key, value)
        return response

    def _code(self, request: web.Request) -> bool:
        """Whether the request is for this meeting's code (typed in capitals or not)."""

        return normalize_code(request.match_info.get("code", "")) == self.config.slug

    def _require_code(self, request: web.Request) -> None:
        if not self._code(request):
            raise web.HTTPNotFound()

    def _page(self, name: str) -> Any:
        async def handler(request: web.Request) -> web.StreamResponse:
            code = request.match_info["code"]
            group = normalize_code(code)
            if group is None:
                raise web.HTTPNotFound()
            locale = accepted_locale(request.headers.get("Accept-Language", ""))
            texts = self.config.page_texts(name, locale)
            # Pages are served at /<code>, /<code>/s and /<code>/m: their links need the code.
            values = dict(
                texts, BASE=f"/{code}", GROUP=group, PROGRAM=PROGRAM_USERNAME, LANG=locale.replace("_", "-")
            )
            values["TEXTS"] = json.dumps(dict(texts), ensure_ascii=False)
            page = (self.config.assets_dir / name).read_text(encoding="utf-8")
            body = re.sub(r"\{\{(\w+)\}\}", lambda match: escape(values[match[1]]), page)
            return web.Response(text=body, content_type="text/html")

        return handler

    async def _asset(self, request: web.Request) -> web.StreamResponse:
        name = request.match_info["name"]
        if "/" in name or "\\" in name or name.startswith("."):
            raise web.HTTPNotFound()
        if normalize_code(request.match_info["code"]) is None:
            raise web.HTTPNotFound()
        path = self.config.assets_dir / name
        suffix = path.suffix.lower()
        if suffix not in _ASSET_TYPES or not path.is_file():
            raise web.HTTPNotFound()
        return web.Response(body=path.read_bytes(), headers={"Content-Type": _ASSET_TYPES[suffix]})

    async def _health(self, _request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "operator": self.operator_connected})

    async def _info(self, request: web.Request) -> web.Response:
        if not self._code(request):
            return web.json_response({"valid": False})
        return web.json_response(
            {
                "valid": True,
                "title": self.config.title,
                "startsAt": self.config.starts_at,
                "now": time.time(),
                "ended": bool(self.core and self.core.ended),
            }
        )

    # ── wrong passwords ───────────────────────────────────────────────────

    @staticmethod
    def client_address(request: web.Request) -> str:
        """The visitor's address: behind the hub (the tunnel on loopback), the one Caddy forwards."""

        remote = request.remote or ""
        try:
            loopback = ipaddress.ip_address(remote).is_loopback
        except ValueError:
            loopback = False
        forwarded = request.headers.get("X-Forwarded-For", "")
        if loopback and forwarded:
            return forwarded.split(",")[0].strip()
        return remote

    def _blocked(self, client: str) -> bool:
        now = time.monotonic()
        for queue in (self._failures.get(client), self._all_failures):
            while queue and now - queue[0] > _FAILURE_WINDOW_S:
                queue.popleft()
        return (
            len(self._failures.get(client, ())) >= _FAILURES_PER_CLIENT
            or len(self._all_failures) >= _FAILURES_PER_MEETING
        )

    def _failed(self, client: str) -> None:
        now = time.monotonic()
        self._failures.setdefault(client, deque()).append(now)
        self._all_failures.append(now)
        if len(self._failures) > 10_000:
            self._failures.clear()

    async def _read_json(self, request: web.Request) -> dict[str, Any]:
        try:
            body = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError, aiohttp.ContentTypeError) as error:
            raise web.HTTPBadRequest(text="invalid JSON") from error
        if not isinstance(body, dict):
            raise web.HTTPBadRequest(text="invalid body")
        return body

    def _decision_response(self, decision: Any) -> web.Response:
        payload: dict[str, Any] = {"status": decision.status.value}
        if decision.token:
            payload.update(token=decision.token, group=self.config.slug, ws=f"/{self.config.slug}/ws")
        if decision.reason:
            payload["reason"] = decision.reason
        status = 403 if decision.status is JoinStatus.REFUSED else 200
        return web.json_response(payload, status=status)

    async def _join(self, request: web.Request) -> web.Response:
        self._require_code(request)
        client = self.client_address(request)
        if self._blocked(client):
            return web.json_response({"status": "refused", "reason": "too many attempts"}, status=429)
        body = await self._read_json(request)
        assert self.core is not None
        decision = self.core.request_join(
            str(body.get("device") or ""),
            str(body.get("secret") or ""),
            str(body.get("name") or ""),
            password=str(body.get("password") or ""),
            count=body.get("count"),
        )
        if decision.reason == "password":
            self._failed(client)
        return self._decision_response(decision)

    async def _token(self, request: web.Request) -> web.Response:
        self._require_code(request)
        body = await self._read_json(request)
        assert self.core is not None
        decision = self.core.token_for(str(body.get("device") or ""), str(body.get("secret") or ""))
        return self._decision_response(decision)

    async def _socket(self, request: web.Request, *, media: bool = False) -> web.WebSocketResponse:
        self._require_code(request)
        if self._stop_requested.is_set():
            raise web.HTTPServiceUnavailable()
        ws = web.WebSocketResponse(
            timeout=1.0, heartbeat=None if media else 20.0, max_msg_size=(1 << 20) if media else _MAX_BODY
        )
        await ws.prepare(request)
        self._sockets.add(ws)
        return ws

    async def _events(self, request: web.Request) -> web.WebSocketResponse:
        ws = await self._socket(request)
        device_id = ""
        try:
            first = await asyncio.wait_for(ws.receive(), 10.0)
            if first.type != WSMsgType.TEXT:
                return ws
            auth = json.loads(first.data)
            if not isinstance(auth, dict):
                return ws
            device_id = str(auth.get("device") or "")
            assert self.core is not None
            if auth.get("type") != "auth" or not self.core.is_authenticated(
                device_id, str(auth.get("secret") or "")
            ):
                await ws.close(code=4401, message=b"unauthorized")
                return ws
            self._device_sockets.setdefault(device_id, set()).add(ws)
            self._schedule_snapshot()
            attendee = self.core.attendees[device_id]
            hello = {"type": "hello", "hall_echo_cancelled": self.config.hall_echo_cancelled}
            if attendee.comment_grant:
                hello["commentGrant"] = attendee.comment_grant
                # The announcement may have been lost with the previous events connection.
                hello["voiceHeard"] = any(
                    pub.heard and pub.device == device_id and pub.comment_grant == attendee.comment_grant
                    for pub in self._publications.values()
                )
            await ws.send_json(hello)
            self._sync_parts()
            if attendee.part_holder:
                await ws.send_json({"type": "part_holder", "value": True})
            if attendee.admitted_at is not None:
                await ws.send_json(attendee.part_message())
            async for message in ws:
                if message.type != WSMsgType.TEXT:
                    continue
                await self._device_message(device_id, ws, json.loads(message.data))
        except (TimeoutError, json.JSONDecodeError, ConnectionError):
            pass
        finally:
            sockets = self._device_sockets.get(device_id)
            if sockets and ws in sockets:
                sockets.remove(ws)
                if not sockets:
                    del self._device_sockets[device_id]
                    # Retain a published comment, never a call lost in transit
                    # or a permission prompt that the page has cancelled.
                    if self.core:
                        grant = self.core.attendees[device_id].comment_grant
                        if grant and not any(
                            pub.device == device_id and pub.comment_grant == grant
                            for pub in self._publications.values()
                        ):
                            self.core.done(device_id, grant=grant)
                    self._schedule_snapshot()
                part = self._parts.get(device_id)
                if part and self.core and (not sockets or part.publisher is ws):
                    report("room.part.events_disconnected")
                    self.core.interrupt_camera(device_id)
                self._sync_parts()
        return ws

    async def _device_message(self, device_id: str, ws: web.WebSocketResponse, message: Any) -> None:
        if self.core is None or not isinstance(message, dict):
            return
        if message.get("type") == "done":
            grant = message.get("grant")
            if isinstance(grant, str):
                self.core.done(device_id, grant=grant)
        elif message.get("type") == "camera":
            request = message.get("request")
            source = message.get("source")
            stream = message.get("stream", "")
            state = message.get("state")
            if not (
                isinstance(request, str)
                and isinstance(source, str)
                and isinstance(stream, str)
                and isinstance(state, str)
            ):
                return
            part = self._parts.get(device_id)
            accepted = (
                part is not None
                # A replacement events socket can beat the old TCP close. Only a
                # fresh publication may transfer ownership of its media source.
                and (
                    part.publisher is None
                    or part.publisher is ws
                    or (state == "ready" and stream != self.core.attendees[device_id].camera_stream)
                )
                and self.core.camera_status(device_id, request, state, source, stream)
            )
            if state == "ready":
                if accepted and part is not None:
                    part.publisher = ws
                # Only negotiate after this acknowledgement. Control and SDP use
                # independent sockets, so an unacknowledged offer can race consent.
                await ws.send_json(
                    {
                        "type": "camera",
                        "state": "ready" if accepted else "failed",
                        "request": request,
                        "source": source,
                        "stream": stream,
                    }
                )

    async def _staff_events(self, request: web.Request) -> web.WebSocketResponse:
        """Stage and moderator pages: hello → (login → pending →) challenge/ready → views."""

        ws = await self._socket(request)
        client = self.client_address(request)
        network = network_of(client)
        connection: StaffConnection | None = None
        awaiting_login = False
        core = self.core
        assert core is not None

        def detach(session: StaffConnection) -> None:
            sockets = self._staff_sockets.get(session.device_id)
            if sockets is not None:
                sockets.pop(session, None)
                if not sockets:
                    self._staff_sockets.pop(session.device_id, None)
            core.disconnect_staff(session)

        async def send(message: dict[str, Any]) -> None:
            await self._send_quiet(ws, json.dumps(message))

        async def answer(session: StaffConnection, decision: StaffDecision) -> None:
            nonlocal awaiting_login
            awaiting_login = decision.status is StaffStatus.LOGIN
            if awaiting_login:
                detach(session)
            elif decision.status in (StaffStatus.PENDING, StaffStatus.READY):
                sockets = self._staff_sockets.setdefault(session.device_id, {})
                sockets[session] = ws
                if decision.replaced is not None:
                    stale = sockets.pop(decision.replaced, None)
                    if stale is not None:
                        self._spawn(stale.close())
            payload: dict[str, Any] = {"type": decision.status.value}
            if decision.challenge:
                payload["challenge"] = decision.challenge
            if decision.reason:
                payload["reason"] = decision.reason
            await send(payload)
            if decision.status is StaffStatus.READY:
                self._send_staff_view(session.device_id)
            elif decision.status is StaffStatus.REFUSED:
                await ws.close()

        try:
            first = await asyncio.wait_for(ws.receive(), 10.0)
            hello = json.loads(first.data) if first.type == WSMsgType.TEXT else {}
            if not isinstance(hello, dict):
                return ws
            device_id = str(hello.get("device") or "")[:64]
            role = str(hello.get("role") or "")
            if hello.get("type") != "hello" or not device_id:
                await ws.close(code=4400, message=b"bad request")
                return ws
            page = hello.get("page")
            if not isinstance(page, str) or not re.fullmatch(r"[0-9a-f]{32}", page):
                page = ""
            connection = StaffConnection(device_id, role, network, page=page)
            await answer(connection, core.staff_hello(connection, str(hello.get("secret") or "")))
            async for message in ws:
                if message.type != WSMsgType.TEXT:
                    continue
                data = json.loads(message.data)
                if not isinstance(data, dict):
                    continue
                kind = data.get("type")
                if kind == "login" and awaiting_login:
                    if self._blocked(client):
                        await send({"type": "login", "reason": "too many attempts"})
                        continue
                    decision = core.staff_login(
                        connection,
                        str(data.get("name") or ""),
                        str(data.get("password") or ""),
                        key_kind=str(data.get("keyKind") or ""),
                        key=str(data.get("key") or ""),
                    )
                    if decision.reason == "password":
                        self._failed(client)
                    await answer(connection, decision)
                elif kind == "proof" and connection.challenge:
                    await answer(connection, core.staff_proof(connection, str(data.get("signature") or "")))
                elif kind == "ping":
                    # Browsers cannot see WebSocket pings: this is how the page notices a dead path.
                    await send({"type": "pong"})
                elif kind == "video":
                    if token := core.staff_video_token(connection):
                        await send({"type": "video", "token": token})
                elif kind == "command":
                    args = data["args"] if isinstance(data.get("args"), list) else []
                    core.moderator_command(connection, str(data.get("name") or ""), args)
        except (TimeoutError, json.JSONDecodeError, ConnectionError):
            pass
        finally:
            if connection is not None:
                detach(connection)
        return ws

    async def _replace_connection(self, device_id: str, page: str, connection: _MediaConnection) -> None:
        """Retire the connection this page left behind, such as after changing networks.

        The old TCP connection can look alive long after the page has returned. Close it
        at Galene before the new one joins, so its tracks never compete with the new ones.
        """
        stale = self._pages.get((device_id, page))
        self._pages[device_id, page] = connection
        if stale is None or stale.upstream is connection.upstream:
            return
        if self.core is not None:
            self.core.drop_source(device_id, stale.source)
        await stale.upstream.close()

    async def _galene_proxy(self, request: web.Request) -> web.WebSocketResponse:
        client_ws = await self._socket(request, media=True)
        async with aiohttp.ClientSession() as session:
            try:
                upstream = await session.ws_connect(
                    self.config.galene_ws,
                    headers={"Origin": self.config.galene_origin},
                    max_msg_size=1 << 20,
                )
            except (aiohttp.ClientError, OSError):
                await client_ws.close(code=1011, message=b"media server unavailable")
                return client_ws

            async def pump(source: Any, sink: Any) -> None:
                client_id = ""
                device_id = ""
                async for message in source:
                    if message.type != WSMsgType.TEXT:
                        return
                    if source is upstream:
                        await sink.send_str(message.data)
                        continue
                    try:
                        data = json.loads(message.data)
                    except ValueError:
                        return
                    if not isinstance(data, dict):
                        return
                    kind = data.get("type")
                    if kind == "handshake":
                        if client_id:
                            return
                        client_id = str(data.get("id") or "")
                    elif kind == "join" and data.get("kind") == "join":
                        # Bind the media connection to the admitted device. Galene
                        # independently verifies the token's group and expiration.
                        token = str(data.get("token") or "")
                        if not verify_token(self.config.group_key, token):
                            return
                        device_id = str(decode_claims(token).get("device") or "")
                        if not device_id or not client_id:
                            return
                        if device_id.startswith(STAFF_VIDEO_PREFIX):
                            # A token outlives a removal by its short lifetime: check again.
                            if not self.core or not self.core.staff_may_watch(device_id):
                                return
                            self._staff_video[upstream] = device_id
                        extra = data.get("data")
                        page = extra.get("page") if isinstance(extra, dict) else None
                        if page and isinstance(page, str):
                            await self._replace_connection(
                                device_id, page, _MediaConnection(client_id, upstream)
                            )
                        data["data"] = {"device": device_id}
                    elif kind == "useraction" and data.get("kind") == "setdata":
                        if (
                            not device_id
                            or data.get("dest") != client_id
                            or not isinstance(data.get("value"), dict)
                        ):
                            return
                        data["value"] = {"device": device_id, "raisehand": data["value"].get("raisehand")}
                    elif kind == "request":
                        # A browser may subscribe only to the program and voices.
                        what = data.get("request")
                        if not isinstance(what, dict):
                            return
                        data["request"] = {
                            "": what.get("", []),
                            "participant": [],
                            **{f"participant-{n}": [] for n in range(1, SLOT_COUNT + 1)},
                        }
                    elif kind == "requestStream":
                        continue
                    elif kind == "offer":
                        label, stream = data.get("label"), data.get("id")
                        attendee = self.core.attendees.get(device_id) if self.core else None
                        # A delayed comment offer must never become a new unlocked
                        # microphone. Strip the turn ID before forwarding to Galene.
                        if (
                            attendee
                            and attendee.comment_grant
                            and label == f"comment:{attendee.comment_grant}"
                        ):
                            label = data["label"] = "camera"
                        if (
                            not self.core
                            or not attendee
                            or client_id not in attendee.galene_ids
                            or not self._device_sockets.get(device_id)
                            or not isinstance(stream, str)
                            or not isinstance(label, str)
                            or not self.core.allow_offer(client_id, label, str(data.get("sdp")), stream)
                        ):
                            await client_ws.send_json({"type": "abort", "id": stream})
                            continue
                        self._publications[client_id, stream] = _Publication(
                            device_id,
                            attendee.part_request,
                            attendee.comment_grant,
                            label,
                            upstream,
                            client_ws,
                        )
                    elif kind == "close" and isinstance(data.get("id"), str):
                        key = client_id, data["id"]
                        if (publication := self._publications.get(key)) and publication.upstream is upstream:
                            del self._publications[key]
                            if publication.comment_grant and self.core:
                                self.core.done(publication.device, grant=publication.comment_grant)
                    await sink.send_json(data)

            tasks = [
                asyncio.create_task(pump(client_ws, upstream)),
                asyncio.create_task(pump(upstream, client_ws)),
            ]
            try:
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                for key, publication in list(self._publications.items()):
                    if publication.upstream is upstream:
                        del self._publications[key]
                self._staff_video.pop(upstream, None)
                for key, connection in list(self._pages.items()):
                    if connection.upstream is upstream:
                        del self._pages[key]
                await upstream.close()
                await client_ws.close()
        return client_ws
