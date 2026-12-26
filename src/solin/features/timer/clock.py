"""Demand-driven updates for the selected part and optional wall-clock displays."""

import math
import time
from collections.abc import Callable

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot

from .models import PartState, PartTimerDisplay
from .pacing import PacingState
from .snapshots import Anchor, Reading


class PartClock(QObject):
    """A late wakeup samples the current instant, never a backlog of missed ticks."""

    tick = Signal(object)

    def __init__(self, parent: QObject, *, now: Callable[[], float] = time.time):
        super().__init__(parent)
        self._now = now
        self._anchor: Anchor | None = None
        self._pacing: PacingState | None = None
        self._display = PartTimerDisplay.TIMER
        self._consumers: set[str] = set()
        self._deadline = QTimer(self, singleShot=True)
        self._deadline.setTimerType(Qt.TimerType.PreciseTimer)
        self._deadline.timeout.connect(self.refresh)
        self._closed = False

    @property
    def scheduled(self) -> bool:
        return self._deadline.isActive()

    def set_demand(self, consumer: str, active: bool) -> None:
        """Consumers use stable IDs, independent of the number of signal connections."""
        if self._closed or not consumer or active == (consumer in self._consumers):
            return
        if active:
            self._consumers.add(consumer)
            self.refresh()
        else:
            self._consumers.discard(consumer)
            if not self._consumers:
                self._deadline.stop()

    def bind(self, anchor: Anchor, pacing: PacingState, display: PartTimerDisplay) -> None:
        if not self._closed:
            self._anchor = anchor
            self._pacing = pacing
            self._display = display
            self.refresh()

    def sample(self) -> Reading | None:
        if self._anchor is None or self._pacing is None:
            return None
        now = self._now()
        return Reading(self._anchor.at(now), self._pacing.at(now))

    @Slot()
    def refresh(self) -> None:
        """Also called after a time change or resume from sleep."""
        if not self._consumers or (reading := self.sample()) is None:
            return
        timer = reading.timer
        now = timer.wall_clock_epoch
        delay = 1 - now % 1
        if timer.state is PartState.RUNNING:
            # The part can start between civil seconds. Both boundaries matter for a dual display.
            part_delay = 1 - timer.elapsed_seconds % 1
            delay = min(delay, part_delay) if self._display is not PartTimerDisplay.TIMER else part_delay
        elif timer.active and self._anchor and self._anchor.hold_until is not None:
            delay = min(delay, self._anchor.hold_until - now)
        self._deadline.start(max(1, math.ceil(delay * 1000)))
        self.tick.emit(reading)

    def close(self) -> None:
        self._closed = True
        self._deadline.stop()
        self._consumers.clear()
        self._anchor = self._pacing = None
