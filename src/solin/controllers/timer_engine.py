"""Qt scheduler and signal adapter for the timer state machine.

``TimerEngine`` adapts the framework-independent ``TimerStateMachine`` to Qt.
It supplies refresh scheduling, delayed frozen-result reversion, translated
display titles, and signals for the presentation layer.

Design notes:
    • Elapsed time is derived from the epoch anchor each tick, rather than
      accumulated by the scheduler. Manual adjustments rebase the anchor and
      banked elapsed time, preserving progress across sleep and app restarts.
    • Exactly one part runs at a time. Starting a part freezes whatever was
      running. Lifecycle per part: idle → (Start) → running → (Stop) → stopped
      → (Reset) → idle.
    • When nothing is running and nothing is frozen-active, the snapshot is
      ``active=False`` and the window shows the wall clock.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from PySide6.QtCore import QObject, QTimer, Signal

from ..core.i18n.timer_part_titles import display_part_title
from ..core.timer.models import Direction, TimerPart, TimerSchedule, TimerSnapshot
from ..core.timer.pacing import DEFAULT_ALLOW_PACING_EXTENSION, PacingState
from ..core.timer.pacing_models import PacingMode
from ..core.timer.part_titles import is_indexed_part_title_source
from ..core.timer.state_machine import TimerStateMachine

# Update cadence: 250 ms keeps the countdown visually smooth while staying
# cheap. Elapsed is recomputed from wall time, so the interval only affects
# refresh smoothness, never accuracy.
_TICK_MS = 250


class TimerEngine(QObject):
    """Qt scheduler and signal adapter for the pure timer state machine."""

    # Fine-grained refresh (every _TICK_MS) — payload is TimerSnapshot.to_dict().
    tick = Signal(dict)
    # Emitted only on discrete changes (lifecycle, elapsed adjustment, configuration).
    state_changed = Signal(dict)

    def __init__(
        self, parent: QObject | None = None, *, allow_pacing_extension: bool = DEFAULT_ALLOW_PACING_EXTENSION,
    ) -> None:
        super().__init__(parent)
        self._state = TimerStateMachine(allow_pacing_extension=allow_pacing_extension)
        self._save: Callable[[], None] | None = None

        # After a Stop, the frozen result stays on screen for this long before
        # the window falls back to the wall clock (0 = revert immediately).
        self._freeze_seconds: int = 3
        self._pending_revert_id: str | None = None
        self._revert_timer = QTimer(self)
        self._revert_timer.setSingleShot(True)
        self._revert_timer.timeout.connect(self._on_revert_timeout)

        self._timer = QTimer(self)
        self._timer.setInterval(_TICK_MS)
        self._timer.timeout.connect(self._on_tick)
        self._timer.start()

    # ── Configuration ─────────────────────────────────────────────────────────

    def set_direction(self, direction: Direction) -> None:
        if self._state.set_direction(direction):
            self._emit_state()

    def set_freeze_seconds(self, seconds: int) -> None:
        """How long a stopped part's frozen time lingers before the clock
        returns to the wall time."""
        self._freeze_seconds = max(0, int(seconds))

    def set_persistence(self, save: Callable[[], None]) -> None:
        self._save = save

    @property
    def direction(self) -> Direction:
        return self._state.direction

    @property
    def schedule(self) -> TimerSchedule | None:
        return self._state.schedule

    def set_schedule(
        self, schedule: TimerSchedule | None, *, preserve_stopped: bool = False, notify: bool = True,
    ) -> None:
        """Swap in a new schedule (e.g. week/meeting-type change).

        Any part already in the RUNNING state (restored from persistence)
        becomes the active part so a meeting in progress resumes seamlessly.
        """
        self._state.set_schedule(schedule, preserve_stopped=preserve_stopped)
        if not preserve_stopped or self._pending_revert_id != self._state.active_part_id:
            self._cancel_revert()
        if notify:
            self._emit_state()

    def refresh_schedule(self) -> None:
        self._emit_state()

    # ── Part lifecycle ────────────────────────────────────────────────────────

    def start_part(self, part_id: str, *, automatic: bool = False) -> bool:
        if self._commit(lambda: self._state.start_part(part_id, automatic=automatic)):
            self._cancel_revert()
            self._emit_state()
            return True
        return False

    def stop_part(self, part_id: str | None = None) -> bool:
        """Freeze a running part (defaults to the active one)."""
        pid = part_id or self._state.active_part_id
        if pid is None:
            return False
        if not self._commit(lambda: self._state.stop_part(pid)):
            return False
        # Keep the frozen result on screen briefly, then fall back to the wall
        # clock. The part stays STOPPED in the schedule (its result is still
        # shown in the tab); only the clock window reverts.
        if self._freeze_seconds > 0:
            self._pending_revert_id = pid
            self._revert_timer.start(self._freeze_seconds * 1000)
        else:
            self._state.clear_stopped_part(pid)
        self._emit_state()
        return True

    def reset_part(self, part_id: str) -> bool:
        if self._commit(lambda: self._state.reset_part(part_id)):
            if self._pending_revert_id == part_id:
                self._cancel_revert()
            self._emit_state()
            return True
        return False

    def reset_all(self) -> bool:
        if not self._commit(self._state.reset_all):
            return False
        self._cancel_revert()
        self._emit_state()
        return True

    def adjust_elapsed(self, part_id: str, delta_seconds: int) -> bool:
        if self._commit(lambda: self._state.adjust_elapsed(part_id, delta_seconds)):
            self._emit_state()
            return True
        return False

    def _commit(self, transition: Callable[[], bool]) -> bool:
        return transition() if self._save is None else self._state.commit_transition(transition, self._save)

    # ── Snapshot ──────────────────────────────────────────────────────────────

    def snapshot(self, now: float | None = None) -> TimerSnapshot:
        snapshot = self._state.snapshot(now=now)
        part = self._active_part()
        if part is None:
            return snapshot
        return replace(
            snapshot,
            active_part_title=self._display_title_for_part(part),
        )

    def pacing_state(self, mode: PacingMode, now: float | None = None) -> PacingState:
        return self._state.pacing_state(mode, now)

    # ── Internals ─────────────────────────────────────────────────────────────

    def _active_part(self) -> TimerPart | None:
        schedule = self._state.schedule
        active_part_id = self._state.active_part_id
        if schedule is None or active_part_id is None:
            return None
        return schedule.part_by_id(active_part_id)

    def _display_title_for_part(self, part: TimerPart) -> str:
        schedule = self._state.schedule
        if schedule is None:
            return part.effective_title
        indexed_number: int | None = None
        if part.uses_title_source and is_indexed_part_title_source(part.title):
            section_position = 0
            for candidate in schedule.iter_parts():
                if candidate.section is part.section:
                    section_position += 1
                if candidate.id == part.id:
                    indexed_number = section_position
                    break
        return display_part_title(part, indexed_number=indexed_number)

    def _cancel_revert(self) -> None:
        self._revert_timer.stop()
        self._pending_revert_id = None

    def _on_revert_timeout(self) -> None:
        pid = self._pending_revert_id
        self._pending_revert_id = None
        if pid is None:
            return
        if self._state.clear_stopped_part(pid):
            self._emit_state()

    def _on_tick(self) -> None:
        self.tick.emit(self.snapshot().to_dict())

    def _emit_state(self) -> None:
        snap = self.snapshot().to_dict()
        self.state_changed.emit(snap)
        # Also push an immediate tick so listeners refresh without waiting.
        self.tick.emit(snap)
