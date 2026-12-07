from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from concurrent.futures import Future
from contextlib import asynccontextmanager
from dataclasses import dataclass
import json
from itertools import chain
import logging
from pathlib import Path
import re
import ssl
import threading
import time
from typing import Any, Final, Protocol, cast

from aiohttp import WSCloseCode, WSMsgType, web

from ..foundation.resources import application_resource_path
from .certificates import TLSIdentity
from .device_setup import RemoteDeviceSetupPage, RemoteTrustCertificate
from .security import (
    DEFAULT_SESSION_ABSOLUTE_TTL_SECONDS,
    InMemorySessionStore,
    LoginRateLimiter,
    RemoteControlCredentialsStore,
    RemoteScope,
    RemoteSessionInfo,
    SessionGenerationChangedError,
    SessionLimitReachedError,
    parse_global_management_id,
)
from .settings import REMOTE_CONTROL_PORT
from .urls import TRUST_CERTIFICATE_ROUTE, RemoteProfileRoutes, remote_https_origin
from .validation import JsonObject, JsonValue
from .web_assets import (
    REMOTE_MANIFEST_NAME,
    REMOTE_SHELL_ASSET_ROUTE,
    WEB_ASSET_CONTENT_TYPES,
    RemoteControlWebAssets,
)


log = logging.getLogger(__name__)

MEDIA_SESSION_COOKIE_NAME: Final = "__Host-solin_remote_media"
TIMER_SESSION_COOKIE_NAME: Final = "__Host-solin_remote_timer"

MAX_LOGIN_BODY_BYTES: Final = 2_048
MAX_COMMAND_BODY_BYTES: Final = 8_192
MAX_TIMER_COMMAND_BODY_BYTES: Final = 131_072
COMMAND_TIMEOUT_SECONDS: Final = 10.0
COMMAND_SHUTDOWN_TIMEOUT_SECONDS: Final = 5.0
REQUEST_BODY_TIMEOUT_SECONDS: Final = 5.0
WEBSOCKET_HEARTBEAT_SECONDS: Final = 20.0
WEBSOCKET_CLOSE_TIMEOUT_SECONDS: Final = 0.25
MAX_OPAQUE_ROUTE_ID_LENGTH: Final = 512
OPAQUE_ROUTE_ID: Final = re.compile(rf"[A-Za-z0-9._~:-]{{1,{MAX_OPAQUE_ROUTE_ID_LENGTH}}}\Z")

_MAX_LOGIN_HASHES: Final = 2
_DEFAULT_MAX_AUTH_WEBSOCKETS: Final = 32
_DEFAULT_MAX_WEBSOCKETS_PER_SESSION: Final = 4

_SECURITY_HEADERS: Final = {
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}
_CSP: Final = (
    "default-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; "
    "object-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "font-src 'self'; connect-src 'self'; manifest-src 'self'; worker-src 'self'"
)

LocalizationProvider = Callable[[], JsonObject]
SessionInventoryCallback = Callable[[tuple[RemoteSessionInfo, ...]], None]
PublicViewerCountCallback = Callable[[dict[RemoteScope, int]], None]


@dataclass(frozen=True, slots=True)
class RemoteControlServerBinding:
    host: str
    port: int
    tls_identity: TLSIdentity
    routes: RemoteProfileRoutes

    def __post_init__(self) -> None:
        if self.host != str(self.tls_identity.ipv4_address):
            raise ValueError("Server host must match the certificate IPv4 address")
        if self.port != REMOTE_CONTROL_PORT:
            raise ValueError(f"Remote control must use fixed port {REMOTE_CONTROL_PORT}")

    @property
    def origin(self) -> str:
        return remote_https_origin(self.host, self.port)

    @property
    def media_url(self) -> str:
        return self.routes.app_url(self.origin, RemoteScope.MEDIA)

    @property
    def timer_url(self) -> str:
        return self.routes.app_url(self.origin, RemoteScope.TIMER)

    @property
    def setup_url(self) -> str:
        return f"{self.origin}{self.routes.setup_path}"

    @property
    def trust_certificate_url(self) -> str:
        return f"{self.origin}{TRUST_CERTIFICATE_ROUTE}"


@dataclass(frozen=True, slots=True)
class RemoteHostContext:
    allowed_origin: str
    installation_id: str
    routes: RemoteProfileRoutes
    authenticate_with_slot: Callable[[RemoteControlCredentialsStore, str, str], Awaitable[bool]]
    notify_session_inventory_changed: Callable[[], None]
    notify_public_viewers_changed: Callable[[], None]


class RemoteRouteModule(Protocol):
    @property
    def scope(self) -> RemoteScope: ...

    @property
    def url_prefix(self) -> str: ...

    @property
    def cookie_name(self) -> str: ...

    @property
    def app_name(self) -> str: ...

    def is_enabled(self) -> bool: ...

    def bind_host(self, host: RemoteHostContext) -> None: ...

    def register_routes(self, app: web.Application) -> None: ...

    def active_session_inventory(self) -> tuple[RemoteSessionInfo, ...]: ...

    def public_viewer_count(self) -> int: ...

    async def revoke_session(self, management_id: str) -> bool: ...

    async def revoke_all_sessions(self) -> int: ...

    async def close_disabled_connections(self) -> None: ...

    async def publish_snapshot(self) -> None: ...

    async def publish_profile(self) -> None: ...

    async def shutdown(self) -> None: ...


