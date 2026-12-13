"""Paint the circular media countdown on a Qt paint device."""

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen

from ..core.timer.render import format_circular_countdown


_WARNING_SECONDS = 30
_BLINK_COLOR = QColor("#ef4444")


def paint_circular_timer(
    painter: QPainter,
    size: QSize,
    *,
    remaining_seconds: int,
    total_seconds: int,
    blink_on: bool,
) -> None:
    """Paint the countdown across the given surface in logical pixels."""
    remaining = max(0, remaining_seconds)
    progress = min(1.0, remaining / max(1, total_seconds))
    width, height = size.width(), size.height()
    short_edge = min(width, height)
    margin = max(32, short_edge // 8)
    diameter = max(80, short_edge - 2 * margin)
    ring_rect = QRectF((width - diameter) / 2, (height - diameter) / 2, diameter, diameter)
    pen_width = max(8, diameter // 14)
    inset = pen_width / 2
    arc_rect = ring_rect.adjusted(inset, inset, -inset, -inset)

    painter.save()
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(0, 0, width, height, Qt.GlobalColor.white)

        pen = QPen(QColor("#e2e8f0"))
        pen.setWidth(pen_width)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.drawArc(arc_rect, 0, 360 * 16)
        if progress > 0:
            pen.setColor(_BLINK_COLOR if blink_on else _progress_color(remaining))
            painter.setPen(pen)
            painter.drawArc(arc_rect, 90 * 16, int(-progress * 360 * 16))

        text = format_circular_countdown(remaining)
        if remaining >= 3600:
            point_size = max(14, int(diameter * 0.14))
        else:
            point_size = max(20, int(diameter * 0.22))

        painter.setFont(QFont("Segoe UI", point_size, QFont.Weight.Bold))
        painter.setPen(_BLINK_COLOR if blink_on else QColor("#1e293b"))
        painter.drawText(ring_rect, Qt.AlignmentFlag.AlignCenter, text)
    finally:
        painter.restore()


def _progress_color(remaining: int) -> QColor:
    if remaining > _WARNING_SECONDS:
        return QColor("#3b82f6")
    warning_progress = (_WARNING_SECONDS - remaining) / _WARNING_SECONDS
    if warning_progress < 0.5:
        blend = warning_progress * 2
        return QColor(
            int(59 + blend * (251 - 59)), int(130 + blend * (146 - 130)), int(246 - blend * 246)
        )
    blend = (warning_progress - 0.5) * 2
    return QColor(int(251 + blend * (239 - 251)), int(146 - blend * 146), 0)
