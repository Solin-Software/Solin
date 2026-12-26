"""Profile-owned projected countdown with an optional, identity-checked destination."""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot

from ..meetings.model import Schedule
from ..meetings.occurrences import CLOCK_RECHECK_MS, Occurrence, remaining_ms
from .countdown_policy import (
    Automation,
    BlockingReason,
    CountdownRun,
    CountdownSettings,
    CountdownStatus,
    DestinationState,
    clock_target,
    duration_target,
    suggested_manual_target,
)

_log = logging.getLogger(__name__)
_BLINK_MS = 400
_FINAL_MS = 5000


class CountdownDestination(Protocol):
    """Report external changes via Countdown.refresh on the owning thread.

    State reads are synchronous and side-effect free. Start must check permission
    and adopt the exact run on success. Stop may release only that same token.
    Observe Countdown.changed and pull the latest frame after acceptance.
    """

    def state(self) -> DestinationState: ...
    def start(self, run: CountdownRun) -> bool: ...
    def stop(self, run: CountdownRun) -> None: ...


@dataclass(frozen=True, slots=True)
class CountdownFrame:
    run: CountdownRun
    remaining: int
    blink_on: bool = False

    @property
    def fraction(self) -> float:
        # A backward wall-clock correction may temporarily extend the remaining time.
        return min(1.0, self.remaining / self.run.total)


@dataclass(frozen=True, slots=True)
class CountdownSnapshot:
    settings: CountdownSettings
    schedule: Schedule | None
    status: CountdownStatus
    next_occurrence: Occurrence | None = None
    blocking_reason: BlockingReason = BlockingReason.NONE
    has_projection_target: bool = False
    frame: CountdownFrame | None = None


