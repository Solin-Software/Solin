"""Wall-clock scheduling for one projected media countdown."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QDateTime, QObject, Qt, QTimer, Signal, Slot

from ..core.foundation.time_utils import ceil_remaining_seconds


_BLINK_MS = 400
_FINAL_MS = 5_000


class MediaCountdownEngine(QObject):
    """Schedule observable second boundaries, then a full final phase at zero.

    Each run owns its Qt event sources. Retiring them before notifying listeners
    lets a synchronous listener replace the run, even with the same deadline.
    """

    remaining_changed = Signal(int, int)  # session id, seconds
    blink_changed = Signal(int, bool)
    finished = Signal(int)

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        now: Callable[[], QDateTime] = QDateTime.currentDateTime,
    ) -> None:
        super().__init__(parent)
        self._now = now
        self._timer: QTimer | None = None
        self._finish: QTimer | None = None
        self._session_id: int | None = None
        self._target = QDateTime()
        self._remaining = 0
        self._blink_on = False
        self._closed = False

    @property
    def session_id(self) -> int | None:
        return self._session_id

    @property
    def frame(self) -> tuple[int, bool]:
        """Latest seconds and blink phase, including events during startup."""
        return self._remaining, self._blink_on

    def start(self, session_id: int, target: QDateTime) -> int:
        """Arm the run and return its initial value from the same clock sample."""
        if self._closed:
            raise RuntimeError("Media countdown engine is closed")
        if not target.isValid():
            raise ValueError("Invalid countdown target")
        self.cancel()
        self._session_id = session_id
        self._blink_on = False
        self._target = QDateTime(target)
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._advance)
        self._schedule(self._timer)
        return self._remaining

    def cancel(self) -> None:
        self._session_id = None
        for timer in (self._timer, self._finish):
            if timer is not None:
                timer.stop()
                timer.deleteLater()
        self._timer = self._finish = None

    def shutdown(self) -> None:
        self._closed = True
        self.cancel()

    def _schedule(self, timer: QTimer) -> None:
        milliseconds = self._now().msecsTo(self._target)
        self._remaining = ceil_remaining_seconds(milliseconds)
        if self._remaining:
            # With ceiling rounding the next change is in [1, 1000] ms.
            timer.start(milliseconds - (self._remaining - 1) * 1000)
            return

        # Start both deadlines when zero is observed, even after sleep.
        timer.setSingleShot(False)
        timer.start(_BLINK_MS)
        self._finish = QTimer(self)
        self._finish.setTimerType(Qt.TimerType.PreciseTimer)
        self._finish.setSingleShot(True)
        self._finish.timeout.connect(self._complete)
        self._finish.start(_FINAL_MS)

    @Slot()
    def _advance(self) -> None:
        session_id = self._session_id
        timer = self._timer
        if session_id is None or timer is None or self.sender() is not timer:
            return
        if self._remaining == 0:
            self._blink_on = not self._blink_on
            self.blink_changed.emit(session_id, self._blink_on)
            return
        previous = self._remaining
        self._schedule(timer)
        if self._remaining != previous:
            self.remaining_changed.emit(session_id, self._remaining)

    @Slot()
    def _complete(self) -> None:
        session_id = self._session_id
        if session_id is None or self.sender() is not self._finish:
            return
        self.cancel()
        self.finished.emit(session_id)
