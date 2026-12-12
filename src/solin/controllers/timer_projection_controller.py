from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
import logging
from typing import Protocol, cast

from PySide6.QtCore import QCoreApplication, QDateTime, QT_TRANSLATE_NOOP

from ..core.projection.application import ProjectionSession
from ..core.timer.models import MediaCountdownPresentation
from .media_countdown_engine import MediaCountdownEngine
from .playback_protection_controller import PlaybackProtectionController
from .projection_playback_operations import ProjectionPlaybackOperations


log = logging.getLogger(__name__)
_TIMER_SOURCE = cast(str, QT_TRANSLATE_NOOP("TimerProjection", "Timer"))


class ProjectionSource(Protocol):
    def stop(self) -> None: ...


class CountdownDisplay(Protocol):
    def update_timer(self, remaining: int, total: int) -> None: ...

    def set_timer_blink(self, on: bool) -> None: ...


class CountdownBar(CountdownDisplay, Protocol):
    def activate_timer(
        self, target_dt: QDateTime, presentation: MediaCountdownPresentation,
        *, remaining: int, total: int,
    ) -> None: ...


class CountdownWindow(CountdownDisplay, Protocol):
    def show_timer(
        self, remaining: int, total: int, presentation: MediaCountdownPresentation,
        *, session_id: int, blink_on: bool,
    ) -> None: ...


def present_countdown(session: ProjectionSession, window: CountdownWindow) -> None:
    """Restore one Qt host from the current frame, including a pending blink."""
    state = session.state
    try:
        window.show_timer(
            state["remaining"], state["total"], MediaCountdownPresentation(state["presentation"]),
            session_id=session.session_id, blink_on=bool(state.get("blink_on")),
        )
    except Exception:  # noqa: BLE001 - a detached host must not block healthy outputs
        log.exception("Could not present countdown on a projection window")


@dataclass(frozen=True, slots=True)
class TimerProjectionContext:
    """Dependencies for countdown projection workflows."""

    projection_session: ProjectionSession
    projection_bar: CountdownBar
    engine: MediaCountdownEngine
    projection_playback: ProjectionPlaybackOperations
    media_controller: ProjectionSource
    ndi_service: ProjectionSource
    projection_windows: Callable[[], Sequence[CountdownWindow]]
    playback_protection: PlaybackProtectionController


@dataclass(frozen=True, slots=True)
class TimerProjectionHandlers:
    """Shell actions invoked before and after countdown projection."""

    stop_browser_tab_projection: Callable[[], None]
    stop_projection: Callable[[], None]
    update_projection_status: Callable[..., None]


