"""Bind media presentation hosts to the applied scene graph on the Qt thread."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import logging
import os
from typing import Protocol, TYPE_CHECKING
import weakref

from PySide6.QtCore import QCoreApplication, QMetaObject, QObject, Qt, SignalInstance, Slot
from shiboken6 import isValid

from ..core.projection.application import ProjectionSession, projection_presentation_type
from ..core.scenes.engine import MAXIMUM_OUTPUT_WINDOW_TARGETS, OutputWindowTarget, WindowOutputBus
from ..core.scenes.model import BusId, SceneDocument
from ..ui.scene_engine_status import scene_engine_error_summary

if TYPE_CHECKING:
    from ..ui.notifications import NotificationCenter
    from .scene_runtime_controller import SceneRuntimeController


log = logging.getLogger(__name__)
_PLAYER_ID = "media-control-video"
_VISUAL_STATES = frozenset({"idle", "video", "image", "browser", "timer", "obs_stream", "part"})


class OutputSurface(Protocol):
    """A receiving surface owns the platform presenter and its recovery budget."""

    @property
    def geometry_changed(self) -> SignalInstance: ...
    @property
    def destroyed(self) -> SignalInstance: ...
    @property
    def surface_recovery_pending(self) -> bool: ...
    def matches_window_target(self, target: OutputWindowTarget) -> bool: ...
    def window_target(self, target_id: str, bus_id: BusId | WindowOutputBus) -> OutputWindowTarget: ...
    def recover_surface_connection(self, endpoint: str) -> bool: ...
    def renew_surface_recovery(self, *, exhausted_only: bool = False) -> None: ...


class ProjectionHost(Protocol):
    @property
    def native_video_surface(self) -> OutputSurface: ...
    @property
    def native_output_active(self) -> bool: ...
    def set_native_output_active(self, active: bool) -> None: ...


class PlayerOutput(Protocol):
    @property
    def native_video_output_requested(self) -> bool: ...
    @property
    def native_video_output_host_visible(self) -> bool: ...
    @property
    def native_video_output_surface(self) -> OutputSurface | None: ...
    def set_native_video_output_active(self, active: bool) -> None: ...
    def set_video_canvas_aspect(self, aspect: float) -> None: ...
    def observe_video_output(
        self, callback: Callable[[], None], *, visibility: bool,
    ) -> Callable[[], None]: ...


@dataclass(frozen=True, slots=True)
class _SurfaceWatch:
    surface: weakref.ReferenceType[OutputSurface]
    geometry: QMetaObject.Connection
    destroyed: QMetaObject.Connection

    def disconnect(self) -> None:
        QObject.disconnect(self.geometry)
        QObject.disconnect(self.destroyed)


class OutputSurfaceCoordinator(QObject):
    """Single owner of media window and player routes for one projection session."""

    def __init__(
        self,
        session: ProjectionSession,
        runtime: SceneRuntimeController,
        notifications: NotificationCenter,
        *,
        supported: bool,
    ) -> None:
        super().__init__()
        self._session = session
        self._runtime = runtime
        self._notifications = notifications
        self._supported = supported
        self._player_bus = (
            BusId.MEDIA_WINDOWS if os.environ.get("SOLIN_MEDIA_PREVIEW_OUTPUT", "1").strip() == "0"
            else WindowOutputBus.PREVIEW
        )
        self._player: PlayerOutput | None = None
        self._restore: Callable[[ProjectionHost], None] | None = None
        self._unsubscribe_player: Callable[[], None] | None = None
        self._connections: list[QMetaObject.Connection] = []
        self._watches: dict[str, _SurfaceWatch] = {}
        self._failed_windows: weakref.WeakSet[OutputSurface] = weakref.WeakSet()
        self._failed_player: weakref.ReferenceType[OutputSurface] | None = None
        self._graph_ready: bool | None = None
        self._suppressed = False
        self._closed = False
        self._reconciling = False
        self._pending = False
        # Subscribe after content and scene state, before other UI observers.
        self._unsubscribe_session = session.subscribe(self.reconcile)

    def start(
        self, player: PlayerOutput | None, restore: Callable[[ProjectionHost], None],
    ) -> None:
        if self._closed or self._restore is not None:
            raise RuntimeError("Output surface coordinator already started or closed")
        self._restore = restore
        self._player = player
        if player is not None:
            self._unsubscribe_player = player.observe_video_output(
                self.reconcile, visibility=self._player_bus is WindowOutputBus.PREVIEW,
            )
        runtime = self._runtime
        for signal, slot in (
            (runtime.engine_ready_changed, self._engine_ready_changed),
            (runtime.operational_state_changed, self._runtime_changed),
            (runtime.desired_scenes_changed, self.reconcile),
            (runtime.document_changed, self._document_changed),
            (runtime.engine_error, self._engine_error),
            (runtime.window_target_failed, self._target_failed),
        ):
            self._connections.append(signal.connect(slot))
        self._document_changed(runtime.document)

    @Slot()
    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._unsubscribe_session()
        if self._unsubscribe_player is not None:
            self._unsubscribe_player()
            self._unsubscribe_player = None
        for connection in self._connections:
            QObject.disconnect(connection)
        self._connections.clear()
        self._player = None
        self._restore = None
        if self._watches:
            self._sync_watches({})
            self._runtime.set_window_targets(())

    @Slot(object)
    def _document_changed(self, document: SceneDocument) -> None:
        video = document.output(BusId.MEDIA_WINDOWS).video_format
        if self._player is not None and isValid(self._player) and video.width > 0 and video.height > 0:
            self._player.set_video_canvas_aspect(video.width / video.height)
        self.reconcile()

    @Slot(bool)
    def _engine_ready_changed(self, ready: bool) -> None:
        if ready:
            self._suppressed = False
            self._failed_windows.clear()
        self.reconcile()

    @Slot(str)
    def _engine_error(self, _message: str) -> None:
        if self._runtime.last_engine_error_code == "native_window_output_failed":
            self._suppressed = True
            self.reconcile()

    @Slot()
    def _runtime_changed(self) -> None:
        # Engine-ready recovery and host changes have their own explicit events.
        if self._runtime.native_window_routing_ready != self._graph_ready:
            self.reconcile()

    @Slot()
    def reconcile(self) -> None:
        if self._closed or self._restore is None:
            return
        if self._reconciling:
            self._pending = True
            return
        self._reconciling = True
        try:
            while not self._closed:
                self._pending = False
                self._reconcile_once()
                if not self._pending:
                    break
        finally:
            self._reconciling = False

    def _reconcile_once(self) -> None:
        ready = self._runtime.native_window_routing_ready
        restored = ready and self._graph_ready is False
        self._graph_ready = ready
        enabled = (
            ready and self._supported and not self._suppressed
            and projection_presentation_type(self._session.state) in _VISUAL_STATES
        )
        targets: dict[str, OutputWindowTarget] = {}
        fallback: list[ProjectionHost] = []
        candidates: list[tuple[str, OutputSurface, ProjectionHost | None]] = []

        def has_capacity() -> bool:
            # A later target may have destroyed an earlier surface before the
            # first watch was installed. Reclaim its slot before denying a route.
            if len(targets) == MAXIMUM_OUTPUT_WINDOW_TARGETS:
                for key, surface, _ in candidates:
                    if not isValid(surface):
                        targets.pop(key, None)
            return len(targets) < MAXIMUM_OUTPUT_WINDOW_TARGETS

        def attach(
            surface: OutputSurface, target_id: str, bus: BusId | WindowOutputBus,
            window: ProjectionHost | None = None,
        ) -> None:
            candidates.append((target_id, surface, window))
            if not isValid(surface) or surface.surface_recovery_pending:
                return
            try:
                targets[target_id] = surface.window_target(target_id, bus)
            except (OSError, RuntimeError, ValueError):
                log.exception("Could not create native video presenter for %s", target_id)
                self._notify_failure(target_id, "native_window_output_failed")

        def project(window: ProjectionHost, target_id: str) -> None:
            if not isValid(window):
                return
            surface = window.native_video_surface
            available = isValid(surface)
            if restored and available:
                surface.renew_surface_recovery(exhausted_only=True)
            use_native = (
                enabled and available and has_capacity()
                and surface not in self._failed_windows
            )
            was_native = window.native_output_active
            window.set_native_output_active(use_native and not surface.surface_recovery_pending)
            if use_native:
                attach(surface, target_id, BusId.MEDIA_WINDOWS, window)
            elif was_native:
                fallback.append(window)

        for index, window in enumerate(tuple(self._session.projection_windows)):
            project(window, f"media-window-{index}")
        floating = self._session.floating_preview_window
        if floating is not None:
            project(floating, "media-floating-preview")

        player = self._player
        if player is not None and isValid(player):
            surface = self._activate_player(player, enabled and has_capacity(), restored)
            if surface is not None:
                attach(surface, _PLAYER_ID, self._player_bus)

        if self._closed:
            return
        # Building a later target can destroy an earlier child. Drop just that
        # route, keeping live surfaces under observation even on invalid geometry.
        owners: dict[str, OutputSurface] = {}
        for key, surface, host in candidates:
            if isValid(surface):
                owners[key] = surface
                if key in targets or surface.surface_recovery_pending:
                    continue
            else:
                targets.pop(key, None)
            if host is not None:
                if isValid(host):
                    host.set_native_output_active(False)
                    fallback.append(host)
            elif player is not None and isValid(player):
                player.set_native_video_output_active(False)

        self._sync_watches(owners)
        self._runtime.set_window_targets(tuple(targets.values()))
        for window in fallback:
            if self._restore is not None and isValid(window) and not window.native_output_active:
                self._restore(window)

    def _activate_player(
        self, player: PlayerOutput, enabled: bool, restored: bool,
    ) -> OutputSurface | None:
        surface = player.native_video_output_surface
        if restored:
            self._failed_player = None
            if surface is not None and isValid(surface):
                surface.renew_surface_recovery()
        requested = player.native_video_output_requested and (
            self._player_bus is not WindowOutputBus.PREVIEW or player.native_video_output_host_visible
        )
        failed = self._failed_player() if self._failed_player is not None else None
        if not requested or failed is None or failed is not surface:
            self._failed_player = None
        active = enabled and requested and self._failed_player is None
        if active and surface is not None and isValid(surface) and surface.surface_recovery_pending:
            return surface
        player.set_native_video_output_active(active)
        # The expanded player creates the surface lazily during activation.
        surface = player.native_video_output_surface if active else None
        return surface if surface is not None and isValid(surface) else None

    def _sync_watches(self, owners: dict[str, OutputSurface]) -> None:
        # A geometry update on an existing host needs no new subscriptions.
        for key in tuple(self._watches):
            if key not in owners or self._watches[key].surface() is not owners[key]:
                self._watches.pop(key).disconnect()
        for key, surface in owners.items():
            if key not in self._watches:
                self._watches[key] = _SurfaceWatch(
                    weakref.ref(surface),
                    surface.geometry_changed.connect(self.reconcile),
                    surface.destroyed.connect(self.reconcile, Qt.ConnectionType.QueuedConnection),
                )

    @Slot(object)
    def _target_failed(self, target: OutputWindowTarget) -> None:
        watch = self._watches.get(target.target_id)
        surface = watch.surface() if watch else None
        if surface is None or not isValid(surface):
            return
        player = target.target_id == _PLAYER_ID
        if player and (
            self._player is None or not isValid(self._player)
            or self._player.native_video_output_surface is not surface
        ):
            return
        try:
            if target.surface_endpoint:
                # Projection presenters announce exhausted recovery via geometry_changed.
                # The player also reports a terminal failure to its operator.
                if surface.recover_surface_connection(target.surface_endpoint) or not player:
                    return
            if not surface.matches_window_target(target):
                return
        except (OSError, RuntimeError):
            log.debug("Could not verify failed presenter for %s", target.target_id, exc_info=True)
            return
        if player:
            self._failed_player = weakref.ref(surface)
            self._notify_failure(target.target_id, "window_targets_failed")
        else:
            self._failed_windows.add(surface)
        self.reconcile()

    def _notify_failure(self, target_id: str, code: str) -> None:
        self._notifications.error(
            scene_engine_error_summary(code),
            title=QCoreApplication.translate("MainWindow", "Scenes"),
            dedupe_key=f"native-presenter-failed-{target_id}",
        )
