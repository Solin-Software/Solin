"""Receive files over plain HTTP through a temporary link on one private address."""

import errno
import shutil
from asyncio import Task, current_task, timeout, to_thread
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from functools import partial
from hmac import compare_digest
from logging import getLogger
from pathlib import Path
from secrets import token_urlsafe
from time import monotonic
from uuid import uuid4

from aiohttp import web

from solin.core.local_http import SECURITY_HEADERS, HttpThread

from ..ingest.assets import STAGE_PREFIX
from .uploads import FREE_SPACE_RESERVE, MAX_FILES, ReceivedFile, refusal, safe_name

_RESOURCES = Path(__file__).resolve().parents[2] / "resources"
WEB_ROOT = _RESOURCES / "receive"
_ASSETS = {
    "app.js": (WEB_ROOT / "app.js", "text/javascript"),
    "style.css": (WEB_ROOT / "style.css", "text/css"),
    # The remote apps define the palette of every page served by Solin.
    "tokens.css": (_RESOURCES / "remote_control/shared/styles/tokens.css", "text/css"),
}
# Separate from the fixed remote-access port. The first free one is used.
PORTS = range(8766, 8866)

_MAX_ACTIVE = 6
_RESERVATION_SECONDS = 30.0
_STALL_SECONDS = 45.0
_PROGRESS_SECONDS = 0.1
_WRITE_BYTES = 1024 * 1024
_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
_BUSY_PORT = (errno.EADDRINUSE, errno.EACCES)
log = getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Progress:
    name: str = ""
    files: int = 0
    received: int = 0
    total: int = 0


@dataclass(eq=False, slots=True)
class _Upload:
    name: str
    size: int
    created: float = field(default_factory=monotonic)
    received: int = 0
    task: Task | None = None


