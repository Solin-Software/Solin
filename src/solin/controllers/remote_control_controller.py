"""Main-thread coordinator for Solin's shared local HTTPS remote-control host."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
import logging
from pathlib import Path
import time
from typing import Any, TYPE_CHECKING

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from ..core.i18n.remote_control import (
    remote_device_setup_localization,
    remote_media_localization,
    remote_timer_localization,
)
from ..core.remote_control.features import (
    DEFAULT_TIMER_REMOTE_FEATURE_FLAGS,
    TimerRemoteFeatureFlags,
)
from ..core.remote_control.media.state import RemoteControlStateStore
from ..core.remote_control.network import (
    LanInterface,
    discover_lan_interfaces,
    resolve_selected_interface,
)
from ..core.remote_control.runtime_status import RemoteControlRuntimeStatus
from ..core.remote_control.security import (
    InMemorySessionStore,
    LoginRateLimiter,
    RemoteControlCredentialsStore,
    RemoteScope,
)
from ..core.remote_control.settings import (
    REMOTE_CONTROL_PORT,
    NetworkInterfaceSelection,
    RemoteControlSettingsStore,
)
from ..core.remote_control.timer.state import RemoteTimerStateStore
from ..core.remote_control.urls import RemoteProfileRoutes
from ..core.timer.hand_alert import TimerHandAlert
from ..styles.theme import current_theme_scheme
from .remote_media_adapter import RemoteMediaAdapter, RemoteMediaAdapterDependencies
from .remote_scenes_adapter import RemoteScenesAdapter, RemoteScenesDependencies
from .remote_timer_adapter import RemoteTimerAdapter, RemoteTimerAdapterDependencies


log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from ..core.remote_control.certificates import TLSIdentity
    from ..core.remote_control.server import RemoteControlServer
    from .projection_playback_operations import ProjectionPlaybackOperations
    from .timer_operations import TimerOperations


@dataclass(frozen=True, slots=True)
class RemoteControlDependencies:
    runtime_paths: Any
    active_profile_id: str
    active_profile_name: str
    active_profile_locale: Callable[[], str]
    profile_remote_code: str | None
    ensure_remote_code: Callable[[], str]
    settings: RemoteControlSettingsStore
    media_credentials: RemoteControlCredentialsStore
    timer_credentials: RemoteControlCredentialsStore
    playlist_repository: Any
    meeting_tree_store: Any
    watched_folder_settings: Any
    watched_folder_playlist_store: Any
    playlist_thumbnail_store: Any
    meeting_thumbnail_store: Any
    media_thumbnail_extractor: Any
    projection_session: Any
    projection_playback: ProjectionPlaybackOperations
    media_controller: Any
    media_projection: Any
    projection_stop: Any
    timer_operations: TimerOperations
    timer_feature_flags: TimerRemoteFeatureFlags = DEFAULT_TIMER_REMOTE_FEATURE_FLAGS
    scenes: RemoteScenesDependencies | None = None


@dataclass(frozen=True, slots=True)
class _RuntimeMessage:
    running: bool
    translate: Callable[[], str]
    status: str | None


class RemoteControlController(QObject):
    """Main-thread coordinator hosting isolated Media and Timer remote web apps."""

    session_inventory_reported = Signal(object)
    public_viewers_reported = Signal(object)
    runtime_status_reported = Signal(object)
    session_revocation_reported = Signal(str, bool)

    def __init__(self, dependencies: RemoteControlDependencies, parent: QObject) -> None:
        super().__init__(parent)
        self._dependencies = dependencies
        self._routes = (
            RemoteProfileRoutes(dependencies.profile_remote_code)
            if dependencies.profile_remote_code is not None
            else None
        )
        self._media_sessions = InMemorySessionStore(scope=RemoteScope.MEDIA)
        self._timer_sessions = InMemorySessionStore(scope=RemoteScope.TIMER)
        self._media_rate_limiter = LoginRateLimiter()
        self._timer_rate_limiter = LoginRateLimiter()
        self._tls_store: Any | None = None
        self._server: RemoteControlServer | None = None
        self._tls_identity: TLSIdentity | None = None
        self._next_tls_renewal_attempt_at = 0.0
        self._started = False
        self._stopped = False
        self._media_serving = False
        self._timer_serving = False
        self._runtime_message: _RuntimeMessage | None = None

        locale_code = dependencies.active_profile_locale()
        self._setup_localization = remote_device_setup_localization(locale_code)
        self._refresh_app_localization(locale_code)

        self._media_adapter = RemoteMediaAdapter(
            RemoteMediaAdapterDependencies(
                active_profile_id=dependencies.active_profile_id,
                active_profile_name=dependencies.active_profile_name,
                credentials=dependencies.media_credentials,
                playlist_repository=dependencies.playlist_repository,
                meeting_tree_store=dependencies.meeting_tree_store,
                watched_folder_settings=dependencies.watched_folder_settings,
                watched_folder_playlist_store=dependencies.watched_folder_playlist_store,
                playlist_thumbnail_store=dependencies.playlist_thumbnail_store,
                meeting_thumbnail_store=dependencies.meeting_thumbnail_store,
                media_thumbnail_extractor=dependencies.media_thumbnail_extractor,
                projection_session=dependencies.projection_session,
                projection_playback=dependencies.projection_playback,
                media_controller=dependencies.media_controller,
                media_projection=dependencies.media_projection,
                projection_stop=dependencies.projection_stop,
            ),
            self,
        )
        self._timer_adapter = RemoteTimerAdapter(
            RemoteTimerAdapterDependencies(
                active_profile_id=dependencies.active_profile_id,
                active_profile_name=dependencies.active_profile_name,
                credentials=dependencies.timer_credentials,
                timer_operations=dependencies.timer_operations,
                feature_flags=dependencies.timer_feature_flags,
            ),
            self,
        )

        self._media_adapter.snapshot_updated.connect(self._on_media_snapshot_updated)
        self._media_adapter.catalog_became_ready.connect(self.reconfigure)
        self._timer_adapter.snapshot_updated.connect(self._on_timer_snapshot_updated)
        scenes = dependencies.scenes
        self._scenes_adapter = (
            RemoteScenesAdapter(scenes, self) if scenes is not None and scenes.flags.allow_scenes
            else None
        )
        if self._scenes_adapter is not None:
            self._scenes_adapter.snapshot_updated.connect(self._on_media_snapshot_updated)

        self._runtime_timer = QTimer(self)
        self._runtime_timer.setInterval(15_000)
        self._runtime_timer.timeout.connect(self._reconcile_runtime)

    @property
    def media_state(self) -> RemoteControlStateStore:
        return self._media_adapter.state

    @property
    def timer_state(self) -> RemoteTimerStateStore:
        return self._timer_adapter.state

    @Slot(object)
    def set_timer_hand_alert(self, alert: TimerHandAlert) -> None:
        if not self._stopped:
            self._timer_adapter.set_hand_alert(alert)

    @property
    def is_running(self) -> bool:
        return self._server is not None and self._server.is_running

    @property
    def media_active(self) -> bool:
        return self.is_running and self._media_serving

    @property
    def timer_active(self) -> bool:
        return self.is_running and self._timer_serving

    def start(self) -> None:
        if self._started or self._stopped:
            return
        self._started = True
        self.reconfigure()
        if not self._stopped:
            self._runtime_timer.start()

    def stop(self) -> None:
        if self._stopped:
            if self._server is not None:
                self._stop_server()
            return
        self._stopped = True
        self._runtime_message = None
        self._runtime_timer.stop()
        self._media_serving = False
        self._timer_serving = False
        self._media_adapter.stop()
        if self._scenes_adapter is not None:
            self._scenes_adapter.set_active(False)
        self._timer_adapter.stop()
        self._media_sessions.revoke_all()
        self._timer_sessions.revoke_all()
        self._stop_server()
        self.session_inventory_reported.emit(())
        self.public_viewers_reported.emit({})

    @Slot()
    def invalidate_media_catalog(self) -> None:
        if not self._stopped:
            self._media_adapter.invalidate_catalog()

    @Slot()
    def reconfigure(self) -> None:
        if self._stopped:
            return
        settings = self._dependencies.settings
        master_enabled = bool(settings.enabled())
        if not master_enabled:
            self._teardown_all()
            self._show_runtime_status(
                running=False,
                message=lambda: self.tr("Remote control is disabled."),
                status="pending",
            )
            return

        selection = settings.network_selection()
        if selection is None:
            self._teardown_all()
            self._show_runtime_status(
                running=False,
                message=lambda: self.tr("Select a private network to start remote control."),
            )
            return

        interface = self._resolve_selected_interface(selection)
        if interface is None:
            self._teardown_all()
            self._show_runtime_status(
                running=False,
                message=lambda: self.tr("The selected network is not currently available."),
            )
            return

        media_requested = bool(settings.media_enabled())
        timer_requested = bool(settings.timer_enabled())
        media_creds_ok = self._dependencies.media_credentials.has_credentials()
        timer_creds_ok = (
            self._dependencies.timer_credentials.has_credentials()
            or not self._dependencies.timer_feature_flags.require_credentials
        )

        media_eligible = media_requested and media_creds_ok
        timer_eligible = timer_requested and timer_creds_ok

        self._media_adapter.set_active(media_eligible)
        if self._scenes_adapter is not None:
            self._scenes_adapter.set_active(media_eligible)
        self._timer_adapter.set_active(timer_eligible)

        if not media_eligible and not timer_eligible:
            self._teardown_server_only()
            if media_requested and not media_creds_ok:
                message_fn: Callable[[], str] = lambda: self.tr(
                    "Save Media credentials to start Media remote control."
                )
                status: str | None = "error"
            elif timer_requested and not timer_creds_ok:
                message_fn = lambda: self.tr(
                    "Save Timer credentials to start Timer remote control."
                )
                status = "error"
            else:
                message_fn = lambda: self.tr(
                    "Enable Media or Timer remote control to start accepting connections."
                )
                status = "ready"
            self._show_runtime_status(running=False, message=message_fn, status=status)
            return

        media_ready = media_eligible and self._media_adapter.is_ready
        if not media_ready and not timer_eligible:
            self._teardown_server_only()
            self._show_runtime_status(
                running=False,
                message=lambda: self.tr("Remote control is preparing the media catalog."),
                status="pending",
            )
            return

        current_binding = getattr(self._server, "binding", None)
        if (
            self.is_running
            and self._server is not None
            and current_binding is not None
            and current_binding.host == str(interface.ipv4_address)
        ):
            self._media_serving = media_ready
            self._timer_serving = timer_eligible
            self._server.sync_module_states()
            if self._media_serving:
                self._server.publish_snapshot(RemoteScope.MEDIA)
            if self._timer_serving:
                self._server.publish_snapshot(RemoteScope.TIMER)
            self._show_runtime_status(
                running=True,
                message=self._running_message,
            )
            return

        if not self._teardown_server_only():
            self._show_runtime_status(
                running=self.is_running,
                message=lambda: self.tr("Remote control could not stop cleanly."),
            )
            return

        self._media_serving = media_ready
        self._timer_serving = timer_eligible
        try:
            identity = self._tls_certificate_store().load_or_create(interface.ipv4_address)
            server = self._start_server(identity)
        except Exception:  # noqa: BLE001 - service lifecycle boundary
            log.exception("Could not start local remote control")
            self._media_serving = False
            self._timer_serving = False
            self._show_runtime_status(
                running=False,
                message=lambda: self.tr(
                    "Remote control could not start on the selected network."
                ),
            )
            return

        self._server = server
        self._tls_identity = identity
        self._next_tls_renewal_attempt_at = 0.0
        self._show_runtime_status(
            running=True,
            message=self._running_message,
        )

    def _running_message(self) -> str:
        if (
            self._dependencies.settings.media_enabled()
            and self._dependencies.media_credentials.has_credentials()
            and not self._media_serving
        ):
            return self.tr("Timer remote control is running. Preparing the media catalog…")
        return self.tr("Secure remote control is running.")

    def _start_server(self, identity: TLSIdentity) -> RemoteControlServer:
        from ..core.foundation.resources import application_resource_path
        from ..core.remote_control.server import (
            RemoteControlHostDependencies,
            RemoteControlServer,
            RemoteControlServerBinding,
        )

        if self._routes is None:
            self._routes = RemoteProfileRoutes(self._dependencies.ensure_remote_code())

        root_assets = application_resource_path("remote_control")
        shared_assets = root_assets / "shared"
        media_module = self._media_adapter.build_http_module(
            sessions=self._media_sessions,
            rate_limiter=self._media_rate_limiter,
            assets_directory=root_assets / "media",
            shared_assets_directory=shared_assets,
            localization_provider=lambda: self._media_localization,
            enabled_predicate=lambda: self._media_serving,
            scenes=self._scenes_adapter.operations if self._scenes_adapter is not None else None,
        )
        timer_module = self._timer_adapter.build_http_module(
            sessions=self._timer_sessions,
            rate_limiter=self._timer_rate_limiter,
            assets_directory=root_assets / "timer",
            shared_assets_directory=shared_assets,
            localization_provider=lambda: self._timer_localization,
            enabled_predicate=lambda: self._timer_serving,
        )
        server = RemoteControlServer(
            RemoteControlHostDependencies(
                modules=(media_module, timer_module),
                setup_localization_provider=lambda: self._setup_localization,
                theme_provider=current_theme_scheme,
                session_inventory_changed=self.session_inventory_reported.emit,
                public_viewer_count_changed=self.public_viewers_reported.emit,
            )
        )
        server.start(
            RemoteControlServerBinding(
                host=str(identity.ipv4_address),
                port=REMOTE_CONTROL_PORT,
                tls_identity=identity,
                routes=self._routes,
            )
        )
        return server

    def _renew_tls(self) -> None:
        previous = self._tls_identity
        server = self._server
        if previous is None or server is None:
            return
        try:
            renewed = self._tls_certificate_store().load_or_create(previous.ipv4_address)
            if renewed.leaf_fingerprint_sha256 == previous.leaf_fingerprint_sha256:
                self._next_tls_renewal_attempt_at = 0.0
                return
            server.reload_tls(renewed)
        except Exception:  # noqa: BLE001 - controlled TLS lifecycle boundary
            log.exception("Could not renew the local remote-control certificate")
            self._next_tls_renewal_attempt_at = time.monotonic() + 300.0
            self._show_runtime_status(
                running=self.is_running,
                message=lambda: self.tr(
                    "Secure remote control is running. Certificate renewal will retry "
                    "automatically."
                ),
            )
            return
        self._tls_identity = renewed
        self._next_tls_renewal_attempt_at = 0.0
        self._show_runtime_status(
            running=True,
            message=self._running_message,
        )

    @Slot()
    def _reconcile_runtime(self) -> None:
        if self._stopped:
            return
        settings = self._dependencies.settings
        if not settings.enabled():
            if self.is_running:
                self.reconfigure()
            return
        selection = settings.network_selection()
        interface = (
            self._resolve_selected_interface(selection) if selection is not None else None
        )
        current_binding = getattr(self._server, "binding", None)
        should_have_interface = interface is not None
        if not should_have_interface and self.is_running:
            self.reconfigure()
            return
        if (
            interface is not None
            and current_binding is not None
            and current_binding.host != str(interface.ipv4_address)
        ):
            self.reconfigure()
            return
        if (
            interface is not None
            and not self.is_running
            and (settings.media_enabled() or settings.timer_enabled())
        ):
            self.reconfigure()
            return
        if (
            interface is not None
            and self.is_running
            and self._tls_identity is not None
            and time.monotonic() >= self._next_tls_renewal_attempt_at
            and self._tls_certificate_store().renewal_due(self._tls_identity)
        ):
            self._renew_tls()

    @staticmethod
    def _resolve_selected_interface(
        selection: NetworkInterfaceSelection,
    ) -> LanInterface | None:
        return resolve_selected_interface(
            selection.selection_key,
            discover_lan_interfaces(),
        )

    @Slot()
    def media_credentials_changed(self) -> None:
        if self._stopped:
            return
        self._media_rate_limiter.clear()
        if self._server is not None and self.is_running:
            future = self._server.revoke_all_sessions(RemoteScope.MEDIA)
            if future is None:
                self._media_sessions.revoke_all()
        else:
            self._media_sessions.revoke_all()
        self.reconfigure()

    @Slot()
    def timer_credentials_changed(self) -> None:
        if self._stopped:
            return
        self._timer_rate_limiter.clear()
        if self._server is not None and self.is_running:
            future = self._server.revoke_all_sessions(RemoteScope.TIMER)
            if future is None:
                self._timer_sessions.revoke_all()
            self._server.publish_profile(RemoteScope.TIMER)
        else:
            self._timer_sessions.revoke_all()
        self.reconfigure()

    @Slot()
    def revoke_sessions(self) -> None:
        if self._stopped:
            return
        server = self._server
        if server is None:
            self._media_sessions.revoke_all()
            self._timer_sessions.revoke_all()
            self.session_inventory_reported.emit(())
            return
        future = server.revoke_all_sessions()
        if future is None:
            self.session_revocation_reported.emit("", False)
            return
        future.add_done_callback(lambda result: self._report_revocation("", result))

    @Slot(str)
    def revoke_session(self, management_id: str) -> None:
        if self._stopped:
            return
        server = self._server
        if server is None:
            self.session_revocation_reported.emit(management_id, False)
            return
        future = server.revoke_session(management_id)
        if future is None:
            self.session_revocation_reported.emit(management_id, False)
            return
        future.add_done_callback(
            lambda result, session_id=management_id: self._report_revocation(
                session_id,
                result,
            )
        )

    def _report_revocation(
        self,
        management_id: str,
        result: Future[bool] | Future[int],
    ) -> None:
        try:
            value = result.result()
            succeeded = bool(value) if management_id else isinstance(value, int)
        except Exception:  # noqa: BLE001 - cross-thread future boundary
            log.exception("Could not revoke remote-control session(s)")
            succeeded = False
        if not self._stopped:
            self.session_revocation_reported.emit(management_id, succeeded)

    @Slot(str)
    def on_language_changed(self, locale_code: str) -> None:
        if self._stopped:
            return
        self._setup_localization = remote_device_setup_localization(locale_code)
        self._refresh_app_localization(locale_code)
        self._media_adapter.on_language_changed()
        self._timer_adapter.on_language_changed()
        if self._server is not None:
            self._server.publish_profile()
        if self._runtime_message is not None:
            self._publish_runtime_status(self._runtime_message)

    def _refresh_app_localization(self, locale_code: str) -> None:
        location_name = self._dependencies.settings.location_name()
        self._media_localization = remote_media_localization(locale_code, location_name)
        self._timer_localization = remote_timer_localization(locale_code, location_name)

    @Slot()
    def on_location_name_changed(self) -> None:
        if not self._stopped:
            self._refresh_app_localization(self._dependencies.active_profile_locale())
            if self._server is not None:
                self._server.publish_profile()

    @Slot()
    def on_theme_changed(self) -> None:
        if not self._stopped and self._server is not None:
            self._server.publish_profile()

    @Slot()
    def _on_media_snapshot_updated(self) -> None:
        if self._server is not None and self._media_serving:
            self._server.publish_snapshot(RemoteScope.MEDIA)

    @Slot()
    def _on_timer_snapshot_updated(self) -> None:
        if self._server is not None and self._timer_serving:
            self._server.publish_snapshot(RemoteScope.TIMER)

    def _show_runtime_status(
        self,
        *,
        running: bool,
        message: Callable[[], str],
        status: str | None = None,
    ) -> None:
        runtime_message = _RuntimeMessage(running, message, status)
        self._runtime_message = runtime_message
        self._publish_runtime_status(runtime_message)

    def _publish_runtime_status(self, runtime_message: _RuntimeMessage) -> None:
        settings = self._dependencies.settings
        enabled = settings.enabled() and (settings.media_enabled() or settings.timer_enabled())
        running = runtime_message.running
        media_running = running and self._media_serving
        timer_running = running and self._timer_serving
        identity = self._tls_identity
        fingerprint = identity.trust_anchor_fingerprint_sha256 if identity else ""
        binding = getattr(self._server, "binding", None)
        media_url = binding.media_url if binding is not None and media_running else ""
        timer_url = binding.timer_url if binding is not None and timer_running else ""
        self.runtime_status_reported.emit(
            RemoteControlRuntimeStatus(
                enabled=enabled,
                running=running,
                message=runtime_message.translate(),
                media_running=media_running,
                timer_running=timer_running,
                fingerprint=fingerprint,
                media_access_url=media_url,
                timer_access_url=timer_url,
                setup_url=binding.setup_url if binding is not None and running else "",
                routes=self._routes,
                verification_code=self._verification_code(fingerprint) if identity else "",
                certificate_der=identity.trust_certificate_der() if identity and running else b"",
                status=runtime_message.status,
            ),
        )

    def _tls_certificate_store(self) -> Any:
        if self._tls_store is None:
            from ..core.remote_control.certificates import TLSCertificateStore

            self._tls_store = TLSCertificateStore(
                Path(self._dependencies.runtime_paths.data_dir) / "remote_control" / "tls"
            )
        return self._tls_store

    @staticmethod
    def _verification_code(fingerprint: str) -> str:
        from ..core.remote_control.certificates import verification_code

        return verification_code(fingerprint)

    def _teardown_all(self) -> None:
        self._media_serving = False
        self._timer_serving = False
        self._media_adapter.set_active(False)
        if self._scenes_adapter is not None:
            self._scenes_adapter.set_active(False)
        self._timer_adapter.set_active(False)
        self._teardown_server_only()

    def _teardown_server_only(self) -> bool:
        self._media_sessions.revoke_all()
        self._timer_sessions.revoke_all()
        stopped = self._stop_server()
        if stopped:
            self._media_serving = False
            self._timer_serving = False
            self.session_inventory_reported.emit(())
            self.public_viewers_reported.emit({})
        return stopped

    def _stop_server(self) -> bool:
        self._media_adapter.abort_pending_commands()
        if self._scenes_adapter is not None:
            self._scenes_adapter.abort_pending_commands()
        self._timer_adapter.abort_pending_commands()
        server = self._server
        if server is None:
            self._tls_identity = None
            self._media_adapter.clear_runtime_caches()
            return True
        try:
            server.stop()
        except TimeoutError:
            log.error("Timed out stopping local remote control", exc_info=True)
            return False
        self._server = None
        self._tls_identity = None
        self._media_adapter.clear_runtime_caches()
        return True
