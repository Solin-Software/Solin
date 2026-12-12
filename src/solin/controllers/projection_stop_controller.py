from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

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


@dataclass(frozen=True, slots=True)
class ProjectionStopHandlers:
    """Shell actions affected by stopping projection."""

    has_browser_tab_projection: Callable[[], bool]
    stop_browser_tab_projection: Callable[[], None]
    update_projection_status: Callable[..., None]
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

    def stop_projection(self) -> None:
        self._stop(
            tolerate_navigation_errors=True,
            stop_ndi_later_for_obs=True,
        )

    def _stop(
        self,
        *,
        tolerate_navigation_errors: bool,
        stop_ndi_later_for_obs: bool,
    ) -> None:
        """Retire only the session that owned the outputs when stop began."""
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
            return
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
            return
        for window in context.projection_windows():
            cleanup("projection window", window.clear)
        cleanup("projection bar", context.projection_bar.deactivate)
        cleanup(
            "projection integrations",
            lambda: self._handlers.update_projection_status(False, sync_obs=not was_obs_stream),
        )
        cleanup("OBS indicator", lambda: self._handlers.set_obs_stream_active(False))
        if self._session.session_id == session_id:
            self._session.reset_state()
