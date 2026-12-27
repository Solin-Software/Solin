"""Audience palettes, reference placement and resolution-independent artwork."""

from dataclasses import dataclass
from typing import Literal

from PySide6.QtCore import QRectF
from PySide6.QtGui import QColor, QPainter, QRadialGradient
from PySide6.QtSvg import QSvgRenderer

SIDEBAR = 0.30


@dataclass(frozen=True, slots=True)
class Theme:
    background: str
    text: str
    title: str
    placement: Literal["leading", "center", "footer", "side"]
    serif: bool = False
    texture: Literal["waves", "vellum"] | None = None
    number: str = ""


THEMES = {
    "reading": Theme("#FAFBFD", "#202732", "#305D96", "leading"),
    "night": Theme("#191E26", "#F5F7FC", "#A6CDFF", "leading"),
    "blue": Theme("#143E68", "#FFFFFF", "#FFE8B6", "footer", serif=True, texture="waves"),
    "paper": Theme("#FAF1DC", "#3C281E", "#704069", "footer", serif=True, texture="vellum"),
    "graphite": Theme("#222D38", "#FCFCFD", "#C8D7E7", "center"),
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


def background(painter: QPainter, frame: QRectF, theme: Theme, rtl: bool) -> None:
    painter.fillRect(frame, QColor(theme.background))
    if theme.texture == "waves":
        QSvgRenderer(_WAVES).render(painter, frame)
    elif theme.texture == "vellum":
        wash = QRadialGradient(frame.center(), frame.width() * 0.72)
        wash.setColorAt(0.28, QColor(theme.background))
        wash.setColorAt(1, QColor("#EBD6B3"))
        painter.fillRect(frame, wash)
    elif theme.placement == "side":
        width = frame.width() * SIDEBAR
        left = frame.width() - width if rtl else 0
        painter.fillRect(QRectF(left, 0, width, frame.height()), QColor("#2D3540"))