class ScopedRemoteHttpModule:
    """Shared per-scope HTTP/session/WebSocket mechanics for isolated remote apps."""

    def __init__(
        self,
        *,
        scope: RemoteScope,
        cookie_name: str,
        assets_directory: Path,
        shared_assets_directory: Path | None = None,
        credentials: RemoteControlCredentialsStore,
        sessions: InMemorySessionStore,
        rate_limiter: LoginRateLimiter,
        localization_provider: LocalizationProvider,
        enabled_predicate: Callable[[], bool] | None = None,
        allow_login_predicate: Callable[[], bool] | None = None,
        theme_provider: Callable[[], str] | None = None,
        profile_id: str = "",
        profile_name: str = "",
        max_auth_websockets: int = _DEFAULT_MAX_AUTH_WEBSOCKETS,
        max_websockets_per_session: int = _DEFAULT_MAX_WEBSOCKETS_PER_SESSION,
    ) -> None:
        if sessions.scope is not scope:
            raise ValueError(
                f"Session store scope {sessions.scope.value!r} does not match module scope {scope.value!r}"
            )
        if not cookie_name.startswith("__Host-"):
            raise ValueError("Remote session cookies must use the __Host- prefix")
        self._scope = scope
        self._cookie_name = cookie_name
        self._assets_directory = Path(assets_directory)
        self._shared_assets_directory = (
            Path(shared_assets_directory) if shared_assets_directory is not None else None
        )
        self._credentials = credentials
        self._sessions = sessions
        self._rate_limiter = rate_limiter
        self._localization_provider = localization_provider
        self._enabled_predicate = enabled_predicate or (lambda: True)
        self._allow_login_predicate = allow_login_predicate or (lambda: True)
        self._theme_provider = theme_provider or (lambda: "dark")
        self._profile_id = profile_id
        self._profile_name = profile_name
        self._max_auth_websockets = max_auth_websockets
        self._max_websockets_per_session = max_websockets_per_session

        self._host: RemoteHostContext | None = None
        self._web_assets: RemoteControlWebAssets | None = None
        self._auth_websockets: dict[web.WebSocketResponse, asyncio.Lock] = {}
        self._websocket_sessions: dict[web.WebSocketResponse, str] = {}
        self._auxiliary_websocket_sessions: dict[web.WebSocketResponse, str] = {}
        self._auxiliary_admission_lock = asyncio.Lock()
        self._websocket_reservations: dict[str, int] = {}
        self._websocket_reservation_count = 0
        self._publication_lock = asyncio.Lock()
        self._command_tasks: set[asyncio.Task[Any]] = set()
        self._event_sequence = 0
        self._shutting_down = False

    @property
    def scope(self) -> RemoteScope:
        return self._scope

    @property
    def url_prefix(self) -> str:
        return self._host_context().routes.app_prefix(self.scope)

    @property
    def cookie_name(self) -> str:
        return self._cookie_name

    @property
    def app_name(self) -> str:
        name, _locale = self._app_metadata()
        return name

    def _app_metadata(self) -> tuple[str, str]:
        localization = self._localization_payload()
        messages = cast(dict[str, str], localization["messages"])
        return (
            messages.get("app.title") or self._assets().default_app_name,
            cast(str, localization["locale"]),
        )

    def is_enabled(self) -> bool:
        return bool(self._enabled_predicate())

    def public_viewer_count(self) -> int:
        return 0

    def bind_host(self, host: RemoteHostContext) -> None:
        self._host = host
        self._shutting_down = False
        self._web_assets = RemoteControlWebAssets(
            self._assets_directory,
            installation_id=host.installation_id,
            url_prefix=self.url_prefix,
            shared_root=self._shared_assets_directory,
        )

    def _host_context(self) -> RemoteHostContext:
        if self._host is None:
            raise RuntimeError("Remote route module has not been bound to a host")
        return self._host

    def _assets(self) -> RemoteControlWebAssets:
        if self._web_assets is None:
            raise RuntimeError("Remote web assets have not been initialized")
        return self._web_assets

    def _register_common_shell_and_auth_routes(
        self,
        app: web.Application,
        *,
        register_specific_routes: Callable[[web.Application], None],
    ) -> None:
        prefix = self.url_prefix
        app.router.add_get(prefix, self._redirect_to_trailing_slash)
        app.router.add_post(f"{prefix}/api/auth/login", self._login)
        app.router.add_post(f"{prefix}/api/logout", self._logout)
        app.router.add_get(f"{prefix}/api/bootstrap", self._bootstrap)
        register_specific_routes(app)
        app.router.add_get(f"{prefix}/{REMOTE_MANIFEST_NAME}", self._manifest)
        app.router.add_get(f"{prefix}/service-worker.js", self._service_worker)
        app.router.add_get(f"{prefix}/", self._index)
        app.router.add_get(f"{prefix}/index.html", self._index)
        app.router.add_get(f"{prefix}/{{asset:.*}}", self._asset)

    def _require_enabled(self) -> None:
        if not self.is_enabled():
            raise web.HTTPNotFound()

    def _require_same_origin(self, request: web.Request) -> None:
        origin = request.headers.get("Origin", "").rstrip("/")
        if origin != self._host_context().allowed_origin:
            raise web.HTTPForbidden(text="Cross-origin request rejected")

    def _require_session(self, request: web.Request) -> str:
        self._require_enabled()
        token = request.cookies.get(self._cookie_name, "")
        self._publish_expired_sessions()
        if not token or self._sessions.resolve(token) is None:
            raise web.HTTPUnauthorized()
        return token

    def _authorize_mutation(self, request: web.Request) -> str:
        self._require_enabled()
        self._require_same_origin(request)
        self._publish_expired_sessions()
        token = request.cookies.get(self._cookie_name, "")
        csrf_token = request.headers.get("X-CSRF-Token", "")
        if not token or self._sessions.authorize_mutation(token, csrf_token) is None:
            raise web.HTTPForbidden(text="Invalid session or CSRF token")
        return token

    def _publish_expired_sessions(self) -> None:
        if self._sessions.purge_expired():
            self._notify_inventory_changed()

    def _notify_inventory_changed(self) -> None:
        if self._host is not None:
            self._host.notify_session_inventory_changed()

    def _notify_public_viewers_changed(self) -> None:
        if self._host is not None:
            self._host.notify_public_viewers_changed()

    async def _redirect_to_trailing_slash(self, request: web.Request) -> web.StreamResponse:
        self._require_enabled()
        suffix = f"?{request.query_string}" if request.query_string else ""
        raise web.HTTPFound(location=f"{self.url_prefix}/{suffix}")

    async def _index(self, request: web.Request) -> web.StreamResponse:
        del request
        self._require_enabled()
        name, locale = self._app_metadata()
        return web.Response(
            body=self._assets().render_index_html(name=name, locale=locale),
            content_type="text/html",
            charset="utf-8",
            headers={"Cache-Control": "no-store"},
        )

    async def _service_worker(self, request: web.Request) -> web.Response:
        del request
        self._require_enabled()
        return web.Response(
            body=self._assets().service_worker,
            content_type="text/javascript",
            charset="utf-8",
            headers={
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Expires": "0",
                "Pragma": "no-cache",
                "Service-Worker-Allowed": f"{self.url_prefix}/",
            },
        )

    async def _manifest(self, request: web.Request) -> web.Response:
        self._require_enabled()
        name, locale = self._app_metadata()
        return web.Response(
            body=self._assets().render_manifest(name=name, locale=locale),
            content_type="application/manifest+json",
            headers={"Cache-Control": "no-store"},
        )

    async def _asset(self, request: web.Request) -> web.StreamResponse:
        self._require_enabled()
        requested = request.match_info.get("asset", "")
        if requested.startswith("api/") or requested == "ws":
            raise web.HTTPNotFound()
        if requested == "index.html":
            return await self._index(request)
        if requested == "service-worker.js":
            return await self._service_worker(request)
        assets = self._assets()
        if requested.startswith(f"{REMOTE_SHELL_ASSET_ROUTE}/"):
            candidate = assets.resolve_versioned(requested)
            if candidate is None:
                raise web.HTTPNotFound()
            return self._static_file_response(
                candidate,
                cache_control="public, max-age=31536000, immutable",
            )
        candidate = assets.resolve_unversioned(requested)
        if candidate is None:
            raise web.HTTPNotFound()
        cache_control = "no-store" if candidate.suffix.lower() == ".html" else "no-cache"
        return self._static_file_response(candidate, cache_control=cache_control)

    @staticmethod
    def _static_file_response(candidate: Path, *, cache_control: str) -> web.FileResponse:
        content_type = WEB_ASSET_CONTENT_TYPES.get(candidate.suffix.lower())
        if content_type is None:
            raise web.HTTPNotFound()
        return web.FileResponse(
            candidate,
            headers={
                "Cache-Control": cache_control,
                "Content-Type": content_type,
            },
        )

    async def _login(self, request: web.Request) -> web.Response:
        self._require_enabled()
        self._require_same_origin(request)
        if not self._allow_login_predicate() or not self._credentials.has_credentials():
            raise web.HTTPForbidden(text="Control sign-in is not available")

        payload = await self._strict_json(request, MAX_LOGIN_BODY_BYTES)
        if set(payload) != {"username", "password"}:
            raise web.HTTPBadRequest(text="Invalid login request")
        username = payload.get("username")
        password = payload.get("password")
        if not isinstance(username, str) or not isinstance(password, str):
            raise web.HTTPBadRequest(text="Invalid login request")

        client_address = request.remote or "<unknown>"
        rate_limit = self._rate_limiter.attempt(client_address, username)
        if not rate_limit.allowed:
            raise web.HTTPTooManyRequests(
                headers={"Retry-After": str(max(1, int(rate_limit.retry_after_seconds + 0.999)))},
                text="Too many login attempts",
            )
        session_generation = self._sessions.generation
        authenticated = await self._host_context().authenticate_with_slot(
            self._credentials,
            username,
            password,
        )
        if not authenticated:
            raise web.HTTPUnauthorized(text="Invalid username or password")
        self._rate_limiter.reset_identity(client_address, username)
        existing_token = request.cookies.get(self._cookie_name, "")
        if existing_token and self._sessions.revoke(existing_token):
            await self._close_session_websockets(existing_token, "signed_in_again")
        try:
            session_credentials = self._sessions.create(
                self._credentials.configured_username(),
                **client_metadata(request),
                expected_generation=session_generation,
            )
        except SessionGenerationChangedError as error:
            raise web.HTTPUnauthorized(text="Invalid username or password") from error
        except SessionLimitReachedError as error:
            raise web.HTTPServiceUnavailable(text="Session limit reached") from error
        self._notify_inventory_changed()

        response = self._json_response(
            {
                "ok": True,
                "csrfToken": session_credentials.csrf_token,
                **self._bootstrap_payload(session_credentials.csrf_token),
            }
        )
        response.set_cookie(
            self._cookie_name,
            session_credentials.session_token,
            secure=True,
            httponly=True,
            samesite="Strict",
            path="/",
            max_age=DEFAULT_SESSION_ABSOLUTE_TTL_SECONDS,
        )
        return response

    async def _logout(self, request: web.Request) -> web.Response:
        token = self._authorize_mutation(request)
        self._sessions.revoke(token)
        await self._close_session_websockets(token, "signed_out")
        self._notify_inventory_changed()
        response = self._json_response({"ok": True})
        response.del_cookie(self._cookie_name, path="/", secure=True, httponly=True)
        return response

    async def _bootstrap(self, request: web.Request) -> web.Response:
        token = self._require_session(request)
        session = self._sessions.touch(token)
        if session is None:
            raise web.HTTPUnauthorized()
        csrf_token = self._sessions.csrf_token(token)
        if csrf_token is None:
            raise web.HTTPUnauthorized()
        return self._json_response(self._bootstrap_payload(csrf_token, session.principal))

    def _bootstrap_payload(self, csrf_token: str, principal: str = "") -> JsonObject:
        raise NotImplementedError

    def _revocation_event(self, reason: str) -> JsonObject:
        raise NotImplementedError

    def _profile_payload(self) -> JsonObject:
        theme = "light" if self._theme_provider() == "light" else "dark"
        return {
            "id": self._profile_id,
            "name": self._profile_name,
            "displayName": self._profile_name,
            "theme": theme,
            **self._localization_payload(),
        }

    def _localization_payload(self) -> JsonObject:
        return validated_localization_payload(self._localization_provider())

    def _reserve_auth_websocket(self, session_token: str) -> None:
        active_for_session = sum(
            token == session_token for token in self._websocket_sessions.values()
        )
        reserved_for_session = self._websocket_reservations.get(session_token, 0)
        if (
            len(self._websocket_sessions) + self._websocket_reservation_count
            >= self._max_auth_websockets
        ):
            raise web.HTTPServiceUnavailable(text="WebSocket connection limit reached")
        if active_for_session + reserved_for_session >= self._max_websockets_per_session:
            raise web.HTTPTooManyRequests(text="Session WebSocket limit reached")
        self._websocket_reservation_count += 1
        self._websocket_reservations[session_token] = reserved_for_session + 1

    def _release_auth_websocket_reservation(self, session_token: str) -> None:
        reserved = self._websocket_reservations.get(session_token, 0)
        if reserved <= 1:
            self._websocket_reservations.pop(session_token, None)
        else:
            self._websocket_reservations[session_token] = reserved - 1
        self._websocket_reservation_count = max(
            0,
            self._websocket_reservation_count - 1,
        )

    def require_websocket_session(self, request: web.Request) -> str:
        self._require_enabled()
        self._require_same_origin(request)
        return self._require_session(request)

    def websocket_session_timeout(self, session_token: str) -> float | None:
        self._publish_expired_sessions()
        if self._shutting_down or not self.is_enabled():
            return None
        session = self._sessions.resolve(session_token)
        if session is None:
            return None
        remaining = min(session.idle_expires_at, session.absolute_expires_at) - time.monotonic()
        # Resolve uses the store's own clock, which can be injected by callers.
        if remaining <= 0:
            return WEBSOCKET_HEARTBEAT_SECONDS
        return min(remaining, WEBSOCKET_HEARTBEAT_SECONDS)

    @asynccontextmanager
    async def auxiliary_websocket(
        self,
        request: web.Request,
        socket: web.WebSocketResponse,
        session_token: str,
        *,
        per_session_limit: int,
    ) -> AsyncIterator[bool]:
        """Track an authenticated data socket without consuming a state socket slot."""
        async with self._auxiliary_admission_lock:
            if self._shutting_down:
                raise web.HTTPServiceUnavailable()
            self._require_enabled()
            if self.websocket_session_timeout(session_token) is None:
                raise web.HTTPUnauthorized()
            if sum(
                token == session_token for token in self._auxiliary_websocket_sessions.values()
            ) >= per_session_limit:
                raise web.HTTPTooManyRequests(text="Session auxiliary WebSocket limit reached")
            await socket.prepare(request)
            admitted = self.websocket_session_timeout(session_token) is not None
            if admitted:
                self._auxiliary_websocket_sessions[socket] = session_token
        if not admitted:
            await socket.close(code=4401, message=b"Session ended", drain=False)
            yield False
            return
        try:
            self._notify_inventory_changed()
            yield True
        finally:
            self._auxiliary_websocket_sessions.pop(socket, None)
            self._notify_inventory_changed()

    def _registered_websockets(self) -> Iterator[tuple[web.WebSocketResponse, str]]:
        return chain(self._websocket_sessions.items(), self._auxiliary_websocket_sessions.items())

    async def _send_auth(self, socket: web.WebSocketResponse, payload: JsonObject) -> None:
        await self._send_many_to_map(self._auth_websockets, socket, (payload,))

    async def _broadcast_auth(self, events: Sequence[JsonObject]) -> None:
        stale = await self._broadcast_to_map(self._auth_websockets, events)
        for socket in stale:
            self._websocket_sessions.pop(socket, None)
        if stale:
            self._notify_inventory_changed()

    @staticmethod
    async def _send_many_to_map(
        registry: dict[web.WebSocketResponse, asyncio.Lock],
        socket: web.WebSocketResponse,
        payloads: Sequence[JsonObject],
    ) -> None:
        lock = registry.get(socket)
        if lock is None:
            raise ConnectionError("WebSocket is no longer registered")
        async with lock:
            for payload in payloads:
                await asyncio.wait_for(socket.send_json(payload), timeout=1.0)

    async def _broadcast_to_map(
        self,
        registry: dict[web.WebSocketResponse, asyncio.Lock],
        events: Sequence[JsonObject],
    ) -> list[web.WebSocketResponse]:
        sockets = tuple(registry)
        if not sockets:
            return []
        deliveries = await asyncio.gather(
            *(self._send_many_to_map(registry, socket, events) for socket in sockets),
            return_exceptions=True,
        )
        stale = [
            socket
            for socket, delivery in zip(sockets, deliveries, strict=True)
            if isinstance(delivery, BaseException)
        ]
        for socket in stale:
            registry.pop(socket, None)
        if stale:
            await asyncio.gather(
                *(socket.close() for socket in stale),
                return_exceptions=True,
            )
        return stale

    async def _close_session_websockets(self, session_token: str, reason: str) -> None:
        state_sockets = [
            socket for socket, token in self._websocket_sessions.items() if token == session_token
        ]
        await asyncio.gather(*(
            socket.close(code=4401, message=b"Session revoked", drain=False)
            for socket, token in self._auxiliary_websocket_sessions.items() if token == session_token
        ), return_exceptions=True)
        if not state_sockets:
            return
        event = self._revocation_event(reason)
        for socket in state_sockets:
            try:
                await self._send_auth(socket, event)
            except (TimeoutError, ConnectionError, RuntimeError) as error:
                log.debug("Could not notify a revoked remote session: %s", error)
            finally:
                await socket.close(code=4401, message=b"Session revoked")

    def active_session_inventory(self) -> tuple[RemoteSessionInfo, ...]:
        if not self.is_enabled():
            return ()
        socket_counts: dict[str, int] = {}
        for _, token in self._registered_websockets():
            snapshot = self._sessions.resolve(token)
            if snapshot is not None:
                socket_counts[snapshot.management_id] = (
                    socket_counts.get(snapshot.management_id, 0) + 1
                )
        return tuple(
            RemoteSessionInfo(
                scope=self._scope,
                management_id=snapshot.management_id,
                principal=snapshot.principal,
                browser=snapshot.browser,
                platform=snapshot.platform,
                client_mode=snapshot.client_mode,
                remote_address=snapshot.remote_address,
                created_at_utc=snapshot.created_at_utc,
                last_activity_at_utc=snapshot.last_activity_at_utc,
                connected_socket_count=socket_counts.get(snapshot.management_id, 0),
            )
            for snapshot in self._sessions.active_sessions()
        )

    async def revoke_session(self, management_id: str) -> bool:
        token = self._sessions.revoke_management_id(management_id)
        if token is None:
            self._notify_inventory_changed()
            return False
        await self._close_session_websockets(token, "revoked_device")
        self._notify_inventory_changed()
        return True

    async def revoke_all_sessions(self) -> int:
        tokens = {token for _, token in self._registered_websockets()}
        revoked = self._sessions.revoke_all()
        for token in tokens:
            await self._close_session_websockets(token, "revoked_all")
        self._notify_inventory_changed()
        return revoked

    async def close_disabled_connections(self) -> None:
        tokens = {token for _, token in self._registered_websockets()}
        self._sessions.revoke_all()
        for token in tokens:
            await self._close_session_websockets(token, "service_disabled")
        remaining = tuple(socket for socket, _ in self._registered_websockets())
        if remaining:
            await asyncio.gather(
                *(
                    socket.close(
                        code=WSCloseCode.GOING_AWAY,
                        message=b"Remote service disabled",
                        drain=False,
                    )
                    for socket in remaining
                ),
                return_exceptions=True,
            )

    def _track_command_task(self, coro: Awaitable[Any]) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)  # type: ignore[arg-type]
        self._command_tasks.add(task)
        task.add_done_callback(self._command_task_finished)
        return task

    def _command_task_finished(self, task: asyncio.Task[Any]) -> None:
        self._command_tasks.discard(task)
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            log.error(
                "Background remote-control command failed (%s)",
                self._scope.value,
                exc_info=(type(error), error, error.__traceback__),
            )

    async def _consume_unidirectional_socket(self, socket: web.WebSocketResponse) -> None:
        async for message in socket:
            if message.type in (WSMsgType.TEXT, WSMsgType.BINARY):
                await socket.close(
                    code=1008,
                    message=b"Commands must use the HTTP endpoint",
                )
            elif message.type in (WSMsgType.ERROR, WSMsgType.CLOSE, WSMsgType.CLOSED):
                break

    async def shutdown(self) -> None:
        self._shutting_down = True
        await asyncio.gather(
            *(
                socket.close(
                    code=WSCloseCode.GOING_AWAY,
                    message=b"Server shutting down",
                    drain=False,
                )
                for socket, _ in self._registered_websockets()
            ),
            return_exceptions=True,
        )
        tasks = tuple(self._command_tasks)
        if tasks:
            _, pending = await asyncio.wait(
                tasks,
                timeout=COMMAND_SHUTDOWN_TIMEOUT_SECONDS,
            )
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

    @staticmethod
    async def _strict_json(
        request: web.Request,
        maximum_bytes: int,
        *,
        timeout_seconds: float = REQUEST_BODY_TIMEOUT_SECONDS,
    ) -> dict[str, object]:
        return await read_strict_json_object(
            request,
            maximum_bytes,
            timeout_seconds=timeout_seconds,
        )

    @staticmethod
    def _json_response(payload: JsonObject) -> web.Response:
        return json_no_store_response(payload)


