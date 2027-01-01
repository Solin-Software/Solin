"""Audience palettes, reference placement and resolution-independent artwork."""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QRadialGradient
from PySide6.QtSvg import QSvgRenderer

from solin.core.media.frame_channel import frame_size
from solin.core.media.managed_images import is_asset, load_image

_COLOR = re.compile(r"#[0-9A-Fa-f]{6}")
_SMOOTH = Qt.TransformationMode.SmoothTransformation


def _pixels(value: int, low: int, high: int) -> None:
    if type(value) is not int or not low <= value <= high:
        raise ValueError("Invalid theme size")


@dataclass(frozen=True, slots=True)
class Theme:
    background: str
    text: str
    title: str
    placement: Literal["leading", "center", "footer", "side", "end"]
    serif: bool = False
    texture: Literal["waves", "vellum"] | None = None
    number: str = ""
    vertical: str = "group"
    margin_x: float = 0.075
    margin_y: float = 0.075
    split: float = 0.30
    gap: int = 48
    divider: int = 0
    divider_color: str = "#A6CDFF"
    band_color: str = "#2D3540"
    family: str = ""
    title_family: str = ""
    size: int = 100
    title_size: int = 76
    bold: bool = False
    title_bold: bool = True
    alignment: str = "start"
    image: str = ""
    fit: str = "cover"
    zoom: float = 1.0
    offset_x: float = 0.0
    offset_y: float = 0.0
    blur: float = 0.0
    overlay_color: str = "#000000"
    overlay_opacity: float = 0.0

    def band_on_right(self, rtl: bool) -> bool:
        return rtl != (self.placement == "end")

    def __post_init__(self) -> None:
        if (
            self.placement not in ("leading", "center", "footer", "side", "end")
            or self.vertical not in ("group", "fixed", "body")
            or self.alignment not in ("start", "center", "end")
            or self.texture not in (None, "waves", "vellum")
            or self.fit not in ("cover", "contain")
        ):
            raise ValueError("Invalid theme option")
        if any(type(flag) is not bool for flag in (self.serif, self.bold, self.title_bold)):
            raise ValueError("Invalid theme flag")
        for family in (self.family, self.title_family):
            if (
                not isinstance(family, str)
                or len(family) > 100
                or not family.isprintable()
                or family.strip() != family
            ):
                raise ValueError("Invalid theme font family")
        for color in (
            self.background,
            self.text,
            self.title,
            self.title if self.number == "" else self.number,
            self.divider_color,
            self.band_color,
            self.overlay_color,
        ):
            if not isinstance(color, str) or not _COLOR.fullmatch(color):
                raise ValueError("Invalid theme color")
        if self.image != "" and not is_asset(self.image):
            raise ValueError("Invalid theme image")
        _pixels(self.size, 60, 160)
        _pixels(self.title_size, 40, 120)
        _pixels(self.gap, 0, 120)
        _pixels(self.divider, 0, 12)
        for field, low, high in (
            ("margin_x", 0.02, 0.18),
            ("margin_y", 0.02, 0.18),
            ("split", 0.2, 0.45),
            ("zoom", 0.1, 10),
            ("offset_x", -1, 1),
            ("offset_y", -1, 1),
            ("blur", 0, 1),
            ("overlay_opacity", 0, 1),
        ):
            value = getattr(self, field)
            if type(value) not in (int, float) or not low <= value <= high:
                raise ValueError(f"Invalid theme {field}")
            # QML and JSON can supply whole numbers for continuous controls.
            if type(value) is int:
                object.__setattr__(self, field, float(value))


def _fixed_theme(background: str, text: str, accent: str) -> Theme:
    return Theme(background, text, accent, "leading", vertical="fixed", divider=3, divider_color=accent)


THEMES = {
    "reading": _fixed_theme("#FAFBFD", "#202732", "#305D96"),
    "night": _fixed_theme("#191E26", "#F5F7FC", "#A6CDFF"),
    "blue": Theme("#143E68", "#FFFFFF", "#FFE8B6", "footer", serif=True, texture="waves", alignment="center"),
    "paper": Theme(
        "#FAF1DC", "#3C281E", "#704069", "footer", serif=True, texture="vellum", alignment="center"
    ),
    "graphite": Theme("#222D38", "#FCFCFD", "#C8D7E7", "center", alignment="center"),
    "margin": Theme("#FAF6EB", "#302B25", "#FFFFFF", "side", serif=True, number="#655341"),
}