class _Deadline(QTimer):
    """One session's single-shot clock, including nested event loops during admission."""

    advanced = Signal()

    def __init__(self, owner: "Countdown", run: CountdownRun, now: datetime):
        super().__init__(owner)
        self.setSingleShot(True)
        self.setTimerType(Qt.TimerType.PreciseTimer)
        self._now = owner.now
        self._monotonic_ns = owner.monotonic_ns
        self._zero_ns: int | None = None
        self.run = run
        self.frame: CountdownFrame | None = self.sample(now)
        self.timeout.connect(self._tick)

    def sample(self, now: datetime) -> CountdownFrame | None:
        if self._zero_ns is None:
            ms = remaining_ms(self.run.target, now)
            if ms:
                self.start((ms - 1) % 1000 + 1)
                return CountdownFrame(self.run, (ms + 999) // 1000)
            # Zero gets its full five seconds even after sleep or a wall-clock correction.
            self._zero_ns = self._monotonic_ns()
        elapsed = (self._monotonic_ns() - self._zero_ns) // 1_000_000
        if elapsed >= _FINAL_MS:
            return None
        self.start(min(_BLINK_MS - elapsed % _BLINK_MS, _FINAL_MS - elapsed))
        return CountdownFrame(self.run, 0, bool(elapsed // _BLINK_MS % 2))

    @Slot()
    def _tick(self) -> None:
        if self.frame is None:
            return
        previous = self.frame
        self.frame = self.sample(self._now())
        if previous != self.frame:
            self.advanced.emit()

    def retire(self) -> None:
        self.stop()
        self.frame = None
        self.deleteLater()


class Countdown(QObject):
    changed = Signal()
    automatic_started = Signal(object)  # Occurrence
    missed = Signal(object, object)  # Occurrence, BlockingReason

    def __init__(
        self,
        settings: CountdownSettings,
        schedule: Schedule | None,
        parent: QObject | None = None,
        *,
        now: Callable[[], datetime] = datetime.now,
        monotonic_ns: Callable[[], int] = time.monotonic_ns,
    ) -> None:
        super().__init__(parent)
        self.now = now
        self.monotonic_ns = monotonic_ns
        self._settings = settings.normalized()
        self._schedule = schedule
        self._automation = Automation()
        self._destination: CountdownDestination | None = None
        self._pending: _Deadline | None = None
        self._active: _Deadline | None = None
        self._closed = False
        self._snapshot = CountdownSnapshot(self._settings, schedule, CountdownStatus.DETACHED)
        self._wake = QTimer(self, singleShot=True)
        self._wake.setTimerType(Qt.TimerType.PreciseTimer)
        self._wake.timeout.connect(self.refresh)

    def snapshot(self) -> CountdownSnapshot:
        return self._snapshot

    def suggested_manual_target(self) -> tuple[int, int, bool]:
        return suggested_manual_target(self._schedule, self.now())

    def set_settings(self, settings: CountdownSettings) -> None:
        if not self._closed and self._settings != settings:
            self._settings = settings.normalized()
            self.refresh()

    def set_schedule(self, schedule: Schedule | None) -> None:
        if not self._closed and self._schedule != schedule:
            self._schedule = schedule
            self._automation.reset_tracking()
            self.refresh()

    def bind(self, destination: CountdownDestination | None) -> None:
        if self._closed or destination is self._destination:
            return
        self._replace_destination(destination)
        self.refresh()

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._replace_destination(None)
            self._snapshot = CountdownSnapshot(self._settings, self._schedule, CountdownStatus.DETACHED)

    def _replace_destination(self, destination: CountdownDestination | None) -> None:
        previous = self._destination
        self._destination = destination
        self._wake.stop()
        self._automation.reset_tracking()
        if previous is not None:
            self._cancel(previous, suppress=False)

    def start_to_time(self, hour: int, minute: int) -> bool:
        now = self.now()
        try:
            target = clock_target(now, hour, minute)
        except (ValueError, OverflowError):
            return False
        return self._start(target, now)

    def start_duration(self, seconds: int) -> bool:
        now = self.now()
        return self._start(duration_target(now, seconds), now)

    def stop(self) -> None:
        if self._destination is not None and (self._active or self._pending):
            self._cancel(self._destination, suppress=True)
            self.refresh()

    def _cancel(self, destination: CountdownDestination, *, suppress: bool) -> None:
        pending, active = self._pending, self._active
        self._pending = self._active = None
        for deadline in (pending, active):
            if deadline:
                if suppress:
                    self._automation.release(deadline.run, displaced=False)
                deadline.retire()
                self._release(destination, deadline.run)

    @staticmethod
    def _release(destination: CountdownDestination, run: CountdownRun) -> None:
        try:
            if destination.state().current is run:
                destination.stop(run)
        except Exception:  # noqa: BLE001 - a destination can disappear during teardown
            _log.exception("Could not release countdown")

    def _start(self, target: datetime, now: datetime, occurrence: Occurrence | None = None) -> bool:
        destination = self._destination
        if destination is None:
            return False
        state = destination.state()
        if occurrence is None:
            if not state.allow_manual:
                return False
            total = max(1, (remaining_ms(target, now) + 999) // 1000)
        else:
            now = self.now()
            if state.blocking_reason or target.timestamp() <= now.timestamp():
                self._evaluate(rejected=occurrence)
                return False
            # Late starts and retries share the full scheduled window.
            total = self._settings.lead_seconds

        run = CountdownRun(target, self._settings.presentation, total, occurrence)
        deadline = _Deadline(self, run, now)
        if self._pending:
            self._pending.retire()
        self._pending = deadline
        try:
            accepted = destination.start(run)
        except Exception:  # noqa: BLE001 - roll back only this attempt, including partial admission
            _log.exception("Could not start countdown")
            accepted = False

        if self._pending is not deadline:
            self._release(destination, run)
            return False
        state = destination.state()
        if deadline.frame is not None:
            deadline.frame = deadline.sample(self.now())
        valid = accepted and state.current is run and deadline.frame is not None
        if occurrence:
            valid = (
                valid
                and state.has_window
                and state.allow_automatic
                and self._settings.enabled
                and occurrence.in_schedule(self._schedule)
            )
        if valid:
            if self._active:
                self._active.retire()
            self._active = deadline
            deadline.advanced.connect(self._advance)
        else:
            deadline.retire()
            self._release(destination, run)
        if self._pending is deadline:
            self._pending = None
        self._evaluate(rejected=occurrence if not valid else None)
        return self._active is deadline

    @Slot()
    def _advance(self) -> None:
        if self._active is self.sender():
            self._evaluate()

    @Slot()
    def refresh(self) -> None:
        """Resample on destination changes, system clock changes and resume."""
        self._evaluate(resample=True)

    def _evaluate(self, rejected: Occurrence | None = None, *, resample: bool = False) -> None:
        if self._closed or self._pending:
            return
        self._wake.stop()
        destination = self._destination
        if destination is None:
            self._publish(CountdownSnapshot(self._settings, self._schedule, CountdownStatus.DETACHED))
            return

        state = destination.state()
        if self._active:
            run = self._active.run
            if state.current is not run:
                self._automation.release(run, displaced=state.busy or state.current is not None)
                self._active.retire()
                self._active = None
            elif run.occurrence and not run.occurrence.in_schedule(self._schedule):
                self._active.retire()
                self._active = None
                self._release(destination, run)
                self.refresh()
                return

        now = self.now()
        if self._active:
            if resample and self._active.frame is not None:
                self._active.frame = self._active.sample(now)
            if self._active.frame is None:
                self.stop()
                return
        active = self._active.run if self._active else None
        crossed = self._automation.crossed(now, active)
        if crossed and crossed[1]:
            self.missed.emit(*crossed)
            self.refresh()
            return
        decision = self._automation.decide(self._settings, self._schedule, now, state, active)
        if decision.status is CountdownStatus.WAITING_FOR_PROJECTION and not decision.reason:
            occurrence = decision.occurrence
            assert occurrence is not None
            if occurrence != rejected:
                self._start(occurrence.starts_at, now, occurrence)
                return
            decision = self._automation.rejected(decision)
        if decision.delay_ms is not None:
            # A system clock correction need not trigger an application state change.
            self._wake.start(min(CLOCK_RECHECK_MS, decision.delay_ms))
        self._publish(
            CountdownSnapshot(
                self._settings,
                self._schedule,
                decision.status,
                decision.occurrence,
                decision.reason,
                state.has_window,
                self._active.frame if self._active else None,
            )
        )
        if (
            active
            and active.occurrence
            and self._active
            and self._active.run is active
            and self._automation.started(active.occurrence)
        ):
            self.automatic_started.emit(active.occurrence)

    def _publish(self, snapshot: CountdownSnapshot) -> None:
        if self._snapshot != snapshot:
            self._snapshot = snapshot
            self.changed.emit()
