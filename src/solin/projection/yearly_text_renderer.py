"""Paint the annual-text presentation on a Qt paint device."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QByteArray, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QFontMetricsF, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

from ..core.timer.render import format_fixed_countdown
from ..ui.fonts import timer_digit_font_family

YEARLY_TEXT_FONT = "Wt-ClearText-Bold"

_JW_BADGE_SVG = b"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 151 153">
  <path fill="black" d="M47.34 87c.22-13.47-.15-26.95.16-40.43 2.33 0 4.66 0 6.99-.01.25 13.48.1 26.97.08 40.46.09 6.42-3.16 13.91-9.88 15.63-6.87 1.58-14.59.65-20.24-3.8 1.03-1.94 2.09-3.86 3.14-5.78 3.76 2.25 7.87 4.83 12.46 4.07 4.68-.73 7.34-5.74 7.29-10.14m14.14-40.42c2.57.01 5.15.01 7.72.05 1.74 9.51 4.19 18.88 5.95 28.39.93 4.65 1.7 9.36 3.24 13.86 4.04-13.41 8.11-26.81 12.45-40.12 1.83-.06 3.66-.11 5.5-.15 3.19 7.38 4.6 15.36 7.14 22.97 1.89 5.54 3.1 11.28 4.95 16.84 1.12-1.86 1.63-3.97 2.02-6.09 2.35-11.94 5.51-23.7 7.76-35.66 2.51-.08 5.02-.08 7.53-.11-4.7 18.69-9.12 37.44-13.86 56.11-2.11.01-4.22 0-6.33 0-4.19-13.92-7.88-27.99-11.96-41.95-4.46 13.96-8.67 28.01-13.2 41.94-1.99.02-3.97.04-5.95.05-4.6-18.64-8.58-37.43-12.96-56.13"/>
</svg>"""


@dataclass(frozen=True, slots=True)
class YearlyText:
    quote: str = ""
    reference: str = ""
    api_code: str = ""


@dataclass(frozen=True, slots=True)
class YearlyTextCountdown:
    remaining: int
    total: int
    blink: bool = False


@dataclass(frozen=True, slots=True)
class _CountdownLayout:
    font: QFont
    text: str
    text_rect: QRectF
    bar_rect: QRectF
    progress: float
    color: QColor


def paint_yearly_text(
    painter: QPainter,
    size: QSize,
    text: YearlyText,
    font_family: str,
    *,
    countdown: YearlyTextCountdown | None = None,
) -> None:
    """Paint the full surface at the painter's origin."""
    width = size.width()
    height = size.height()
    badge_rect = _badge_rect(width, height)
    countdown_layout = (
        _countdown_layout(width, height, badge_rect, countdown)
        if countdown is not None else None
    )
    painter.save()
    try:
        painter.fillRect(QRect(0, 0, width, height), QColor(0, 0, 0))
        if text.quote or text.reference:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
            _paint_text(painter, width, height, text, font_family, countdown_layout)
            _paint_badge(painter, badge_rect)
        if countdown_layout is not None:
            _paint_countdown(painter, countdown_layout)
    finally:
        painter.restore()


