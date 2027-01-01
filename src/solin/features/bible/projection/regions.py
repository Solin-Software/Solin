"""Design-space text regions and page-specific origins shared by both outputs."""

from dataclasses import dataclass
from math import ceil

from PySide6.QtCore import QRectF

from .themes import Theme


@dataclass(frozen=True, slots=True)
class Origins:
    title: float
    body: float
    divider: float  # Fraction of the frame width for columns, height for stacked text.


class Regions:
    def __init__(self, frame: QRectF, theme: Theme, rtl: bool, title_height: float):
        self.theme = theme
        self.frame = frame
        self.gap = max(theme.gap, theme.divider)
        w, h = frame.width(), frame.height()
        mx, my = w * theme.margin_x, h * theme.margin_y
        height = h - 2 * my
        if theme.placement in ("side", "end"):
            band = w * theme.split
            # Keep a usable title column even when the outer margin approaches the split.
            inset = band * theme.margin_x
            self.title = QRectF(inset, my, band - inset - self.gap / 2, height)
            start = band + self.gap / 2
            self.body = QRectF(start, my, w - start - mx, height)
            if rtl != (theme.placement == "end"):
                self.title.moveLeft(w - self.title.right())
                self.body.moveLeft(mx)
        else:
            # Leave room for fallback glyphs and QTextLine rounding. Longer headings
            # can wrap at a smaller size within the same single-line band.
            reserve = min(ceil(1.05 * title_height), h * 0.21)
            self.title = QRectF(mx, my, w - 2 * mx, reserve)
            self.body = QRectF(mx, my, w - 2 * mx, height - reserve - self.gap)
            if theme.placement == "footer":
                self.title.moveBottom(h - my)
            else:
                self.body.moveBottom(h - my)

    def origins(self, heading: float, used: float) -> Origins:
        title = self.title.top()
        body = self.body.top()
        if self.theme.vertical != "fixed":
            body += (self.body.height() - used) / 2
        if self.theme.placement in ("side", "end"):
            if self.theme.vertical == "group":
                title += (self.title.height() - heading) / 2
            if self.title.left() < self.body.left():
                boundary = self.title.right() + self.gap / 2
            else:
                boundary = self.title.left() - self.gap / 2
            return Origins(title, body, boundary / self.frame.width())

        footer = self.theme.placement == "footer"
        if self.theme.vertical == "group":
            top = (self.frame.height() - heading - self.gap - used) / 2
            if footer:
                body, title = top, top + used + self.gap
            else:
                title, body = top, top + heading + self.gap
            boundary = top + (used if footer else heading) + self.gap / 2
        else:
            boundary = (self.title.top() if footer else self.body.top()) - self.gap / 2
        return Origins(title, body, boundary / self.frame.height())
