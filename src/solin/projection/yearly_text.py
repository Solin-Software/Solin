"""Visible Qt surface for the annual-text projection."""

from __future__ import annotations

from PySide6.QtCore import Slot
from PySide6.QtGui import QPaintEvent, QPainter
from PySide6.QtWidgets import QWidget

from ..core.rendering.fonts import FontManager
from .yearly_text_renderer import (
    YEARLY_TEXT_FONT,
    YearlyText,
    YearlyTextCountdown,
    paint_yearly_text,
)

__all__ = ("YearlyTextWidget",)


class YearlyTextWidget(QWidget):
    """Repaint the annual text as presentation data or fonts change."""

    def __init__(
        self,
        font_manager: FontManager,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._font_manager = font_manager
        self.setStyleSheet("background-color: black;")
        self._text = YearlyText()
        self._countdown_remaining: int | None = None
        self._countdown_total = 1
        self._countdown_blink = False

        self._font_manager.font_ready.connect(self._on_font_ready)
        self._font_manager.ensure(YEARLY_TEXT_FONT)

    @Slot(str)
    def _on_font_ready(self, font_name: str) -> None:
        if font_name == YEARLY_TEXT_FONT:
            self.update()

    def set_text(self, quote: str, reference: str, api_code: str = "") -> None:
        self._text = YearlyText(quote, reference, api_code)
        self.update()

    def set_countdown(self, remaining: int, total: int) -> None:
        self._countdown_remaining = int(remaining)
        self._countdown_total = int(total)
        self.update()

    def clear_countdown(self) -> None:
        if self._countdown_remaining is None:
            return
        self._countdown_remaining = None
        self._countdown_blink = False
        self.update()

    def set_countdown_blink(self, on: bool) -> None:
        self._countdown_blink = bool(on)
        if self._countdown_remaining is not None:
            self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        countdown = (
            YearlyTextCountdown(
                self._countdown_remaining, self._countdown_total, self._countdown_blink,
            )
            if self._countdown_remaining is not None else None
        )
        with QPainter(self) as painter:
            paint_yearly_text(
                painter,
                self.size(),
                self._text,
                self._font_manager.family(YEARLY_TEXT_FONT),
                countdown=countdown,
            )