class RemoteControlHttpApplication:
    """Host aiohttp application serving shared TLS trust and isolated remote modules."""

    def __init__(
        self,
        modules: Sequence[RemoteRouteModule],
        *,
        allowed_origin: str,
        installation_id: str,
        routes: RemoteProfileRoutes,
        setup_localization_provider: LocalizationProvider,
        trust_certificate: RemoteTrustCertificate | None = None,
        theme_provider: Callable[[], str] | None = None,
        session_inventory_changed: SessionInventoryCallback | None = None,
        public_viewer_count_changed: PublicViewerCountCallback | None = None,
    ) -> None:
        if not modules:
            raise ValueError("RemoteControlHttpApplication requires at least one module")
        seen_scopes: set[RemoteScope] = set()
        seen_cookies: set[str] = set()
        for module in modules:
            if module.scope in seen_scopes:
                raise ValueError(f"Duplicate remote module scope: {module.scope.value}")
            if module.cookie_name in seen_cookies:
                raise ValueError(f"Duplicate remote session cookie: {module.cookie_name}")
            seen_scopes.add(module.scope)
            seen_cookies.add(module.cookie_name)

        self._modules = tuple(modules)
        self._modules_by_scope = {module.scope: module for module in self._modules}
        self._api_prefixes = tuple(
            f"{routes.app_prefix(module.scope)}/api/" for module in self._modules
        )
        self._setup_path = routes.setup_path
        self._allowed_origin = allowed_origin.rstrip("/")
        self._allowed_host = self._allowed_origin.removeprefix("https://").casefold()
        self._trust_certificate_data = trust_certificate
        self._setup_localization_provider = setup_localization_provider
        self._theme_provider = theme_provider or (lambda: "dark")
        self._setup_page = RemoteDeviceSetupPage(application_resource_path("remote_control"))
        self._session_inventory_changed = session_inventory_changed
        self._public_viewer_count_changed = public_viewer_count_changed
        self._login_hash_tasks: set[asyncio.Task[bool]] = set()
        self._login_hash_slots = asyncio.Semaphore(_MAX_LOGIN_HASHES)

        self._app = web.Application(
            client_max_size=MAX_COMMAND_BODY_BYTES,
            middlewares=[self._security_headers_middleware],
        )
        host_context = RemoteHostContext(
            allowed_origin=self._allowed_origin,
            installation_id=installation_id,
            routes=routes,
            authenticate_with_slot=self._authenticate_credentials,
            notify_session_inventory_changed=self.publish_session_inventory,
            notify_public_viewers_changed=self.publish_public_viewer_counts,
        )
        self._app.router.add_get(TRUST_CERTIFICATE_ROUTE, self._trust_certificate)
        self._app.router.add_get(self._setup_path.rstrip("/"), self._redirect_to_device_setup)
        self._app.router.add_get(self._setup_path, self._device_setup)
        self._app.router.add_get(f"{self._setup_path}style.css", self._device_setup_stylesheet)
        for module in self._modules:
            module.bind_host(host_context)
            module.register_routes(self._app)
        self._app.on_shutdown.append(self._shutdown_modules)
        self._app.on_shutdown.append(self._shutdown_login_tasks)

    @property
    def app(self) -> web.Application:
        return self._app

    def set_trust_certificate(self, certificate: RemoteTrustCertificate) -> None:
        self._trust_certificate_data = certificate

    async def publish_snapshot(self, scope: RemoteScope | None = None) -> None:
        targets = (
            (self._modules_by_scope[scope],)
            if scope is not None and scope in self._modules_by_scope
            else self._modules
        )
        await asyncio.gather(
            *(module.publish_snapshot() for module in targets if module.is_enabled()),
            return_exceptions=False,
        )

    async def publish_profile(self, scope: RemoteScope | None = None) -> None:
        targets = (
            (self._modules_by_scope[scope],)
            if scope is not None and scope in self._modules_by_scope
            else self._modules
        )
        await asyncio.gather(
            *(module.publish_profile() for module in targets if module.is_enabled()),
            return_exceptions=False,
        )

    async def sync_module_states(self) -> None:
        for module in self._modules:
            if not module.is_enabled():
                await module.close_disabled_connections()
        self.publish_session_inventory()
        self.publish_public_viewer_counts()

    def publish_session_inventory(self) -> None:
        callback = self._session_inventory_changed
        if callback is None:
            return
        inventory: list[RemoteSessionInfo] = []
        for module in self._modules:
            inventory.extend(module.active_session_inventory())
        callback(
            tuple(
                sorted(
                    inventory,
                    key=lambda item: (
                        -int(item.connected_socket_count > 0),
                        -item.last_activity_at_utc,
                        item.scope.value,
                        item.management_id,
                    ),
                )
            )
        )

    def publish_public_viewer_counts(self) -> None:
        callback = self._public_viewer_count_changed
        if callback is None:
            return
        callback(
            {
                module.scope: (module.public_viewer_count() if module.is_enabled() else 0)
                for module in self._modules
            }
        )

    async def revoke_session(self, identifier: str) -> bool:
        parsed = parse_global_management_id(identifier)
        if parsed is not None:
            scope, management_id = parsed
            module = self._modules_by_scope.get(scope)
            if module is None:
                self.publish_session_inventory()
                return False
            return await module.revoke_session(management_id)

        if len(self._modules) == 1:
            return await self._modules[0].revoke_session(identifier)
        self.publish_session_inventory()
        return False

    async def revoke_all_sessions(self, scope: RemoteScope | None = None) -> int:
        if scope is not None:
            module = self._modules_by_scope.get(scope)
            if module is None:
                return 0
            return await module.revoke_all_sessions()
        counts = await asyncio.gather(
            *(module.revoke_all_sessions() for module in self._modules),
        )
        return sum(counts)

    @web.middleware
    async def _security_headers_middleware(
        self,
        request: web.Request,
        handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
    ) -> web.StreamResponse:
        error: web.HTTPException | None = None
        is_api = request.path.startswith(self._api_prefixes)
        try:
            if request.headers.get("Host", "").casefold() != self._allowed_host:
                raise web.HTTPForbidden(text="Host rejected")
            response = await handler(request)
        except web.HTTPException as caught:
            response = caught
            error = caught
        if error is not None and is_api:
            code = {
                400: "invalid",
                401: "unauthorized",
                403: "forbidden",
                404: "not_found",
                408: "unavailable",
                413: "invalid",
                415: "invalid",
                429: "rate_limited",
                503: "unavailable",
            }.get(error.status, "failed")
            response = web.json_response(
                {
                    "error": {
                        "code": code,
                        "message": error.text or error.reason,
                        "retryable": error.status in (408, 429, 503),
                    }
                },
                status=error.status,
                headers={
                    name: value
                    for name, value in error.headers.items()
                    if name.casefold() not in {"content-type", "content-length"}
                },
            )
            error = None
        for name, value in _SECURITY_HEADERS.items():
            response.headers[name] = value
        response.headers["Content-Security-Policy"] = _CSP
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
        if is_api or response.status == 404:
            response.headers["Cache-Control"] = "no-store"
            response.headers["Pragma"] = "no-cache"
        if error is not None:
            raise error
        return response

    async def _redirect_to_device_setup(self, _request: web.Request) -> web.StreamResponse:
        raise web.HTTPFound(location=self._setup_path, headers={"Cache-Control": "no-store"})

    async def _device_setup(self, request: web.Request) -> web.Response:
        localization = validated_localization_payload(self._setup_localization_provider())
        applications = [
            (module.app_name, f"{module.url_prefix}/")
            for module in self._modules
            if module.is_enabled()
        ]
        return web.Response(
            text=self._setup_page.render(
                locale=cast(str, localization["locale"]),
                messages=cast(dict[str, str], localization["messages"]),
                applications=applications,
                certificate=self._trust_certificate_data,
                certificate_url=TRUST_CERTIFICATE_ROUTE,
                user_agent=request.headers.get("User-Agent", ""),
                theme=self._theme_provider(),
            ),
            content_type="text/html",
            headers={"Cache-Control": "no-store"},
        )

    async def _device_setup_stylesheet(self, _request: web.Request) -> web.Response:
        return web.Response(
            body=self._setup_page.stylesheet,
            content_type="text/css",
            headers={"Cache-Control": "no-cache"},
        )

    async def _trust_certificate(self, _request: web.Request) -> web.Response:
        certificate = self._trust_certificate_data
        if certificate is None:
            raise web.HTTPNotFound()
        return web.Response(
            body=certificate.der,
            content_type="application/pkix-cert",
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": ('attachment; filename="solin-remote-root.cer"'),
            },
        )

    async def _authenticate_credentials(
        self,
        credentials: RemoteControlCredentialsStore,
        username: str,
        password: str,
    ) -> bool:
        await self._login_hash_slots.acquire()
        try:
            task = asyncio.create_task(
                asyncio.to_thread(
                    credentials.authenticate,
                    username,
                    password,
                )
            )
        except BaseException:  # noqa: BLE001 - release reserved hash slot on setup failure
            self._login_hash_slots.release()
            raise
        self._login_hash_tasks.add(task)
        task.add_done_callback(self._login_hash_finished)
        return await asyncio.shield(task)

    def _login_hash_finished(self, task: asyncio.Task[bool]) -> None:
        self._login_hash_tasks.discard(task)
        self._login_hash_slots.release()
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            log.error(
                "Remote-control password verification failed unexpectedly",
                exc_info=(type(error), error, error.__traceback__),
            )

    async def _shutdown_modules(self, _app: web.Application) -> None:
        await asyncio.gather(
            *(module.shutdown() for module in self._modules),
            return_exceptions=True,
        )

    async def _shutdown_login_tasks(self, _app: web.Application) -> None:
        login_hash_tasks = tuple(self._login_hash_tasks)
        if login_hash_tasks:
            await asyncio.gather(*login_hash_tasks, return_exceptions=True)


