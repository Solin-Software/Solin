"""The audience artwork is always composed at the program resolution."""

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QRect, QRectF
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

from ...core.languages import media_locale
from ...core.script_fonts import localized_font

_WIDTH, _HEIGHT = 1920, 1080
_BADGE = Path(__file__).parents[2] / "ui" / "monitors" / "artwork" / "jw.svg"


@dataclass(frozen=True, slots=True)
class FooterLayout:
    """Normalized geometry for content placed beneath the annual quote."""

    scale: float
    center: float

    def footer(self, width: int, height: int) -> QRectF:
        return QRectF(width * 0.24, height * (self.center - 0.08), width * 0.52, height * 0.16)


BADGE_ROW = FooterLayout(1.0, 0.805)
RESERVED_FOOTER = FooterLayout(0.82, 0.875)


def footer_layout(image: QImage) -> FooterLayout:
    """Measure the finished artwork once, including the installed font and script."""
    w, h = image.width(), image.height()
    footer = BADGE_ROW.footer(w, h)
    # Include breathing room above the digits. Align the scan width to avoid uninitialized row padding.
    region = footer.adjusted(0, -h * 0.025, 0, 0).toAlignedRect()
    region.setWidth((region.width() + 3) // 4 * 4)
    strip = image.copy(region).convertToFormat(QImage.Format.Format_Grayscale8)
    return RESERVED_FOOTER if bytes(strip.constBits()).strip(b"\0") else BADGE_ROW


def paint(quote: str, reference: str, code: str, family: str) -> QImage:
    image = QImage(_WIDTH, _HEIGHT, QImage.Format.Format_ARGB32)
    image.fill(QColor(0, 0, 0))
    if not quote and not reference:
        return image

    lines = [line for line in quote.split("\n") if line.strip()]
    if reference:
        lines.append(reference)
    font = QFont()
    font.setFamilies([name for name in (family, "Georgia", "Noto Serif") if name])
    font = localized_font(font, media_locale(code))
    font.setWeight(QFont.Weight.Normal)
    if code == "J":
        font.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 115)
    else:
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.0)

    size = int(_WIDTH * 0.04)
    while True:
        line_height = int(size * 1.45)
        height = len(lines) * line_height + int(size * 0.45)
        font.setPixelSize(size)
        metrics = QFontMetrics(font)
        if size == 8 or (
            height <= _HEIGHT * 0.8 and all(metrics.horizontalAdvance(line) <= _WIDTH * 0.7 for line in lines)
        ):
            break
        size -= 1

    top = (_HEIGHT - height) // 2
    with QPainter(image) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        painter.setPen(QColor(255, 255, 255))
        painter.setFont(font)
        for index, line in enumerate(lines):
            left = (_WIDTH - metrics.horizontalAdvance(line)) // 2
            painter.drawText(left, top + index * line_height + size, line)
        _badge(painter)
    return image


def _badge(painter: QPainter) -> None:
    size = int(_HEIGHT * 0.15)
    rect = QRect(_WIDTH - size - int(_WIDTH * 0.08), _HEIGHT - size - int(_HEIGHT * 0.12), size, size)
    svg = QSvgRenderer(str(_BADGE))
    if not svg.isValid():
        raise ValueError("Invalid year text artwork")
    # Crop the view box at the square's edges without painting outside it.
    pad = int(size * -0.08)
    painter.save()
    painter.setClipRect(rect)
    painter.fillRect(rect, QColor(51, 51, 51))
    svg.render(painter, QRectF(rect.adjusted(pad, pad, -pad, -pad)))
    painter.restore()