_WAVES = b"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 960 540" preserveAspectRatio="none">
  <defs>
    <linearGradient id="sky" x2="1" y2="1">
      <stop stop-color="#205681"/><stop offset="1" stop-color="#102F57"/>
    </linearGradient>
  </defs>
  <path fill="url(#sky)" d="M0 0H960V540H0Z"/>
  <path fill="#8BCCFF" opacity=".1" d="M0 116C295 -50 649 150 960 23V0H0Z"/>
  <path fill="#071D45" opacity=".23" d="M0 387C361 602 630 322 960 454V540H0Z"/>
  <path fill="#65B4EB" opacity=".13" d="M0 503C329 333 655 586 960 429V540H0Z"/>
  <path fill="#91D9FF" opacity=".08" d="M0 462C344 623 605 359 960 510V540H0Z"/>
</svg>"""


def _overlay(painter: QPainter, frame: QRectF, theme: Theme) -> None:
    tint = QColor(theme.overlay_color)
    tint.setAlphaF(theme.overlay_opacity)
    painter.fillRect(frame, tint)


def _framed(theme: Theme, photo: QImage, size: QSize) -> QImage:
    w, h = size.width(), size.height()
    fit = min if theme.fit == "contain" else max
    scale = fit(w / photo.width(), h / photo.height()) * theme.zoom
    # As in software compositions, soften by averaging pixels into a smaller frame.
    # Calculate the crop at full resolution so rounding cannot change the framing.
    reduction = 1 + 32 * theme.blur * min(w / 1920, h / 1080)
    rw, rh = max(1, round(w / reduction)), max(1, round(h / reduction))
    width, height = photo.width() * scale * rw / w, photo.height() * scale * rh / h
    left = (rw - width) / 2 + theme.offset_x * rw
    top = (rh - height) / 2 + theme.offset_y * rh
    # Clip before painting. A zoomed panorama can far exceed the raster engine's coordinate range.
    target = QRectF(left, top, width, height).intersected(QRectF(0, 0, rw, rh))
    picture = QImage(rw, rh, QImage.Format.Format_RGB32)
    if picture.isNull():
        raise OSError("Cannot allocate theme background")
    picture.fill(QColor(theme.background))
    if not target.isEmpty():
        # Bilinear painting alone aliases fine detail when shrinking a photo.
        if width < photo.width() and height < photo.height():
            photo = photo.scaled(max(1, round(width)), max(1, round(height)), mode=_SMOOTH)
            if photo.isNull():
                raise OSError("Cannot scale theme image")
        sx, sy = photo.width() / width, photo.height() / height
        source = QRectF(
            (target.x() - left) * sx, (target.y() - top) * sy, target.width() * sx, target.height() * sy
        )
        with QPainter(picture) as painter:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawImage(target, photo, source)
    return picture


def prepare_background(
    theme: Theme, assets: Path | None, size: QSize, photo: QImage | None = None
) -> QImage | None:
    """Decode and filter a managed image once on the document worker."""
    if not theme.image:
        return None
    if assets is None:
        raise ValueError("Missing theme image directory")
    frame_size(size.width(), size.height())
    picture = _framed(theme, photo if photo is not None else load_image(assets, theme.image), size)
    if theme.overlay_opacity:
        with QPainter(picture) as painter:
            _overlay(painter, QRectF(picture.rect()), theme)
    if picture.size() != size:
        picture = picture.scaled(size, mode=_SMOOTH)
        if picture.isNull():
            raise OSError("Cannot filter theme background")
    return picture


def background(
    painter: QPainter, frame: QRectF, theme: Theme, rtl: bool, picture: QImage | None = None
) -> None:
    if picture is not None:
        painter.drawImage(frame, picture)
    elif theme.texture == "waves":
        QSvgRenderer(_WAVES).render(painter, frame)
    elif theme.texture == "vellum":
        wash = QRadialGradient(frame.center(), frame.width() * 0.72)
        wash.setColorAt(0.28, QColor(theme.background))
        wash.setColorAt(1, QColor("#EBD6B3"))
        painter.fillRect(frame, wash)
    else:
        painter.fillRect(frame, QColor(theme.background))
    if picture is None and theme.overlay_opacity:
        _overlay(painter, frame, theme)
    if theme.placement in ("side", "end"):
        width = frame.width() * theme.split
        left = frame.right() - width if theme.band_on_right(rtl) else frame.left()
        painter.fillRect(QRectF(left, frame.top(), width, frame.height()), QColor(theme.band_color))