@dataclass(frozen=True, slots=True)
class RemoteControlHostDependencies:
    modules: tuple[RemoteRouteModule, ...]
    setup_localization_provider: LocalizationProvider
    theme_provider: Callable[[], str] | None = None
    session_inventory_changed: SessionInventoryCallback | None = None
    public_viewer_count_changed: PublicViewerCountCallback | None = None


class RemoteControlServer:
    """Own the HTTPS/aiohttp event loop on a dedicated, stoppable thread."""

    def __init__(self, dependencies: RemoteControlHostDependencies) -> None:
        self._dependencies = dependencies
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._application: RemoteControlHttpApplication | None = None
        self._runner: web.AppRunner | None = None
        self._ssl_context: ssl.SSLContext | None = None
        self._started = threading.Event()
        self._start_error: BaseException | None = None
        self._binding: RemoteControlServerBinding | None = None
        self._lock = threading.RLock()

    @property
    def binding(self) -> RemoteControlServerBinding | None:
        with self._lock:
            return self._binding

    @property
    def is_running(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive() and self._start_error is None

    def start(self, binding: RemoteControlServerBinding, *, timeout_seconds: float = 8.0) -> None:
        with self._lock:
            if self.is_running:
                if self._binding == binding:
                    return
                raise RuntimeError("Remote-control server is already running")
            self._binding = binding
            self._started.clear()
            self._start_error = None
            self._thread = threading.Thread(
                target=self._thread_main,
                name="solin-remote-control",
                daemon=False,
            )
            self._thread.start()
        if not self._started.wait(timeout_seconds):
            self.stop()
            raise TimeoutError("Timed out starting the remote-control server")
        if self._start_error is not None:
            error = self._start_error
            self.stop()
            raise RuntimeError("Could not start the remote-control server") from error

    def publish_snapshot(self, scope: RemoteScope | None = None) -> None:
        loop = self._loop
        application = self._application
        if loop is None or application is None or not loop.is_running():
            return
        asyncio.run_coroutine_threadsafe(application.publish_snapshot(scope), loop)

    def publish_profile(self, scope: RemoteScope | None = None) -> None:
        loop = self._loop
        application = self._application
        if loop is None or application is None or not loop.is_running():
            return
        asyncio.run_coroutine_threadsafe(application.publish_profile(scope), loop)

    def sync_module_states(self) -> Future[None] | None:
        loop = self._loop
        application = self._application
        if loop is None or application is None or not loop.is_running():
            return None
        return asyncio.run_coroutine_threadsafe(application.sync_module_states(), loop)

    def revoke_session(self, identifier: str) -> Future[bool] | None:
        loop = self._loop
        application = self._application
        if loop is None or application is None or not loop.is_running():
            return None
        return asyncio.run_coroutine_threadsafe(
            application.revoke_session(identifier),
            loop,
        )

    def revoke_all_sessions(self, scope: RemoteScope | None = None) -> Future[int] | None:
        loop = self._loop
        application = self._application
        if loop is None or application is None or not loop.is_running():
            return None
        return asyncio.run_coroutine_threadsafe(application.revoke_all_sessions(scope), loop)

    def reload_tls(self, identity: TLSIdentity, *, timeout_seconds: float = 8.0) -> None:
        """Replace the leaf certificate without interrupting clients or sessions."""

        loop = self._loop
        context = self._ssl_context
        application = self._application
        if loop is None or context is None or application is None or not loop.is_running():
            raise RuntimeError("Remote-control server is not running")
        future = asyncio.run_coroutine_threadsafe(
            self._reload_tls_identity(context, application, identity),
            loop,
        )
        try:
            future.result(timeout_seconds)
        except TimeoutError:
            future.cancel()
            raise TimeoutError("Timed out reloading the remote-control certificate") from None

    def stop(self, *, timeout_seconds: float = 8.0) -> None:
        with self._lock:
            thread = self._thread
            loop = self._loop
        if thread is None:
            return
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(loop.stop)
        if thread is not threading.current_thread():
            thread.join(timeout_seconds)
        if thread.is_alive():
            raise TimeoutError("Timed out stopping the remote-control server")
        with self._lock:
            self._thread = None
            self._loop = None
            self._application = None
            self._runner = None

    def _thread_main(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._start_async())
            self._started.set()
            loop.run_forever()
        except BaseException as error:  # noqa: BLE001 - thread startup boundary
            self._start_error = error
            self._started.set()
            log.exception("Remote-control server thread failed")
        finally:
            try:
                loop.run_until_complete(self._cleanup_async())
                loop.run_until_complete(loop.shutdown_asyncgens())
                loop.run_until_complete(loop.shutdown_default_executor())
            finally:
                loop.close()

    async def _start_async(self) -> None:
        binding = self._binding
        if binding is None:
            raise RuntimeError("Missing remote-control binding")
        application = RemoteControlHttpApplication(
            self._dependencies.modules,
            allowed_origin=binding.origin,
            installation_id=binding.tls_identity.installation_id,
            routes=binding.routes,
            setup_localization_provider=self._dependencies.setup_localization_provider,
            trust_certificate=RemoteTrustCertificate.from_identity(binding.tls_identity),
            theme_provider=self._dependencies.theme_provider,
            session_inventory_changed=self._dependencies.session_inventory_changed,
            public_viewer_count_changed=self._dependencies.public_viewer_count_changed,
        )
        runner = web.AppRunner(
            application.app,
            access_log=log,
            keepalive_timeout=30.0,
        )
        await runner.setup()
        ssl_context = _build_ssl_context(binding.tls_identity)
        self._ssl_context = ssl_context
        site = web.TCPSite(
            runner,
            binding.host,
            binding.port,
            ssl_context=ssl_context,
            shutdown_timeout=5.0,
        )
        await site.start()
        self._application = application
        self._runner = runner

    async def _cleanup_async(self) -> None:
        runner = self._runner
        if runner is not None:
            await runner.cleanup()
        self._ssl_context = None

    @staticmethod
    async def _reload_tls_identity(
        context: ssl.SSLContext,
        application: RemoteControlHttpApplication,
        identity: TLSIdentity,
    ) -> None:
        _build_ssl_context(identity)
        certificate = RemoteTrustCertificate.from_identity(identity)
        context.load_cert_chain(
            certfile=str(identity.certificate_path),
            keyfile=str(identity.private_key_path),
        )
        application.set_trust_certificate(certificate)


def _build_ssl_context(identity: TLSIdentity) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.options |= ssl.OP_NO_COMPRESSION
    context.load_cert_chain(
        certfile=str(identity.certificate_path),
        keyfile=str(identity.private_key_path),
    )
    return context


async def read_strict_json_object(
    request: web.Request,
    maximum_bytes: int,
    *,
    timeout_seconds: float = REQUEST_BODY_TIMEOUT_SECONDS,
) -> dict[str, object]:
    if request.content_length is not None and request.content_length > maximum_bytes:
        raise web.HTTPRequestEntityTooLarge(
            max_size=maximum_bytes,
            actual_size=request.content_length,
        )
    if request.content_type != "application/json":
        raise web.HTTPUnsupportedMediaType(text="Expected application/json")

    async def read_bounded() -> bytes:
        body = bytearray()
        while len(body) <= maximum_bytes:
            chunk = await request.content.read(min(65_536, maximum_bytes + 1 - len(body)))
            if not chunk:
                break
            body.extend(chunk)
        return bytes(body)

    try:
        raw = await asyncio.wait_for(
            read_bounded(),
            timeout=timeout_seconds,
        )
    except TimeoutError as error:
        raise web.HTTPRequestTimeout(text="Request body timed out") from error
    if len(raw) > maximum_bytes:
        raise web.HTTPRequestEntityTooLarge(max_size=maximum_bytes, actual_size=len(raw))
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise web.HTTPBadRequest(text="Invalid JSON") from error
    if not isinstance(value, dict):
        raise web.HTTPBadRequest(text="Expected a JSON object")
    return value


def json_no_store_response(payload: JsonObject) -> web.Response:
    return web.json_response(
        payload,
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )


def validated_localization_payload(payload: object) -> JsonObject:
    if not isinstance(payload, dict):
        raise TypeError("localization_provider must return an object")
    locale = payload.get("locale")
    raw_messages = payload.get("messages")
    if not isinstance(locale, str) or not locale:
        raise TypeError("localization_provider must return a locale string")
    if not isinstance(raw_messages, dict):
        raise TypeError("localization_provider must return a messages object")
    messages: dict[str, JsonValue] = {}
    for key, value in raw_messages.items():
        if not isinstance(key, str) or not key or not isinstance(value, str):
            raise TypeError("localization messages must contain string keys and values")
        messages[key] = value
    return {"locale": locale, "messages": messages}


def client_metadata(request: web.Request) -> dict[str, str]:
    user_agent = request.headers.get("User-Agent", "")[:512]
    browser = ""
    for marker, name in (
        ("EdgA/", "Edge"),
        ("EdgiOS/", "Edge"),
        ("Edg/", "Edge"),
        ("CriOS/", "Chrome"),
        ("Chrome/", "Chrome"),
        ("FxiOS/", "Firefox"),
        ("Firefox/", "Firefox"),
        ("Safari/", "Safari"),
    ):
        if marker in user_agent:
            browser = name
            break
    platform = ""
    for marker, name in (
        ("Android", "Android"),
        ("iPhone", "iPhone"),
        ("iPad", "iPad"),
        ("Windows", "Windows"),
        ("Macintosh", "macOS"),
        ("Linux", "Linux"),
    ):
        if marker in user_agent:
            platform = name
            break
    return {
        "browser": browser,
        "platform": platform,
        "client_mode": (
            "standalone"
            if request.headers.get("X-Solin-Display-Mode", "").casefold() == "standalone"
            else "browser"
        ),
        "remote_address": request.remote or "",
    }
