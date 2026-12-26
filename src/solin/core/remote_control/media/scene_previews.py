from __future__ import annotations

import asyncio
import json
import struct
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from itertools import islice
from time import monotonic

from aiohttp import WSMsgType, web

from solin.core.media.sidecar.scene_previews import BATCH_SIZE, SIZE

from ..security import RemoteScope
from ..server import (
    MAX_OPAQUE_ROUTE_ID_LENGTH,
    OPAQUE_ROUTE_ID,
    WEBSOCKET_CLOSE_TIMEOUT_SECONDS,
    WEBSOCKET_HEARTBEAT_SECONDS,
    ScopedRemoteHttpModule,
)
from ..transport import is_internet_request

MAX_SCENES = 256
MAX_REMOTE_SCENE_PREVIEW_BATCH_SIZE = BATCH_SIZE
MAX_PREVIEW_BYTES = 16 * 1024
_SMALL_CARD_WIDTH = 120
_MAX_SOCKETS = 4
_MAX_SOCKETS_PER_SESSION = 3
_MAX_MESSAGE_BYTES = (MAX_SCENES + 1) * (MAX_OPAQUE_ROUTE_ID_LENGTH + 3) + 128
_MAX_WIRE_INTEGER = (1 << 53) - 1
_ACK_TIMEOUT_SECONDS = 5.0
_SESSION_ENDED = (4401, b"Session ended")


class PreviewProfile(Enum):
    LAN = (SIZE, 0, (75, 45, 15))
    SMALL = ((144, 81), 15, (50,))
    LARGE = (SIZE, 40, (65,))

    def __init__(self, size: tuple[int, int], interval: int, qualities: tuple[int, ...]):
        self.size = size
        self.interval = interval
        self.qualities = qualities


type PreviewKey = tuple[str, PreviewProfile]


@dataclass(frozen=True, slots=True)
class ScenePreviewDemand:
    generation: int = 0
    variants: tuple[PreviewKey, ...] = ()
    wake_at: float | None = None

    @property
    def scene_ids(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(scene_id for scene_id, _ in self.variants))

    @property
    def internet(self) -> bool:
        return bool(self.variants) and self.variants[0][1] is not PreviewProfile.LAN


@dataclass(frozen=True, slots=True)
class _Frame:
    data: bytes
    refresh_at: float


@dataclass(eq=False, slots=True)
class _Client:
    loop: asyncio.AbstractEventLoop
    profile: PreviewProfile
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    notified: bool = False
    stopped: bool = False
    subscription_context: str = ""
    subscription_id: int = 0
    scene_ids: tuple[str, ...] = ()
    sequence: int = 0
    in_flight: int = 0
    ack_deadline: float = 0.0
    pending: dict[str, None] = field(default_factory=dict)
    sent: dict[str, bytes | None] = field(default_factory=dict)
    sending: set[str] = field(default_factory=set)


