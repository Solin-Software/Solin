"""Replay immutable lines at their measured baselines with worker-local Qt objects."""

from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter

from .themes import Theme, background


@dataclass(frozen=True, slots=True)
class Face:
    families: tuple[str, ...]
    pixels: int
    color: str
    weight: QFont.Weight = QFont.Weight.Normal

    def font(self) -> QFont:
        font = QFont(self.families)
        font.setPixelSize(self.pixels)
        font.setWeight(self.weight)
        font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        return font


@dataclass(frozen=True, slots=True)
class Run:
    face: Face
    text: str
    left: float
    baseline: float
    rtl: bool


@dataclass(frozen=True, slots=True)
class Canvas:
    width: int
    height: int
    theme: Theme
    rtl: bool
    picture: QImage | None = None

    @property
    def zoom(self) -> float:
        # Keep line breaks stable between preview and program resolutions.
        return min(self.width / 1920, self.height / 1080)

    @property
    def frame(self) -> QRectF:
        return QRectF(0, 0, self.width / self.zoom, self.height / self.zoom)

    def _divider(self, painter: QPainter, frame: QRectF, position: float) -> None:
        theme = self.theme
        thickness = theme.divider
        w, h = frame.width(), frame.height()
        if theme.placement in ("side", "end"):
            x = w * position - thickness / 2
            rect = QRectF(x, h * theme.margin_y, thickness, h * (1 - 2 * theme.margin_y))
        else:
            y = h * position - thickness / 2
            rect = QRectF(w * theme.margin_x, y, w * (1 - 2 * theme.margin_x), thickness)
        painter.fillRect(rect, QColor(theme.divider_color))

    def render(self, runs: tuple[Run, ...], divider: float) -> QImage:
        image = QImage(self.width, self.height, QImage.Format.Format_RGB32)
        if image.isNull():
            raise OSError("Cannot allocate projection frame")
        fonts: dict[Face, QFont] = {}
        with QPainter(image) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
            zoom = self.zoom
            painter.scale(zoom, zoom)
            frame = self.frame
            background(painter, frame, self.theme, self.rtl, self.picture)
            if self.theme.divider:
                self._divider(painter, frame, divider)
            for run in runs:
                if run.face not in fonts:
                    fonts[run.face] = run.face.font()
                painter.setFont(fonts[run.face])
                painter.setPen(QColor(run.face.color))
                painter.setLayoutDirection(
                    Qt.LayoutDirection.RightToLeft if run.rtl else Qt.LayoutDirection.LeftToRight
                )
                # A fractional x can rasterize differently on a worker's first use of the font.
                # Snap only the origin to a device pixel, preserving advances and the measured baseline.
                left = round(run.left * zoom) / zoom
                # QTextLine excludes trailing spaces from its advance, including in RTL text.
                painter.drawText(QPointF(left, run.baseline), run.text.rstrip())
        return image
