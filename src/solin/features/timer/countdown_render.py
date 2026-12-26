"""Audience frames, painted exclusively on a worker. Never read live Qt objects here."""

from dataclasses import dataclass
from math import cos, pi, sin
from threading import Event

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFontMetricsF,
    QImage,
    QLinearGradient,
    QPainter,
    QPen,
    QRadialGradient,
)

from ..yeartext.painting import FooterLayout
from .clock_face import digit_font
from .countdown import CountdownFrame
from .models import MediaCountdownPresentation


@dataclass(frozen=True, slots=True)
class Artwork:
    frame: CountdownFrame
    aspect: float
    annual_path: str
    layout: FooterLayout
    digit_family: str


def countdown_text(remaining: int, total: int) -> str:
    hours, rest = divmod(remaining, 3600)
    minutes, seconds = divmod(rest, 60)
    prefix = f"{hours:02}:" if hours or total >= 3600 else ""
    return f"{prefix}{minutes:02}:{seconds:02}"


def _digits(painter: QPainter, job: Artwork, area: QRectF, *, bar: bool = False) -> None:
    frame = job.frame
    text = countdown_text(frame.remaining, frame.run.total)
    font = digit_font(job.digit_family)
    font.setPixelSize(100)
    width = QFontMetricsF(font).horizontalAdvance(text)
    # The annual footer shares the badge row with a track underneath the digits.
    size = area.height() * 0.62 if bar else area.height()
    font.setPixelSize(max(1, int(min(size, area.width() * 100 / width))))
    painter.setFont(font)
    painter.setPen(QColor("#ff867e" if frame.blink_on else "#f6fbff"))
    metrics = QFontMetricsF(font)
    center = area.center()
    width = metrics.horizontalAdvance(text)
    left = center.x() - width / 2
    painter.drawText(QPointF(left, center.y() + metrics.capHeight() / 2), text)
    if bar:
        thickness = max(1.0, font.pixelSize() * 0.06)
        track = QRectF(left, area.bottom() - thickness, width, thickness)
        painter.fillRect(track, QColor("#3f3f46"))
        track.setWidth(width * frame.fraction)
        painter.fillRect(track, painter.pen().color())


def _dial(painter: QPainter, canvas: QRectF, job: Artwork) -> None:
    frame = job.frame
    side = min(canvas.width(), canvas.height())
    center = canvas.center()
    glow = QRadialGradient(center, side * 0.68)
    glow.setColorAt(0, QColor("#192a48"))
    glow.setColorAt(1, QColor("#060a14"))
    painter.fillRect(canvas, glow)
    painter.translate(center)
    painter.scale(side / 1000, side / 1000)
    ring = QRectF(-384, -384, 768, 768)
    pen = QPen(QColor("#293a54"), 20)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    painter.drawEllipse(ring)
    gradient = QLinearGradient(ring.topLeft(), ring.bottomRight())
    if frame.remaining > 30:
        colors = "#66f1d2", "#74a6ff"
    elif frame.remaining > 10:
        colors = "#ffe39b", "#ff9752"
    else:
        colors = "#ffae91", "#ff657b"
    gradient.setColorAt(0, QColor(colors[0]))
    gradient.setColorAt(1, QColor(colors[1]))
    pen.setBrush(gradient)
    painter.setPen(pen)
    fraction = frame.fraction
    if fraction:
        painter.drawArc(ring, 90 * 16, -round(fraction * 360 * 16))
    elif frame.blink_on:
        painter.drawEllipse(ring)
    for index in range(60):
        angle = index * pi / 30
        direction = QPointF(sin(angle), -cos(angle))
        major = index % 5 == 0
        pen.setWidthF(5 if major else 2.5)
        pen.setColor(QColor("#9fb5d1" if major else "#526680"))
        painter.setPen(pen)
        painter.drawLine(direction * 421, direction * (441 if major else 429))
    _digits(painter, job, QRectF(-300, -125, 600, 250))


@dataclass(frozen=True, slots=True)
class Annual:
    path: str
    image: QImage


def _annual(path: str, layout: FooterLayout) -> Annual | None:
    # YearText publishes immutable frames including the correct script, badge and font.
    image = QImage(path) if path else QImage()
    if image.isNull():
        return None
    w, h = image.width(), image.height()
    if layout.scale < 1:
        scale = layout.scale
        compact = QImage(image.size(), QImage.Format.Format_ARGB32)
        compact.fill(Qt.GlobalColor.black)
        with QPainter(compact) as painter:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawImage(QRectF((1 - scale) * w / 2, 0, scale * w, scale * h), image)
        image = compact
    return Annual(path, image)


def render(job: Artwork, cached: Annual | None, stop: Event) -> tuple[QImage, Annual | None] | None:
    annual = None
    if job.frame.run.presentation is MediaCountdownPresentation.YEARLY_TEXT:
        annual = cached if cached and cached.path == job.annual_path else _annual(job.annual_path, job.layout)
    if stop.is_set():
        return None
    # Keep the program budget bounded for portrait and ultrawide screens too.
    height = min(1920, 1920 / job.aspect)
    image = QImage(max(1, round(height * job.aspect)), max(1, round(height)), QImage.Format.Format_ARGB32)
    canvas = QRectF(image.rect())
    with QPainter(image) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        if annual:
            painter.fillRect(canvas, Qt.GlobalColor.black)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            scale = min(canvas.width() / annual.image.width(), canvas.height() / annual.image.height())
            painter.translate(canvas.center())
            painter.scale(scale, scale)
            painter.translate(-annual.image.width() / 2, -annual.image.height() / 2)
            painter.drawImage(0, 0, annual.image)
            footer = job.layout.footer(annual.image.width(), annual.image.height())
            _digits(painter, job, footer, bar=True)
        else:
            _dial(painter, canvas, job)
    return image, annual