class UploadServer:
    """One receiving session. Callbacks run on the server thread."""

    def __init__(
        self,
        folder: Path,
        page: Callable[[], str],
        *,
        received: Callable[[ReceivedFile], None],
        progress: Callable[[Progress], None],
        office: Callable[[], bool] = lambda: False,
        ports: range = PORTS,
    ) -> None:
        self._folder = folder
        self._page = page
        self._received = received
        self._progress = progress
        self._office = office
        self._ports = ports
        self._token = token_urlsafe(12)
        self._authority = ""
        self._uploads: dict[str, _Upload] = {}
        self._accepted = 0
        self._published = 0.0
        self._thread = HttpThread("solin-receive")

    @property
    def is_running(self) -> bool:
        return self._thread.is_running

    @property
    def url(self) -> str:
        return f"http://{self._authority}/{self._token}/"

    def start(self, host: str) -> None:
        self._thread.start(partial(self._launch, host))

    def stop(self) -> None:
        self._thread.stop()

    async def _launch(self, host: str, resources: AsyncExitStack) -> None:
        app = web.Application(client_max_size=4096, middlewares=[self._guard])
        app.router.add_get("/{token}", self._redirect)
        app.router.add_get("/{token}/", self._index)
        app.router.add_get("/{token}/{asset:[a-z]+\\.(?:css|js)}", self._asset)
        app.router.add_get("/{token}/status", self._status)
        app.router.add_post("/{token}/uploads", self._offer)
        app.router.add_put("/{token}/uploads/{key}", self._upload)
        app.on_shutdown.append(self._cancel)
        # The address carries the session token, so requests are never logged.
        runner = web.AppRunner(app, access_log=None, shutdown_timeout=2.0)
        resources.push_async_callback(runner.cleanup)
        await runner.setup()
        for port in self._ports:
            try:
                await web.TCPSite(runner, host, port).start()
            except OSError as error:
                if error.errno not in _BUSY_PORT and getattr(error, "winerror", 0) not in (10013, 10048):
                    raise
            else:
                self._authority = f"{host}:{port}"
                return
        raise OSError(errno.EADDRINUSE, "No port is available")

    @web.middleware
    async def _guard(
        self, request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]
    ) -> web.StreamResponse:
        """Reject other hosts and origins, so a page elsewhere cannot use a visitor's browser as a proxy."""
        try:
            if request.host.casefold() != self._authority:
                raise web.HTTPForbidden
            if not compare_digest(request.match_info.get("token", "").encode(), self._token.encode()):
                raise web.HTTPNotFound
            if (
                request.method in ("POST", "PUT")
                and request.headers.get("Origin") != f"http://{self._authority}"
            ):
                raise web.HTTPForbidden
            response = await handler(request)
        except web.HTTPException as error:
            response = web.Response(status=error.status, headers=_location(error))
        response.headers.update(SECURITY_HEADERS)
        response.headers["Content-Security-Policy"] = _CSP
        response.headers["Cache-Control"] = "no-store"
        return response

    async def _redirect(self, _: web.Request) -> web.StreamResponse:
        raise web.HTTPFound(f"/{self._token}/")

    async def _index(self, _: web.Request) -> web.StreamResponse:
        return web.Response(text=self._page(), content_type="text/html")

    async def _asset(self, request: web.Request) -> web.StreamResponse:
        if not (asset := _ASSETS.get(request.match_info["asset"])):
            raise web.HTTPNotFound
        path, kind = asset
        return web.Response(text=path.read_text(encoding="utf-8"), content_type=kind, charset="utf-8")

    async def _status(self, _: web.Request) -> web.StreamResponse:
        return web.Response(status=204)

    async def _offer(self, request: web.Request) -> web.StreamResponse:
        """Decide before the body is sent. Browsers report an early refusal of a large body as a network error."""
        try:
            offer = await request.json()
            name, size = offer["name"], offer["size"]
        except (ValueError, KeyError, TypeError):
            raise web.HTTPBadRequest from None
        if not isinstance(name, str) or type(size) is not int:
            raise web.HTTPBadRequest
        name = safe_name(name)
        free = await to_thread(self._free)
        self._expire()
        reason = refusal(name, size, office=self._office())
        if not reason and self._accepted >= MAX_FILES:
            reason = "limit"
        if not reason and len(self._uploads) >= _MAX_ACTIVE:
            reason = "busy"
        pending = sum(upload.size - upload.received for upload in self._uploads.values())
        if not reason and free - pending - size < FREE_SPACE_RESERVE:
            reason = "space"
        if reason:
            return web.json_response({"error": reason}, status=422)
        key = uuid4().hex
        self._uploads[key] = _Upload(name, size)
        return web.json_response({"id": key}, status=201)

    def _expire(self) -> None:
        limit = monotonic() - _RESERVATION_SECONDS
        for key, upload in tuple(self._uploads.items()):
            if upload.task is None and upload.created < limit:
                del self._uploads[key]

    def _free(self) -> int:
        self._folder.mkdir(parents=True, exist_ok=True)
        return shutil.disk_usage(self._folder).free

    async def _upload(self, request: web.Request) -> web.StreamResponse:
        key = request.match_info["key"]
        upload = self._uploads.get(key)
        if not upload or upload.task:
            raise web.HTTPNotFound
        if request.content_length != upload.size:
            raise web.HTTPBadRequest
        upload.task = current_task()
        stage = self._folder / f"{STAGE_PREFIX}{key}"
        file = ReceivedFile(stage, stage / upload.name)
        complete = False
        try:
            self._publish(force=True)
            await self._write(request, upload, file.path)
            complete = True
        except (TimeoutError, web.RequestPayloadError, ConnectionError) as error:
            raise web.HTTPRequestTimeout from error
        except OSError:
            log.warning("Could not store a received file", exc_info=True)
            return web.json_response({"error": "storage"}, status=500)
        finally:
            del self._uploads[key]
            if not complete:
                shutil.rmtree(stage, ignore_errors=True)
            self._publish(force=True)
        self._accepted += 1
        self._received(file)
        return web.Response(status=201)

    async def _write(self, request: web.Request, upload: _Upload, path: Path) -> None:
        # A worker could still create the folder after a cancelled upload removed it.
        path.parent.mkdir(parents=True)
        buffer = bytearray()
        with path.open("xb") as output:
            while upload.received < upload.size:
                async with timeout(_STALL_SECONDS):
                    chunk = await request.content.readany()
                if not chunk:
                    raise ConnectionResetError("Incomplete upload")
                buffer += chunk
                upload.received += len(chunk)
                self._publish(force=upload.received >= upload.size)
                if len(buffer) >= _WRITE_BYTES or upload.received >= upload.size:
                    # Awaiting each write also slows a sender that outpaces the disk.
                    await to_thread(output.write, bytes(buffer))
                    buffer.clear()

    def _publish(self, *, force: bool = False) -> None:
        now = monotonic()
        if not force and now - self._published < _PROGRESS_SECONDS:
            return
        self._published = now
        active = [upload for upload in self._uploads.values() if upload.task]
        self._progress(
            Progress(
                active[0].name if active else "",
                len(active),
                sum(upload.received for upload in active),
                sum(upload.size for upload in active),
            )
        )

    async def _cancel(self, _: web.Application) -> None:
        for upload in tuple(self._uploads.values()):
            if upload.task:
                upload.task.cancel()


def _location(error: web.HTTPException) -> dict[str, str]:
    return {"Location": error.headers["Location"]} if "Location" in error.headers else {}