class RemoteScenePreviewHub:
    """Share captures across visible cards and enforce deadlines per scene and profile."""

    def __init__(self, demand_changed: Callable[[], None]) -> None:
        self._lock = threading.Lock()
        self._demand_changed = demand_changed
        self._demand_notified = False
        self._context_id = ""
        self._authorized: frozenset[str] = frozenset()
        self._ready = False
        self._stopped = True
        self._clients: dict[_Client, None] = {}
        self._demand = ScenePreviewDemand()
        self._frames: dict[PreviewKey, _Frame] = {}

    def set_context(self, context_id: str, scene_ids: tuple[str, ...], ready: bool) -> None:
        authorized = frozenset(scene_ids)
        ready = bool(context_id and ready)
        with self._lock:
            changed = context_id != self._context_id
            if not self._stopped and not changed and authorized == self._authorized and ready == self._ready:
                return
            self._context_id = context_id
            self._authorized = authorized
            self._ready = ready
            self._stopped = False
            if changed:
                self._frames.clear()
                for client in self._clients:
                    client.subscription_context = ""
                    client.scene_ids = ()
                    client.pending.clear()
                    client.sent.clear()
                    client.sending.clear()
            self._update_demand()

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            self._ready = False
            self._context_id = ""
            self._authorized = frozenset()
            for client in self._clients:
                client.stopped = True
                client.scene_ids = ()
                self._notify(client)
            self._update_demand()

    def take_demand(self) -> ScenePreviewDemand:
        with self._lock:
            if self._demand.wake_at is not None and monotonic() >= self._demand.wake_at:
                self._update_demand(notify=False)
            self._demand_notified = False
            return self._demand

    def publish(self, generation: int, frames: Mapping[PreviewKey, bytes]) -> None:
        """Apply a sample, using empty bytes for an unavailable scene in that sample."""
        with self._lock:
            if generation != self._demand.generation:
                return
            now = monotonic()
            updated = set()
            for key in self._demand.variants:
                data = frames.get(key)
                if data is None:
                    continue
                profile = key[1]
                if len(data) > MAX_PREVIEW_BYTES:
                    data = b""
                self._frames[key] = _Frame(data, now + profile.interval)
                updated.add(key)
            self._queue_updates(updated)
            if frames and self._demand.internet:
                self._update_demand()

    def _queue_updates(self, updated: set[PreviewKey]) -> None:
        if updated:
            for client in self._clients:
                client.pending.update(
                    dict.fromkeys(
                        scene_id for scene_id in client.scene_ids if (scene_id, client.profile) in updated
                    )
                )
                if client.pending and not client.in_flight:
                    self._notify(client)

    @staticmethod
    def _notify(client: _Client) -> None:
        if not client.notified:
            client.notified = True
            client.loop.call_soon_threadsafe(client.wake.set)

    def _update_demand(self, *, notify: bool = True) -> None:
        now = monotonic()
        requested: dict[PreviewKey, None] = {}
        if self._ready:
            requested = dict.fromkeys(
                (scene_id, client.profile)
                for client in self._clients
                for scene_id in client.scene_ids
                if scene_id in self._authorized
            )
        # Keep fresh WAN frames through scrolling or reconnects, never through revocation.
        removed = {
            key
            for key, frame in self._frames.items()
            if not self._ready
            or key[0] not in self._authorized
            or (key not in requested and frame.refresh_at <= now)
        }
        for key in removed:
            del self._frames[key]
        self._queue_updates(removed)

        wake_at = None
        due = []
        for key in dict.fromkeys((*self._demand.variants, *requested)):
            if key not in requested:
                continue
            frame = self._frames.get(key)
            if frame is None or frame.refresh_at <= now:
                due.append(key)
            elif wake_at is None or frame.refresh_at < wake_at:
                wake_at = frame.refresh_at
        variants = tuple(due)
        if variants == self._demand.variants and wake_at == self._demand.wake_at:
            return
        self._demand = ScenePreviewDemand(self._demand.generation + 1, variants, wake_at)
        if notify and not self._demand_notified:
            self._demand_notified = True
            self._demand_changed()

    async def websocket(
        self,
        request: web.Request,
        scope: ScopedRemoteHttpModule,
    ) -> web.StreamResponse:
        if scope.scope is not RemoteScope.MEDIA:
            raise web.HTTPNotFound()
        session_token = scope.require_websocket_session(request)
        profile = PreviewProfile.SMALL if is_internet_request(request) else PreviewProfile.LAN
        client = _Client(asyncio.get_running_loop(), profile)
        with self._lock:
            if self._stopped or len(self._clients) >= _MAX_SOCKETS:
                raise web.HTTPServiceUnavailable(text="Scene preview connections unavailable")
            self._clients[client] = None
        socket = web.WebSocketResponse(
            timeout=WEBSOCKET_CLOSE_TIMEOUT_SECONDS,
            heartbeat=WEBSOCKET_HEARTBEAT_SECONDS,
            max_msg_size=_MAX_MESSAGE_BYTES,
            compress=False,
        )
        try:
            async with scope.auxiliary_websocket(
                request, socket, session_token, per_session_limit=_MAX_SOCKETS_PER_SESSION
            ) as admitted:
                if admitted:
                    await self._serve(socket, client, lambda: scope.websocket_session_timeout(session_token))
        finally:
            with self._lock:
                self._clients.pop(client)
                self._update_demand()
        return socket

    async def _serve(
        self,
        socket: web.WebSocketResponse,
        client: _Client,
        session_timeout: Callable[[], float | None],
    ) -> None:
        reader = asyncio.create_task(self._read_messages(socket, client, session_timeout))
        writer = asyncio.create_task(self._send_batches(socket, client, session_timeout))
        try:
            done, _ = await asyncio.wait((reader, writer), return_when=asyncio.FIRST_COMPLETED)
            outcome = (reader if reader in done else writer).result()
        finally:
            reader.cancel()
            writer.cancel()
            await asyncio.gather(reader, writer, return_exceptions=True)
        if outcome is not None:
            with self._lock:
                client.stopped = True
                client.scene_ids = ()
                self._update_demand()
            code, message = outcome
            await socket.close(code=code, message=message, drain=False)

    async def _read_messages(
        self,
        socket: web.WebSocketResponse,
        client: _Client,
        session_timeout: Callable[[], float | None],
    ) -> tuple[int, bytes] | None:
        async for message in socket:
            if session_timeout() is None:
                return _SESSION_ENDED
            if message.type == WSMsgType.ERROR:
                break
            if message.type != WSMsgType.TEXT or not self._receive(client, message.data):
                return 1008, b"Invalid preview message"
        return None

    def _receive(self, client: _Client, text: str) -> bool:
        try:
            payload = json.loads(text)
        except (ValueError, RecursionError):
            return False
        if not isinstance(payload, dict):
            return False
        kind = payload.get("type")
        if kind == "ack" and payload.keys() == {"type", "sequence"}:
            sequence = payload["sequence"]
            if not _wire_integer(sequence):
                return False
            with self._lock:
                if client.in_flight == sequence and client.loop.time() < client.ack_deadline:
                    client.in_flight = 0
                    client.sending.clear()
                    client.ack_deadline = 0.0
                    self._notify(client)
            return True
        width = payload.pop("cardWidth", _SMALL_CARD_WIDTH)
        if kind != "subscribe" or payload.keys() != {"type", "contextId", "subscriptionId", "sceneIds"}:
            return False
        context_id, subscription_id, scene_ids = (
            payload["contextId"],
            payload["subscriptionId"],
            payload["sceneIds"],
        )
        if (
            not _wire_integer(width)
            or not _wire_id(context_id)
            or not _wire_integer(subscription_id)
            or not isinstance(scene_ids, list)
            or len(scene_ids) > MAX_SCENES
            or not all(_wire_id(scene_id) for scene_id in scene_ids)
        ):
            return False
        with self._lock:
            if client.stopped or context_id != self._context_id or subscription_id <= client.subscription_id:
                return True
            client.subscription_context = context_id
            client.subscription_id = subscription_id
            if client.profile is not PreviewProfile.LAN:
                client.profile = PreviewProfile.SMALL if width <= _SMALL_CARD_WIDTH else PreviewProfile.LARGE
            client.scene_ids = tuple(
                dict.fromkeys(scene_id for scene_id in scene_ids if scene_id in self._authorized)
            )
            # The browser may discard a batch still decoding for the previous subscription.
            client.sent = {
                scene_id: None if scene_id in client.sending else client.sent[scene_id]
                for scene_id in client.scene_ids
                if scene_id in client.sent or scene_id in client.sending
            }
            now = monotonic()
            client.pending.clear()
            for scene_id in client.scene_ids:
                frame = self._frames.get((scene_id, client.profile))
                fresh = frame is not None and (client.profile is PreviewProfile.LAN or frame.refresh_at > now)
                if fresh or (not self._ready and scene_id in client.sent):
                    client.pending[scene_id] = None
            self._update_demand()
            self._notify(client)
        return True

    async def _send_batches(
        self,
        socket: web.WebSocketResponse,
        client: _Client,
        session_timeout: Callable[[], float | None],
    ) -> tuple[int, bytes] | None:
        while not socket.closed:
            timeout = session_timeout()
            if timeout is None:
                return _SESSION_ENDED
            with self._lock:
                deadline = client.ack_deadline
            if deadline:
                remaining = deadline - client.loop.time()
                if remaining <= 0:
                    return 1008, b"Preview ACK timed out"
                timeout = min(timeout, remaining)
            try:
                async with asyncio.timeout(timeout):
                    await client.wake.wait()
            except TimeoutError:
                continue
            if session_timeout() is None:
                return _SESSION_ENDED
            with self._lock:
                client.wake.clear()
                client.notified = False
                stopped = client.stopped
                batch = self._take_batch(client)
            if stopped:
                return 1001, b"Scene previews stopped"
            if batch is not None:
                try:
                    async with asyncio.timeout(1.0):
                        await socket.send_bytes(batch)
                except (TimeoutError, ConnectionError):
                    return 1001, b"Preview delivery failed"
        return None

    def _take_batch(self, client: _Client) -> bytes | None:
        if (
            client.stopped
            or client.in_flight
            or not client.pending
            or not client.subscription_context
            or client.subscription_context != self._context_id
        ):
            return None
        frames = []
        for scene_id in tuple(islice(client.pending, MAX_REMOTE_SCENE_PREVIEW_BATCH_SIZE)):
            del client.pending[scene_id]
            frame = self._frames.get((scene_id, client.profile))
            data = frame.data if frame else b""
            if not data and scene_id not in client.sent:
                continue
            # A new viewer can still need an unchanged frame after the cache deadline.
            if client.profile is not PreviewProfile.LAN and data == client.sent.get(scene_id):
                continue
            if data:
                client.sent[scene_id] = data
            else:
                client.sent.pop(scene_id, None)
            client.sending.add(scene_id)
            frames.append((scene_id, data))
        if not frames:
            if client.pending:
                self._notify(client)
            return None
        client.sequence += 1
        client.in_flight = client.sequence
        client.ack_deadline = client.loop.time() + _ACK_TIMEOUT_SECONDS
        header = json.dumps(
            {
                "contextId": self._context_id,
                "subscriptionId": client.subscription_id,
                "sequence": client.sequence,
                **({"mimeType": "image/webp"} if client.profile is not PreviewProfile.LAN else {}),
                "frames": [{"sceneId": scene_id, "length": len(data)} for scene_id, data in frames],
            },
            separators=(",", ":"),
        ).encode("utf-8")
        return b"".join((struct.pack(">I", len(header)), header, *(data for _, data in frames)))


def _wire_integer(value: object) -> bool:
    return type(value) is int and 0 < value <= _MAX_WIRE_INTEGER


def _wire_id(value: object) -> bool:
    return isinstance(value, str) and OPAQUE_ROUTE_ID.fullmatch(value) is not None
