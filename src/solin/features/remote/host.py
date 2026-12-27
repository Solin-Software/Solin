"""Coordinate the authenticated apps on the Qt thread, with serialized TLS and listener work."""

from __future__ import annotations

from concurrent.futures import Future
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING, cast

from PySide6.QtCore import QLocale, QObject, Qt, Signal, Slot
from PySide6.QtGui import QGuiApplication

from solin.core.color_scheme import web_theme
from solin.core.lan import LanInterface
from solin.core.languages import resolve_locale
from solin.core.remote_control.certificates import TLSCertificateStore, TLSIdentity
from solin.core.remote_control.features import (
    DEFAULT_MEDIA_REMOTE_FEATURE_FLAGS,
    DEFAULT_TIMER_REMOTE_FEATURE_FLAGS,
    TimerRemoteHandAlertPolicy,
)
from solin.core.remote_control.paths import WEB_ROOT
from solin.core.remote_control.security import (
    InMemorySessionStore,
    LoginRateLimiter,
    RemoteControlCredentialsStore,
    RemoteScope,
    RemoteSessionInfo,
)
from solin.core.remote_control.server import (
    RemoteControlHostDependencies,
    RemoteControlServer,
    RemoteControlServerBinding,
)
from solin.core.remote_control.settings import REMOTE_CONTROL_PORT, RemoteControlSettingsSnapshot
from solin.core.remote_control.transport import InternetBinding
from solin.core.remote_control.urls import RemoteProfileRoutes
from solin.core.tasks import Tasks

from ..profiles.remote_links import RemoteLinks
from ..timer.clock_output import ClockOutput
from ..timer.workspace import TimerWorkspace
from .localization import (
    remote_device_setup_localization,
    remote_media_localization,
    remote_timer_localization,
)
from .media import RemoteMediaAdapter
from .publication import Publication
from .scenes import RemoteScenesAdapter
from .timer import RemoteTimerAdapter

if TYPE_CHECKING:
    from ..profiles.session import ProfileSession


@dataclass(slots=True)
class _Access:
    """Capabilities are closed synchronously before network cleanup is queued."""

    scope: RemoteScope
    credentials: RemoteControlCredentialsStore
    directory: Path
    profile_id: str
    limiter: LoginRateLimiter = field(default_factory=LoginRateLimiter)
    enabled: Event = field(default_factory=Event)
    sessions: InMemorySessionStore = field(init=False)

    def __post_init__(self) -> None:
        self.sessions = InMemorySessionStore(
            scope=self.scope,
            directory=self.directory,
            profile_id=self.profile_id,
            credentials=self.credentials,
        )

    def close(self) -> None:
        self.enabled.clear()
        self.sessions.suspend()


