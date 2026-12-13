"""Circular countdown widget for Qt projection views."""

from PySide6.QtGui import QPainter, QPaintEvent
from PySide6.QtWidgets import QSizePolicy, QWidget

from ..projection.circular_timer_renderer import paint_circular_timer


class CircularTimerWidget(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._remaining_seconds = 0
        self._total_seconds = 1
        self._blink_on = False
        self.setMinimumSize(120, 120)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def update_data(self, remaining: int, total: int) -> None:
        self._remaining_seconds = remaining
        self._total_seconds = total
        self.update()

    def set_blink(self, on: bool) -> None:
        self._blink_on = on
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        with QPainter(self) as painter:
            paint_circular_timer(
                painter,
                self.size(),
                remaining_seconds=self._remaining_seconds,
                total_seconds=self._total_seconds,
                blink_on=self._blink_on,
            )
