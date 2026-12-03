"""Framework-independent timer state transitions."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from math import floor

from .models import (
    Direction,
    PartState,
    TimerPart,
    TimerSchedule,
    TimerSnapshot,
    _now,
)
from .pacing import (
    DEFAULT_ALLOW_PACING_EXTENSION,
    PacingState,
    effective_target_at_start,
    pacing_state,
    transition_budget,
)
from .pacing_models import PacingMode, PacingRun


class TimerStateMachine:
    """Authoritative state for one live timer.

    The state machine owns no scheduler, signals, persistence, or translation.
    Callers provide ``now`` when deterministic transition timing matters.
    """

    def __init__(self, *, allow_pacing_extension: bool = DEFAULT_ALLOW_PACING_EXTENSION) -> None:
        self._schedule: TimerSchedule | None = None
        self._active_part_id: str | None = None
        self._direction = Direction.DOWN
        self.allow_pacing_extension = allow_pacing_extension

    @property
    def direction(self) -> Direction:
        return self._direction

    @property
    def schedule(self) -> TimerSchedule | None:
        return self._schedule

    @property
    def active_part_id(self) -> str | None:
        return self._active_part_id

    def set_direction(self, direction: Direction) -> bool:
        if direction is self._direction:
            return False
        self._direction = direction
        return True

    def set_schedule(self, schedule: TimerSchedule | None, *, preserve_stopped: bool = False) -> None:
        previous_id = self._active_part_id
        self._schedule = schedule
        self._active_part_id = None
        if schedule is None:
            return
        running = next(
            (part for part in schedule.iter_parts() if part.state is PartState.RUNNING),
            None,
        )
        if running is not None:
            self._active_part_id = running.id
        elif preserve_stopped:
            previous = self._part(previous_id)
            if previous is not None and previous.state is PartState.STOPPED:
                self._active_part_id = previous_id

    def commit_transition(
        self, transition: Callable[[], bool], save: Callable[[], None],
    ) -> bool:
        """Restore elapsed and active state if saving a transition fails."""
        active = self._active_part_id
        schedule = self._schedule
        checkpoint = [(part, replace(part)) for part in schedule.iter_parts()] if schedule else []
        run = schedule.pacing_run if schedule else None
        if not transition():
            return False
        try:
            save()
        except (OSError, RuntimeError):
            self._active_part_id = active
            if schedule is not None:
                schedule.pacing_run = run
            for part, previous in checkpoint:
                part.state = previous.state
                part.started_at_epoch = previous.started_at_epoch
                part.first_started_epoch = previous.first_started_epoch
                part.accumulated_seconds = previous.accumulated_seconds
                part.actual_started_epoch = previous.actual_started_epoch
                part.actual_stopped_epoch = previous.actual_stopped_epoch
                part.run_target_seconds = previous.run_target_seconds
            raise
        return True

    def start_part(self, part_id: str, *, now: float | None = None, automatic: bool = False) -> bool:
        part = self._part(part_id)
        if part is None or part.state is PartState.RUNNING:
            return False

        transition_time = _now() if now is None else now
        self._freeze_active(now=transition_time)
        schedule = self._schedule
        assert schedule is not None
        parts = list(schedule.iter_parts())
        selected = parts.index(part)
        prior_run = schedule.pacing_run
        reached = {item.id for item in parts if item.state is not PartState.IDLE}
        if prior_run is not None:
            reached.update(item.id for item in parts if item.id in prior_run.reached_ids)
        reached.update(item.id for item in parts[:selected + 1])
        resolved_window = (
            prior_run.window
            if prior_run is not None
            else (
                schedule.pacing_window.resolve_at(transition_time)
                if schedule.pacing_window is not None
                else None
            )
        )
        schedule.pacing_run = PacingRun(
            resolved_window,
            frozenset(reached), transition_time,
        )
        part.run_target_seconds = effective_target_at_start(
            schedule, part, [item for item in parts if item.id not in reached], transition_time,
            automatic=automatic, allow_extension=self.allow_pacing_extension,
        )

        if part.state is PartState.STOPPED:
            part.accumulated_seconds = 0.0
        part.started_at_epoch = transition_time
        part.first_started_epoch = transition_time
        part.actual_started_epoch = transition_time
        part.actual_stopped_epoch = None
        part.state = PartState.RUNNING
        self._active_part_id = part.id
        return True

    def stop_part(
        self,
        part_id: str | None = None,
        *,
        now: float | None = None,
    ) -> bool:
        part = self._part(part_id or self._active_part_id)
        if part is None or part.state is not PartState.RUNNING:
            return False
        self._freeze_part(part, now=_now() if now is None else now)
        return True

    def reset_part(self, part_id: str, *, now: float | None = None) -> bool:
        part = self._part(part_id)
        if part is None:
            return False
        if part.state is PartState.RUNNING:
            self._freeze_part(part, now=_now() if now is None else now)
        if not self._reset_part(part):
            return False
        schedule = self._schedule
        assert schedule is not None
        if (run := schedule.pacing_run) is not None:
            remaining_reached = run.reached_ids - {part_id}
            has_any_part_data = any(
                item.state is not PartState.IDLE
                or item.started_at_epoch is not None
                or item.first_started_epoch is not None
                or abs(item.accumulated_seconds) > 0.0001
                for item in schedule.iter_parts()
            )
            if not has_any_part_data:
                schedule.pacing_run = None
            else:
                schedule.pacing_run = replace(
                    run, reached_ids=remaining_reached, completed_projection_epoch=None,
                )
        return True

    def _reset_part(self, part: TimerPart) -> bool:
        if (
            part.state is PartState.IDLE
            and part.started_at_epoch is None
            and part.first_started_epoch is None
            and part.accumulated_seconds == 0.0
        ):
            return False
        part.state = PartState.IDLE
        part.started_at_epoch = None
        part.first_started_epoch = None
        part.accumulated_seconds = 0.0
        part.actual_started_epoch = None
        part.actual_stopped_epoch = None
        part.run_target_seconds = None
        if self._active_part_id == part.id:
            self._active_part_id = None
        return True

    def reset_all(self) -> bool:
        if self._schedule is None:
            return False
        changed = False
        for part in self._schedule.iter_parts():
            changed = self._reset_part(part) or changed
        if self._schedule.pacing_run is not None:
            self._schedule.pacing_run = None
            changed = True
        return changed

    def adjust_elapsed(
        self,
        part_id: str,
        delta_seconds: int,
        *,
        now: float | None = None,
    ) -> bool:
        """Correct elapsed time and its start timestamp without changing the plan."""
        part = self._part(part_id)
        if part is None or part.state is not PartState.RUNNING or delta_seconds == 0:
            return False
        if delta_seconds > 0:
            limit = self._max_added_elapsed_seconds(part)
            if limit is not None and delta_seconds > limit:
                return False
        adjustment_time = _now() if now is None else now
        if part.started_at_epoch is not None:
            adjustment_time = max(adjustment_time, part.started_at_epoch)
        elapsed = part.elapsed(adjustment_time)
        adjusted = max(0.0, elapsed + delta_seconds)
        if adjusted == elapsed:
            return False
        part.accumulated_seconds = adjusted
        part.started_at_epoch = adjustment_time
        part.first_started_epoch = adjustment_time - adjusted
        return True

    def clear_stopped_part(self, part_id: str) -> bool:
        """Stop presenting ``part_id`` while preserving its frozen result."""
        part = self._part(part_id)
        if (
            self._active_part_id != part_id
            or part is None
            or part.state is not PartState.STOPPED
        ):
            return False
        self._active_part_id = None
        return True

    def snapshot(self, *, now: float | None = None) -> TimerSnapshot:
        snapshot_time = _now() if now is None else now
        part = self._part(self._active_part_id)
        if part is None:
            return TimerSnapshot(
                active=False,
                wall_clock_epoch=snapshot_time,
                direction=self._direction,
            )

        elapsed = part.elapsed(snapshot_time)
        remaining = part.effective_seconds - elapsed
        return TimerSnapshot(
            active=True,
            wall_clock_epoch=snapshot_time,
            direction=self._direction,
            active_part_id=part.id,
            active_part_title=part.effective_title,
            active_section=part.section,
            planned_seconds=part.effective_seconds,
            elapsed_seconds=elapsed,
            remaining_seconds=remaining,
            overrun=remaining < 0,
            state=part.state,
            max_added_elapsed_seconds=(
                self._max_added_elapsed_seconds(part) if part.state is PartState.RUNNING else None
            ),
        )

    def pacing_state(self, mode: PacingMode, now: float | None = None) -> PacingState:
        return pacing_state(
            self._schedule, _now() if now is None else now,
            mode=mode, allow_extension=self.allow_pacing_extension,
        )

    def _part(self, part_id: str | None) -> TimerPart | None:
        if self._schedule is None or part_id is None:
            return None
        return self._schedule.part_by_id(part_id)

    def _max_added_elapsed_seconds(self, part: TimerPart) -> int | None:
        schedule = self._schedule
        assert schedule is not None
        # With one active part, completed results precede it in execution order.
        latest_end = max(
            (end for other in schedule.iter_parts()
             if other is not part and (end := other.finished_epoch) is not None),
            default=None,
        )
        if latest_end is None:
            return None
        start = part.first_started_epoch
        if start is None:
            assert part.started_at_epoch is not None
            start = part.started_at_epoch - part.accumulated_seconds
        return max(0, floor(start - latest_end))

    def _freeze_active(self, *, now: float) -> None:
        part = self._part(self._active_part_id)
        if part is not None and part.state is PartState.RUNNING:
            self._freeze_part(part, now=now)

    def _freeze_part(self, part: TimerPart, *, now: float) -> None:
        part.accumulated_seconds = part.elapsed(now)
        part.started_at_epoch = None
        part.state = PartState.STOPPED
        if part.actual_started_epoch is not None:
            part.actual_stopped_epoch = max(now, part.actual_started_epoch)
        schedule = self._schedule
        if schedule is None or (run := schedule.pacing_run) is None:
            return
        finished = part.finished_epoch
        boundary = now if finished is None else finished
        complete = None
        if run.window is not None:
            parts = list(schedule.iter_parts())
            if all(item.id in run.reached_ids for item in parts):
                _, closing = transition_budget(schedule, run.window, parts)
                complete = boundary + closing
        schedule.pacing_run = replace(run, boundary_epoch=boundary, completed_projection_epoch=complete)
