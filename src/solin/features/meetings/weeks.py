"""A session's selectable local weeks, anchored to Monday."""

from collections.abc import Callable
from datetime import date, timedelta

from PySide6.QtCore import Property, QDate, QDateTime, QObject, Qt, QTime, QTimer, Signal, Slot

_PREVIOUS = 2
_FOLLOWING = 5
_COUNT = _PREVIOUS + 1 + _FOLLOWING


class MeetingWeeks(QObject):
    weeksChanged = Signal()
    selectionChanged = Signal()
    dayChanged = Signal()

    def __init__(
        self, parent: QObject | None = None, *, now: Callable[[], QDateTime] = QDateTime.currentDateTime
    ):
        super().__init__(parent)
        self._now = now
        self._monday = QDate()
        self.today = date.min
        self._selected = _PREVIOUS
        self._rollover = QTimer(self, singleShot=True)
        self._rollover.setTimerType(Qt.TimerType.VeryCoarseTimer)
        self._rollover.timeout.connect(self.refresh)
        self.refresh()

    @property
    def current(self) -> date:
        return date(self._monday.year(), self._monday.month(), self._monday.day())

    @property
    def selected(self) -> date:
        return self.current + timedelta(weeks=self._selected - _PREVIOUS)

    @property
    def oldest(self) -> date:
        return self.current - timedelta(weeks=_PREVIOUS)

    def dates(self) -> tuple[date, ...]:
        return tuple(self.current + timedelta(weeks=offset) for offset in range(-_PREVIOUS, _FOLLOWING + 1))

    @Property(list, notify=weeksChanged)
    def mondays(self) -> list[QDateTime]:
        # Local noon keeps the civil date intact when QML converts it to a JS Date.
        return [
            QDateTime(self._monday.addDays(7 * offset), QTime(12, 0))
            for offset in range(-_PREVIOUS, _FOLLOWING + 1)
        ]

    @Property(int, constant=True)
    def currentIndex(self) -> int:
        return _PREVIOUS

    @Property(int, notify=selectionChanged)
    def selectedIndex(self) -> int:
        return self._selected

    @Slot(int)
    def select(self, index: int) -> None:
        if 0 <= index < _COUNT and index != self._selected:
            self._selected = index
            self.selectionChanged.emit()

    @Slot()
    def refresh(self) -> None:
        now = self._now()
        monday = now.date().addDays(1 - now.date().dayOfWeek())
        local = now.date()
        self._rollover.start(max(1000, now.msecsTo(local.addDays(1).startOfDay())))
        today = date(local.year(), local.month(), local.day())
        if today == self.today:
            return
        self.today = today
        if monday == self._monday:
            self.dayChanged.emit()
            return
        # Follow the current week, but keep an explicitly browsed date while it remains selectable.
        index = _PREVIOUS
        if self._selected != _PREVIOUS:
            candidate = self._selected - self._monday.daysTo(monday) // 7
            if 0 <= candidate < _COUNT:
                index = candidate
        self._monday = monday
        changed = self._selected != index
        self._selected = index
        self.weeksChanged.emit()
        if changed:
            self.selectionChanged.emit()
