from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from ..core.projection.application import ProjectionSession
from .projection_playback_operations import ProjectionPlaybackOperations

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ProjectionStopContext:
    """Dependencies required to stop projection output cleanly."""

    projection_session: ProjectionSession
    projection_bar: Any
    projection_playback: ProjectionPlaybackOperations
    media_controller: Any
    ndi_service: Any
    projection_windows: Callable[[], list[Any]]


class ProjectionStopIntegrations(Protocol):
    @property
    def share_stop_pending(self) -> bool: ...

    def retry_pending_share_stop(self) -> None: ...

    def update_status(self, active: bool, *, sync_obs: bool) -> None: ...


@dataclass(frozen=True, slots=True)
class ProjectionStopHandlers:
    """Shell actions affected by stopping projection."""

    has_browser_tab_projection: Callable[[], bool]
    stop_browser_tab_projection: Callable[[], None]
    integrations: ProjectionStopIntegrations
    set_obs_stream_active: Callable[[bool], None]


class ProjectionStopController:
    """Stops active projection sessions while preserving OBS stream edge cases."""

    def __init__(
        self,
        context: ProjectionStopContext,
        handlers: ProjectionStopHandlers,
    ) -> None:
        self._context = context
        self._handlers = handlers
        self._session = context.projection_session

    def can_stop_projection(self) -> bool:
        """Report live projection or a tab capture awaiting its first frame."""
        return self._session.has_active_projection() or self._handlers.has_browser_tab_projection()

    def stop_any(self) -> None:
        self._stop(
            tolerate_navigation_errors=False,
            stop_ndi_later_for_obs=False,
        )

    def stop_published_projection(self) -> bool:
        """Stop published media or retry only an unsubmitted share stop while idle."""
        if self._session.state_type != "idle":
            return self._stop()
        integrations = self._handlers.integrations
        if integrations.share_stop_pending and not self.can_stop_projection():
            integrations.retry_pending_share_stop()
        return not integrations.share_stop_pending

    def stop_projection(self) -> None:
        self._stop()

    def _stop(
        self,
        *,
        tolerate_navigation_errors: bool = True,
        stop_ndi_later_for_obs: bool = True,
    ) -> bool:
        """Retire the original session. Only an unsubmitted share stop returns False."""
        context = self._context
        session_id = self._session.session_id
        was_obs_stream = self._session.state_type == "obs_stream"

        def cleanup(name: str, action: Callable[[], None]) -> None:
            if self._session.session_id != session_id:
                return
            try:
                action()
            except Exception:  # noqa: BLE001 - independent outputs may have already closed
                log.exception("Could not retire %s during projection stop", name)

        self._session.set_tab_projection_active(False)
        if self._session.session_id != session_id:
            return True
        if tolerate_navigation_errors:
            cleanup("browser projection", self._handlers.stop_browser_tab_projection)
        else:
            self._handlers.stop_browser_tab_projection()

        cleanup("media", context.media_controller.stop)
        cleanup("playback", context.projection_playback.reset_projection)
        if was_obs_stream and stop_ndi_later_for_obs:
            cleanup("NDI", context.ndi_service.stop_later)
        else:
            cleanup("NDI", context.ndi_service.stop)

        if self._session.session_id != session_id:
            return True
        for window in context.projection_windows():
            cleanup("projection window", window.clear)
        cleanup("projection bar", context.projection_bar.deactivate)
        cleanup(
            "projection integrations",
            lambda: self._handlers.integrations.update_status(False, sync_obs=not was_obs_stream),
        )
        # Publishing idle can start another share synchronously.
        submitted = not self._handlers.integrations.share_stop_pending
        cleanup("OBS indicator", lambda: self._handlers.set_obs_stream_active(False))
        if self._session.session_id == session_id:
            self._session.reset_state()
        return submitted