class RemoteHost(QObject):
    changed = Signal()
    idle = Signal()
    _internet_state = Signal(object, str)
    _inventory = Signal(object, object)
    _viewers = Signal(object, object)
    _revoked = Signal(object, str, bool)

    def __init__(self, session: ProfileSession, directory: Path, parent: QObject):
        super().__init__(parent)
        self._session = session
        self._clock = cast(ClockOutput, cast(TimerWorkspace, session.timer).clock)
        self._tls = TLSCertificateStore(directory)
        self._tasks = Tasks(self, concurrency=1)
        self._tasks.idle.connect(self.idle)
        self._options = session.settings.remote
        self._interface: LanInterface | None = None
        self._requested: set[RemoteScope] = set()
        self._server: RemoteControlServer | None = None
        self._activation: Event | None = None
        self._publication: Publication | None = None
        self._internet_state.connect(self._on_internet_state)
        self.internet_status = "off"
        self._closed = False
        self._renewing = False
        self.failure = False
        self.renewal_failed = False
        self.binding: RemoteControlServerBinding | InternetBinding | None = None
        self.sessions: tuple[RemoteSessionInfo, ...] = ()
        self.public_viewers = 0
        self.pending: set[str] = set()
        self.revocation_failed = False
        self._inventory.connect(self._set_inventory)
        self._viewers.connect(self._set_viewers)
        self._revoked.connect(self._complete_revocation)
        self._access = {
            scope: _Access(scope, RemoteControlCredentialsStore(record), directory, session.profile_id)
            for scope, record in (
                (RemoteScope.MEDIA, self._options.media_credentials),
                (RemoteScope.TIMER, self._options.timer_credentials),
            )
        }
        self.media = RemoteMediaAdapter(session, self._access[RemoteScope.MEDIA].credentials, self)
        self.timer = RemoteTimerAdapter(session, self._access[RemoteScope.TIMER].credentials, self)
        self.scenes = (
            RemoteScenesAdapter(session, self) if DEFAULT_MEDIA_REMOTE_FEATURE_FLAGS.allow_scenes else None
        )
        self.media.snapshot_updated.connect(self._media_snapshot)
        self.media.catalog_status_changed.connect(self.changed)
        self.media.catalog_became_ready.connect(self._sync, Qt.ConnectionType.QueuedConnection)
        self.timer.snapshot_updated.connect(self._timer_snapshot)
        if self.scenes:
            self.scenes.snapshot_updated.connect(self._media_snapshot)
        for adapter in self._adapters():
            adapter.idle.connect(self.idle)
        self._localize()
        self._theme = web_theme()
        QGuiApplication.styleHints().colorSchemeChanged.connect(self._theme_changed)

    def _adapters(self):
        return (self.media, self.timer, self.scenes) if self.scenes else (self.media, self.timer)

    @property
    def running(self) -> bool:
        return self._tasks.running or any(adapter.running for adapter in self._adapters())

    @Slot()
    def _theme_changed(self) -> None:
        self._theme = web_theme()
        self.publish_profile()

    def publish_profile(self) -> None:
        if self._server:
            self._server.publish_profile()

    def _localize(self) -> None:
        locale = resolve_locale(self._session.settings.data.options.language or QLocale.system().name())
        location = self._options.location_name
        self._setup_text = remote_device_setup_localization(locale)
        self._media_text = remote_media_localization(locale, location)
        self._timer_text = remote_timer_localization(locale, location)

    def language_changed(self) -> None:
        self._localize()
        self.media.on_language_changed()
        self.timer.on_language_changed()
        self.publish_profile()

    def configure(self, options: RemoteControlSettingsSnapshot, interface: LanInterface | None) -> None:
        if self._closed:
            return
        previous, self._options = self._options, options
        if previous.internet != options.internet or self._interface != interface:
            self._disconnect()
            self._interface = interface
        if previous.location_name != options.location_name:
            self._localize()
            self.publish_profile()
        for scope, was_enabled, enabled in (
            (RemoteScope.MEDIA, previous.media_enabled, options.media_enabled),
            (RemoteScope.TIMER, previous.timer_enabled, options.timer_enabled),
        ):
            if (previous.enabled and not options.enabled) or (was_enabled and not enabled):
                self._invalidate(self._access[scope])
        for scope, before, after in (
            (RemoteScope.MEDIA, previous.media_credentials, options.media_credentials),
            (RemoteScope.TIMER, previous.timer_credentials, options.timer_credentials),
        ):
            if before != after:
                access = self._access[scope]
                self._invalidate(access)
                if scope == RemoteScope.TIMER:
                    self.timer.abort_pending_commands()
                else:
                    self.media.abort_pending_commands()
                    if self.scenes:
                        self.scenes.abort_pending_commands()
                access.credentials.set_record(after)
                access.limiter.clear()
                if self._server:
                    self._server.revoke_all_sessions(scope)
        ready = (options.internet or interface is not None) and options.enabled
        media = ready and options.media_enabled and options.media_credentials is not None
        timer = (
            ready
            and options.timer_enabled
            and (
                options.timer_credentials is not None
                or not DEFAULT_TIMER_REMOTE_FEATURE_FLAGS.require_credentials
            )
        )
        self._requested = {
            scope for scope, enabled in ((RemoteScope.MEDIA, media), (RemoteScope.TIMER, timer)) if enabled
        }
        self.media.set_active(media)
        if self.scenes:
            self.scenes.set_active(media)
        self.timer.set_active(timer)
        self._sync()

    def _invalidate(self, access: _Access) -> None:
        access.sessions.invalidate()
        self._tasks.start(lambda _: access.sessions.flush_revocations(), self._purged)

    def _purged(self, ok: bool | None) -> None:
        if not ok and not self._closed:
            self.revocation_failed = True
            self.changed.emit()

    @Slot(object, str)
    def _on_internet_state(self, server: RemoteControlServer, status: str) -> None:
        if server is self._server and self._publication:
            self.internet_status = status
            self.changed.emit()

    def rotate_link(self) -> None:
        if self._closed or self.internet_status != "online" or not isinstance(self.binding, InternetBinding):
            return
        origin = self.binding.origin
        self._disconnect()
        for access in self._access.values():
            access.sessions.invalidate_origin(origin)
            self._tasks.start(lambda _, sessions=access.sessions: sessions.flush_revocations(), self._purged)
        self._start(None, rotate=True)

    def serving(self, scope: RemoteScope) -> bool:
        return self.binding is not None and self._access[scope].enabled.is_set()

    @Slot()
    def _sync(self) -> None:
        if self._closed:
            return
        interface = self._interface
        if (not interface and not self._options.internet) or not self._requested:
            self._disconnect()
            return
        # Only gate first publication on the catalog. During a refresh the adapter
        # rejects stale commands while existing viewers keep their last snapshot.
        desired = self._requested.copy()
        if not self.media.is_ready and not self.serving(RemoteScope.MEDIA):
            desired.discard(RemoteScope.MEDIA)
        if not desired:
            self._disconnect()
            return
        if not self._server:
            self._start(interface)
            return
        if not self.binding:
            return
        updated = False
        for scope, access in self._access.items():
            allowed = scope in desired
            if access.enabled.is_set() != allowed:
                updated = True
                if allowed:
                    access.enabled.set()
                else:
                    access.close()
        if updated:
            self._server.sync_module_states()
            self._server.publish_snapshot()
            self._server.publish_profile()
            self._clock.set_remote_hand_available(
                RemoteScope.TIMER in desired
                and DEFAULT_TIMER_REMOTE_FEATURE_FLAGS.hand_alert_policy
                != TimerRemoteHandAlertPolicy.DISABLED
            )
            self.changed.emit()

    def _start(self, interface: LanInterface | None, *, rotate: bool = False) -> None:
        self.failure = False
        code = self._session.settings.remote_code
        if not code:
            self.failure = True
            self.changed.emit()
            return
        media = self._access[RemoteScope.MEDIA]
        timer = self._access[RemoteScope.TIMER]
        shared = WEB_ROOT / "shared"
        media_module = self.media.build_http_module(
            sessions=media.sessions,
            rate_limiter=media.limiter,
            assets_directory=WEB_ROOT / "media",
            shared_assets_directory=shared,
            localization_provider=lambda: self._media_text,
            enabled_predicate=media.enabled.is_set,
            theme_provider=lambda: self._theme,
            scenes=self.scenes.operations if self.scenes else None,
        )
        timer_module = self.timer.build_http_module(
            sessions=timer.sessions,
            rate_limiter=timer.limiter,
            assets_directory=WEB_ROOT / "timer",
            shared_assets_directory=shared,
            localization_provider=lambda: self._timer_text,
            enabled_predicate=timer.enabled.is_set,
            theme_provider=lambda: self._theme,
        )
        server = RemoteControlServer(
            RemoteControlHostDependencies(
                modules=(media_module, timer_module),
                setup_localization_provider=lambda: self._setup_text,
                theme_provider=lambda: self._theme,
                session_inventory_changed=lambda sessions: self._inventory.emit(server, sessions),
                public_viewer_count_changed=lambda counts: self._viewers.emit(server, counts),
            )
        )
        self._server = server
        tls = self._tls

        routes = RemoteProfileRoutes(code)
        publication = None
        if self._options.internet:
            publication = Publication(
                RemoteLinks(self._session.storage.database, self._session.profile_id),
                lambda status: self._internet_state.emit(server, status),
            )
            self._publication = publication
            self.internet_status = "rotating" if rotate else "connecting"

        def start(cancelled: Event) -> RemoteControlServerBinding | InternetBinding | None:
            if publication is not None:
                return publication.start(server, routes, rotate=rotate)
            if interface is None:
                raise RuntimeError("Missing local interface")
            identity = tls.load_or_create(interface.ipv4_address)
            binding = RemoteControlServerBinding(
                str(interface.ipv4_address), REMOTE_CONTROL_PORT, identity, routes
            )
            if cancelled.is_set():
                return None
            server.start(binding)
            return binding

        def started(binding: RemoteControlServerBinding | InternetBinding | None) -> None:
            self._activation = None
            if binding is None:
                self.failure = publication is None
                if publication and self.internet_status in ("connecting", "rotating"):
                    self.internet_status = "failed"
                self._publication = None
                self._server = None
                self.changed.emit()
                return
            self.binding = binding
            self._sync()
            self.changed.emit()

        self._activation = self._tasks.start(start, started)
        self.changed.emit()

    def check(self) -> None:
        self.media.retry_failed_catalog()
        if self._options.internet and self._server is None and self.internet_status == "failed":
            self._sync()
            return
        server, binding = self._server, self.binding
        if not server or not binding or self._renewing:
            return
        if not server.is_running:
            self._disconnect()
            self._sync()
            return
        if isinstance(binding, InternetBinding) or not self._tls.renewal_due(binding.tls_identity):
            return
        self._renewing = True
        tls = self._tls

        def renew(_: Event) -> TLSIdentity:
            identity = tls.load_or_create(binding.host)
            server.reload_tls(identity)
            return identity

        def renewed(result: TLSIdentity | None) -> None:
            if server is not self._server:
                return
            self._renewing = False
            self.renewal_failed = result is None
            if result:
                self.binding = server.binding
            self.changed.emit()

        self._tasks.start(renew, renewed)

    @Slot()
    def _media_snapshot(self) -> None:
        if self._server and self.serving(RemoteScope.MEDIA):
            self._server.publish_snapshot(RemoteScope.MEDIA)

    @Slot()
    def _timer_snapshot(self) -> None:
        if self._server and self.serving(RemoteScope.TIMER):
            self._server.publish_snapshot(RemoteScope.TIMER)

    @Slot(object, object)
    def _set_inventory(self, server: RemoteControlServer, sessions: tuple[RemoteSessionInfo, ...]) -> None:
        if server is self._server:
            self.sessions = sessions
            self.changed.emit()

    @Slot(object, object)
    def _set_viewers(self, server: RemoteControlServer, counts: dict[RemoteScope, int]) -> None:
        if server is self._server:
            self.public_viewers = counts.get(RemoteScope.TIMER, 0)
            self.changed.emit()

    def revoke(self, identifier: str = "") -> None:
        server = self._server
        if not server or identifier in self.pending or "" in self.pending:
            return
        self.pending.add(identifier)
        self.revocation_failed = False
        self.changed.emit()
        future = server.revoke_session(identifier) if identifier else server.revoke_all_sessions()

        def done(result: Future[bool] | Future[int]) -> None:
            ok = (
                not result.cancelled()
                and result.exception() is None
                and (not identifier or bool(result.result()))
            )
            self._revoked.emit(server, identifier, ok)

        if future is None:
            self._complete_revocation(server, identifier, False)
        else:
            future.add_done_callback(done)

    @Slot(object, str, bool)
    def _complete_revocation(self, server: RemoteControlServer, identifier: str, ok: bool) -> None:
        if server is self._server:
            self.pending.discard(identifier)
            self.revocation_failed = not ok
            self.changed.emit()

    def _disconnect(self) -> None:
        if self._activation:
            self._activation.set()
            self._activation = None
        server, self._server = self._server, None
        publication, self._publication = self._publication, None
        self.internet_status = "off"
        if publication:
            publication.cancelled.set()
        self.failure = self.renewal_failed = self._renewing = False
        if not server:
            return
        self.binding = None
        for access in self._access.values():
            access.close()
        self._clock.set_remote_hand_available(False)
        for adapter in self._adapters():
            adapter.abort_pending_commands()
        self.media.clear_runtime_caches()
        self.pending.clear()
        self.revocation_failed = False
        self.sessions = ()
        self.public_viewers = 0

        def stop(_: Event) -> None:
            try:
                if publication:
                    publication.stop()
            finally:
                server.stop()

        self._tasks.start(stop, lambda _: None)
        self.changed.emit()

    def stop(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._disconnect()
        for adapter in self._adapters():
            adapter.stop()

    def shutdown(self) -> None:
        self.stop()
        self._tasks.shutdown(cancel_pending=False)
        for adapter in self._adapters():
            adapter.shutdown()
