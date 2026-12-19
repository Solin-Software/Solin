from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from itertools import islice
import json
import struct
import threading

from aiohttp import WSMsgType, web

from solin.core.scenes.engine import MAX_REMOTE_SCENE_PREVIEW_BATCH_SIZE
from solin.core.scenes.model import MAX_SCENES

from ..security import RemoteScope
from ..server import (
    MAX_OPAQUE_ROUTE_ID_LENGTH,
    OPAQUE_ROUTE_ID,
    WEBSOCKET_CLOSE_TIMEOUT_SECONDS,
    WEBSOCKET_HEARTBEAT_SECONDS,
    ScopedRemoteHttpModule,
)

MAX_PREVIEW_JPEG_BYTES = 16 * 1024
_MAX_SOCKETS = 4
_MAX_SOCKETS_PER_SESSION = 3
_MAX_MESSAGE_BYTES = (MAX_SCENES + 1) * (MAX_OPAQUE_ROUTE_ID_LENGTH + 3) + 128
_MAX_WIRE_INTEGER = (1 << 53) - 1
_ACK_TIMEOUT_SECONDS = 5.0
_SESSION_ENDED = (4401, b"Session ended")


@dataclass(frozen=True, slots=True)
class ScenePreviewDemand:
    generation: int = 0
    scene_ids: tuple[str, ...] = ()


@dataclass(eq=False, slots=True)
class _Client:
    loop: asyncio.AbstractEventLoop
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
    sent: set[str] = field(default_factory=set)