class TimerProjectionController:
    """Projects countdown visuals to the media projection windows."""

    def __init__(
        self,
        context: TimerProjectionContext,
        handlers: TimerProjectionHandlers,
    ) -> None:
        self._context = context
        self._handlers = handlers
        self._session = context.projection_session
        self._engine = context.engine
        self._closed = False
        self._unsubscribe = self._session.subscribe(self._on_projection_changed, state_only=True)
        self._engine.remaining_changed.connect(self._on_remaining)
        self._engine.blink_changed.connect(self._on_blink)
        self._engine.finished.connect(self._on_finished)

    def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._unsubscribe()
        self._engine.shutdown()

    def _is_current(self, session_id: int) -> bool:
        return (
            not self._closed and self._session.session_id == session_id
            and self._session.state_type == "timer"
        )

    def _on_projection_changed(self) -> None:
        owner = self._engine.session_id
        if owner is not None and not self._is_current(owner):
            self._engine.cancel()

    def start_timer(self, target_dt: QDateTime, presentation_value: str) -> bool:
        if self._closed or not target_dt.isValid():
            return False
        if not self._context.playback_protection.allow_manual_projection_change():
            return False
        return self._start_timer(target_dt, presentation_value)

    def start_automatic_timer(
        self,
        target_dt: QDateTime,
        presentation_value: str,
        occurrence_id: str,
    ) -> bool:
        context = self._context
        if self._closed or not target_dt.isValid() or target_dt <= QDateTime.currentDateTime():
            return False
        if self._session.has_active_projection():
            return False
        if not context.playback_protection.allow_automatic_projection_change(
            projection_active=False,
        ):
            return False
        return self._start_timer(
            target_dt,
            presentation_value,
            origin="automatic_countdown",
            occurrence_id=occurrence_id,
        )

    def _start_timer(
        self,
        target_dt: QDateTime,
        presentation_value: str,
        *,
        origin: str = "manual",
        occurrence_id: str = "",
    ) -> bool:
        presentation = MediaCountdownPresentation(presentation_value)
        previous = self._session.session_id
        session_id = self._session.next_session_id
        # Publication confirms an occurrence to automation. Complete all
        # required setup first, without undoing a synchronous replacement.
        try:
            total = self._prepare_timer(previous, session_id, target_dt, presentation)
        except Exception:  # noqa: BLE001 - startup spans playback, Qt and external integrations
            log.exception("Could not start projected countdown")
            total = None

        if self._closed or self._session.session_id != previous:
            return False
        if total is None or self._engine.session_id != session_id:
            self._engine.cancel()
            self._handlers.stop_projection()
            return False

        remaining, blink_on = self._engine.frame
        state = {
            "type": "timer",
            "title": QCoreApplication.translate("TimerProjection", _TIMER_SOURCE),
            "target_dt": QDateTime(target_dt),
            "remaining": remaining,
            "total": total,
            "presentation": presentation.value,
            "origin": origin,
        }
        if blink_on:
            state["blink_on"] = True
        if occurrence_id:
            state["occurrence_id"] = occurrence_id
        self._session.set_state(state)
        for window in self._windows(session_id):
            present_countdown(self._session, window)
        return self._is_current(session_id)

    def _prepare_timer(
        self,
        previous: int,
        session_id: int,
        target: QDateTime,
        presentation: MediaCountdownPresentation,
    ) -> int | None:
        context = self._context

        def superseded() -> bool:
            return self._closed or self._session.session_id != previous

        self._session.set_tab_projection_active(False)
        for stop in (
            self._handlers.stop_browser_tab_projection,
            context.media_controller.stop,
            context.ndi_service.stop,
            context.projection_playback.reset_projection,
        ):
            if superseded():
                return None
            stop()
        if superseded():
            return None

        initial = self._engine.start(session_id, target)
        total = max(1, initial)
        bar = context.projection_bar
        bar.activate_timer(target, presentation, remaining=initial, total=total)
        if superseded() or self._engine.session_id != session_id:
            return None
        self._handlers.update_projection_status(True, auto_keys_media=False)

        # Nested Qt events during setup can advance the engine before the
        # session is live. Catch the bar up before publishing that first frame.
        if superseded() or self._engine.session_id != session_id:
            return None
        remaining, blink_on = self._engine.frame
        if remaining != initial:
            bar.update_timer(remaining, total)
        if blink_on and not superseded():
            bar.set_timer_blink(True)
        return total

    def _on_remaining(self, session_id: int, remaining: int) -> None:
        if not self._is_current(session_id):
            return
        total = self._session.state["total"]
        self._session.update_state(remaining=remaining)
        for display in self._displays(session_id):
            if self._session.state["remaining"] != remaining:
                return
            try:
                display.update_timer(remaining, total)
            except Exception:  # noqa: BLE001 - isolate failing displays
                log.exception("Could not update countdown display")

    def _on_blink(self, session_id: int, on: bool) -> None:
        if not self._is_current(session_id):
            return
        self._session.update_state(blink_on=on)
        for display in self._displays(session_id):
            if self._session.state["blink_on"] != on:
                return
            try:
                display.set_timer_blink(on)
            except Exception:  # noqa: BLE001 - isolate failing displays
                log.exception("Could not update countdown blink")

    def _displays(self, session_id: int) -> Iterator[CountdownDisplay]:
        if self._is_current(session_id):
            yield self._context.projection_bar
        yield from self._windows(session_id)

    def _windows(self, session_id: int) -> Iterator[CountdownWindow]:
        if not self._is_current(session_id):
            return
        for window in self._context.projection_windows():
            if not self._is_current(session_id):
                return
            yield window

    def _on_finished(self, session_id: int) -> None:
        if self._is_current(session_id):
            self._handlers.stop_projection()


__all__ = [
    "TimerProjectionContext",
    "TimerProjectionController",
    "TimerProjectionHandlers",
    "present_countdown",
]