def _paint_text(
    painter: QPainter,
    width: int,
    height: int,
    text: YearlyText,
    font_family: str,
    countdown: _CountdownLayout | None,
) -> None:
    font = QFont()
    font.setFamilies([font_family, "Georgia", "Noto Serif"])
    font.setWeight(QFont.Weight.Normal)
    if text.api_code == "J":
        font.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 115)
    else:
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.0)

    lines = [line for line in text.quote.split("\n") if line.strip()]
    if text.reference:
        lines.append(text.reference)
    max_base_size = max(12, int(width * 0.040))
    max_text_w = int(width * 0.70)
    max_text_h = int(height * 0.80)

    # Keep the idle framing unless the text would collide with the countdown.
    bottom_limit = (
        countdown.text_rect.top() - max(8, int(height * 0.025))
        if countdown is not None else height
    )
    minimum_size = 1 if countdown is not None else 8
    best_size = minimum_size
    for pixel_size in range(max_base_size, minimum_size - 1, -1):
        block_height = len(lines) * int(pixel_size * 1.45) + int(pixel_size * 0.45)
        block_bottom = (height - block_height) // 2 + block_height
        if block_height > max_text_h or block_bottom > bottom_limit:
            continue
        font.setPixelSize(pixel_size)
        metrics = QFontMetrics(font)
        if all(metrics.horizontalAdvance(line) <= max_text_w for line in lines):
            best_size = pixel_size
            break

    font.setPixelSize(best_size)
    metrics = QFontMetrics(font)
    line_height = int(best_size * 1.45)
    block_height = len(lines) * line_height + int(best_size * 0.45)
    start_y = (height - block_height) // 2
    painter.setPen(QColor(255, 255, 255))
    painter.setFont(font)
    for index, line in enumerate(lines):
        x = (width - metrics.horizontalAdvance(line)) // 2
        y = start_y + index * line_height + best_size
        painter.drawText(x, y, line)


def _badge_rect(width: int, height: int) -> QRect:
    size = int(min(width, height) * 0.15)
    x = width - size - int(width * 0.08)
    y = height - size - int(height * 0.12)
    return QRect(x, y, size, size)


def _paint_badge(painter: QPainter, rect: QRect) -> None:
    if rect.isEmpty():
        return
    background = QColor(51, 51, 51)
    # Cover the badge bounds before blitting, including fractional-scale edges.
    painter.fillRect(rect, background)
    badge = QImage(rect.size(), QImage.Format.Format_RGB32)
    badge.fill(background)
    svg = QSvgRenderer(QByteArray(_JW_BADGE_SVG))
    pad = int(rect.width() * -0.08)
    with QPainter(badge) as badge_painter:
        badge_painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        svg.render(badge_painter, QRectF(badge.rect().adjusted(pad, pad, -pad, -pad)))
    painter.drawImage(rect.topLeft(), badge)


def _countdown_layout(
    width: int,
    height: int,
    badge_rect: QRect,
    countdown: YearlyTextCountdown,
) -> _CountdownLayout:
    font_size = max(18, int(min(width, height) * 0.099))
    font = QFont()
    font.setFamilies([timer_digit_font_family(), "Consolas", "monospace"])
    font.setPixelSize(font_size)
    font.setWeight(QFont.Weight.DemiBold)
    font.setKerning(False)

    remaining = max(0, countdown.remaining)
    total = max(1, countdown.total)
    text = format_fixed_countdown(remaining, total)
    metrics = QFontMetricsF(font)
    text_width = max(1.0, metrics.horizontalAdvance(text))
    text_height = metrics.height()
    bar_height = max(2, int(font_size * 0.06))
    gap = max(4, int(font_size * 0.16))
    text_rect = QRectF(
        (width - text_width) / 2.0,
        badge_rect.y() + (badge_rect.height() - text_height) / 2.0,
        text_width,
        text_height,
    )
    bar_rect = QRectF(text_rect.left(), text_rect.bottom() + gap, text_width, bar_height)
    progress = min(1.0, remaining / total)
    color = QColor("#ef4444") if countdown.blink else QColor("#f8fafc")
    return _CountdownLayout(font, text, text_rect, bar_rect, progress, color)


def _paint_countdown(painter: QPainter, layout: _CountdownLayout) -> None:
    painter.setFont(layout.font)
    painter.setPen(layout.color)
    painter.drawText(layout.text_rect, Qt.AlignmentFlag.AlignCenter, layout.text)
    painter.fillRect(layout.bar_rect, QColor("#3f3f46"))
    progress_rect = QRectF(layout.bar_rect)
    progress_rect.setWidth(progress_rect.width() * layout.progress)
    painter.fillRect(progress_rect, layout.color)