class RemoteScenePreviewHub:
    """Shares the latest JPEG for each demanded scene across Media sockets."""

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
        self._frames: dict[str, bytes] = {}

    def set_context(self, context_id: str, scene_ids: tuple[str, ...], ready: bool) -> None:
        authorized = frozenset(scene_ids)
        ready = bool(context_id and ready)
        with self._lock:
            changed = context_id != self._context_id
            if (
                not self._stopped
                and not changed
                and authorized == self._authorized
                and ready == self._ready
            ):
                return
            self._context_id = context_id
            self._authorized = authorized
            self._ready = ready
            self._stopped = False
            if changed:
                for client in self._clients:
                    client.subscription_context = ""
                    client.scene_ids = ()
                    client.pending.clear()
                    client.sent.clear()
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
            self._demand_notified = False
            return self._demand

    def publish(self, generation: int, frames: Mapping[str, bytes]) -> None:
        """Apply a sample, using empty bytes for an unavailable scene in that sample."""
        with self._lock:
            if generation != self._demand.generation:
                return
            updated = set()
            for scene_id in self._demand.scene_ids:
                jpeg = frames.get(scene_id)
                if jpeg is None:
                    continue
                if 0 < len(jpeg) <= MAX_PREVIEW_JPEG_BYTES:
                    self._frames[scene_id] = jpeg
                    updated.add(scene_id)
                elif self._frames.pop(scene_id, None) is not None:
                    updated.add(scene_id)
            self._queue_updates(updated)

    def _queue_updates(self, updated: set[str]) -> None:
        if updated:
            for client in self._clients:
                client.pending.update(dict.fromkeys(scene_id for scene_id in client.scene_ids if scene_id in updated))
                if client.pending and not client.in_flight:
                    self._notify(client)

    @staticmethod
    def _notify(client: _Client) -> None:
        if not client.notified:
            client.notified = True
            client.loop.call_soon_threadsafe(client.wake.set)

    def _update_demand(self) -> None:
        scene_ids = ()
        if self._ready:
            requested = dict.fromkeys(scene_id for client in self._clients for scene_id in client.scene_ids)
            # Keep shared scenes in order when another client changes its selection.
            ordered = dict.fromkeys((*self._demand.scene_ids, *requested))
            scene_ids = tuple(scene_id for scene_id in ordered if scene_id in requested and scene_id in self._authorized)
        if scene_ids == self._demand.scene_ids:
            return
        self._demand = ScenePreviewDemand(self._demand.generation + 1, scene_ids)
        removed = self._frames.keys() - set(scene_ids)
        for scene_id in removed:
            del self._frames[scene_id]
        self._queue_updates(removed)
        if not self._demand_notified:
            self._demand_notified = True
            self._demand_changed()

    async def capture(self, scene_ids: tuple[str, ...], timeout: float) -> dict[str, bytes]:
        """One still JPEG of each scene (those Solin could render within ``timeout``).

        For pages that show a picture now and then instead of a live preview (the hosted
        meeting's remote page): the scenes are demanded only until their pictures arrive.
        """

        loop = asyncio.get_running_loop()
        client = _Client(loop)
        with self._lock:
            wanted = tuple(dict.fromkeys(scene_id for scene_id in scene_ids if scene_id in self._authorized))
            if self._stopped or not self._ready or not wanted:
                return {}
            client.scene_ids = wanted
            self._clients[client] = None
            self._update_demand()
        deadline = loop.time() + max(0.0, timeout)
        try:
            while True:
                with self._lock:
                    frames = {scene_id: self._frames[scene_id] for scene_id in wanted if scene_id in self._frames}
                    if len(frames) == len(wanted) or client.stopped:
                        return frames
                    client.notified = False
                    client.wake.clear()
                remaining = deadline - loop.time()
                if remaining <= 0:
                    return frames
                try:
                    await asyncio.wait_for(client.wake.wait(), remaining)
                except TimeoutError:
                    pass
        finally:
            with self._lock:
                self._clients.pop(client, None)
                self._update_demand()

    async def websocket(
        self,
        request: web.Request,
        scope: ScopedRemoteHttpModule,
    ) -> web.StreamResponse:
        if scope.scope is not RemoteScope.MEDIA:
            raise web.HTTPNotFound()
        session_token = scope.require_websocket_session(request)
        client = _Client(asyncio.get_running_loop())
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
                    await self._serve(
                        socket, client, lambda: scope.websocket_session_timeout(session_token)
                    )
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
                    client.ack_deadline = 0.0
                    self._notify(client)
            return True
        if kind != "subscribe" or payload.keys() != {
            "type",
            "contextId",
            "subscriptionId",
            "sceneIds",
        }:
            return False
        context_id, subscription_id, scene_ids = (
            payload["contextId"],
            payload["subscriptionId"],
            payload["sceneIds"],
        )
        if (
            not _wire_id(context_id)
            or not _wire_integer(subscription_id)
            or not isinstance(scene_ids, list)
            or len(scene_ids) > MAX_SCENES
            or not all(_wire_id(scene_id) for scene_id in scene_ids)
        ):
            return False
        with self._lock:
            if (
                client.stopped
                or context_id != self._context_id
                or subscription_id <= client.subscription_id
            ):
                return True
            client.subscription_context = context_id
            client.subscription_id = subscription_id
            client.scene_ids = tuple(
                dict.fromkeys(scene_id for scene_id in scene_ids if scene_id in self._authorized)
            )
            client.sent.intersection_update(client.scene_ids)
            client.pending = dict.fromkeys(
                scene_id for scene_id in client.scene_ids if scene_id in self._frames or scene_id in client.sent
            )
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
            jpeg = self._frames.get(scene_id, b"")
            if jpeg:
                client.sent.add(scene_id)
            if scene_id in client.sent:
                frames.append((scene_id, jpeg))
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
                "frames": [{"sceneId": scene_id, "length": len(jpeg)} for scene_id, jpeg in frames],
            },
            separators=(",", ":"),
        ).encode("utf-8")
        return b"".join((struct.pack(">I", len(header)), header, *(jpeg for _, jpeg in frames)))


def _wire_integer(value: object) -> bool:
    return type(value) is int and 0 < value <= _MAX_WIRE_INTEGER


def _wire_id(value: object) -> bool:
    return isinstance(value, str) and OPAQUE_ROUTE_ID.fullmatch(value) is not None
