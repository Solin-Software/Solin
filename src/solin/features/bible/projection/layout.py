"""Measure a passage once on a worker. No font engines or painters cross threads."""

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from unicodedata import bidirectional

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QFont, QFontMetricsF, QImage, QTextLayout, QTextOption

from solin.core.jw.archive import check
from solin.core.media.frame_channel import frame_size

from ..epub_text import Verse
from .render import Canvas, Face, Run
from .themes import SIDEBAR, THEMES


@dataclass(frozen=True, slots=True)
class Style:
    theme: str
    family: str
    scale: int
    separate: bool


@dataclass(frozen=True, slots=True)
class _Page:
    first: int
    runs: tuple[Run, ...]


@dataclass(frozen=True, slots=True)
class Document:
    """Immutable ImagePages with a verse anchor even on continuation pages."""

    _reference: str
    _canvas: Canvas
    _pages: tuple[_Page, ...]

    @property
    def count(self) -> int:
        return len(self._pages)

    def _page(self, index: int) -> _Page:
        if not 0 <= index < self.count:
            raise IndexError(index)
        return self._pages[index]

    def title(self, index: int) -> str:
        self._page(index)
        # A media name can truncate a long reference. Keep the page identifier visible.
        return self._reference if self.count == 1 else f"{index + 1}/{self.count} · {self._reference}"

    def first_verse(self, index: int) -> int:
        return self._page(index).first

    def render(self, index: int) -> QImage:
        return self._canvas.render(self._page(index).runs)


@dataclass(frozen=True, slots=True)
class _Line:
    text: str
    width: float
    height: float
    ascent: float
    rtl: bool


def _rtl(text: str, fallback: bool = False) -> bool:
    for char in text:
        direction = bidirectional(char)
        if direction in ("L", "R", "AL"):
            return direction != "L"
    return fallback


def _wrap(
    text: str,
    font: QFont,
    width: float,
    rtl: bool,
    cancelled: Callable[[], bool],
    mode: QTextOption.WrapMode = QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere,
) -> Iterator[_Line]:
    check(cancelled)
    option = QTextOption()
    option.setTextDirection(Qt.LayoutDirection.RightToLeft if rtl else Qt.LayoutDirection.LeftToRight)
    option.setWrapMode(mode)
    layout = QTextLayout(text, font)
    layout.setTextOption(option)
    # QTextLine offsets count UTF-16 code units, including both halves of supplementary characters.
    encoded = text.encode("utf-16-le")
    layout.beginLayout()
    try:
        while (line := layout.createLine()).isValid():
            check(cancelled)
            line.setLineWidth(width)
            start = line.textStart() * 2
            part = encoded[start : start + line.textLength() * 2].decode("utf-16-le")
            yield _Line(part, line.horizontalAdvance(), line.height(), line.ascent(), rtl)
    finally:
        layout.endLayout()


def _paragraph(text: str, font: QFont, width: float, rtl: bool, cancelled: Callable[[], bool]) -> list[_Line]:
    rtl = _rtl(text, rtl)
    lines = list(_wrap(text, font, width, rtl, cancelled))
    # A short final line draws attention away from the passage. Try a narrower measure
    # only for short paragraphs, without adding lines or splitting any more words.
    if 2 <= len(lines) <= 5 and lines[-1].width < width * 0.55:
        target = sum(line.width for line in lines) / len(lines) + font.pixelSize() * 1.8
        if target < width:
            balanced = list(_wrap(text, font, target, rtl, cancelled, QTextOption.WrapMode.WordWrap))
            if len(balanced) == len(lines) and all(line.width <= width for line in balanced):
                return balanced
    return lines


def _heading(
    reference: str, canvas: Canvas, box: QRectF, families: tuple[str, ...], cancelled: Callable[[], bool]
) -> tuple[Face, list[_Line]]:
    rtl = _rtl(reference, canvas.rtl)
    for pixels in (76, 64, 52, 42, 34):
        face = Face(families, pixels, canvas.theme.title, QFont.Weight.DemiBold)
        font = face.font()
        lines: list[_Line] = []
        height = 0.0
        mode = (
            QTextOption.WrapMode.WordWrap
            if pixels > 34
            else QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere
        )
        for line in _wrap(reference, font, box.width(), rtl, cancelled, mode):
            height += line.height
            if height > box.height() or line.width > box.width():
                break
            lines.append(line)
        else:
            return face, lines
    # Keep the full reference in the page metadata even for hundreds of disjoint ranges.
    short = QFontMetricsF(font).elidedText(reference, Qt.TextElideMode.ElideMiddle, box.width())
    return face, list(_wrap(short, font, box.width(), rtl, cancelled))


@dataclass(frozen=True, slots=True)
class _Row:
    number: int
    label: str
    line: _Line
    gap: float


def _sheets(
    verses: tuple[Verse, ...],
    labels: list[str],
    font: QFont,
    box: QRectF,
    separate: bool,
    rtl: bool,
    cancelled: Callable[[], bool],
) -> Iterator[tuple[list[_Row], float]]:
    rows: list[_Row] = []
    used = 0.0
    for verse, label in zip(verses, labels, strict=True):
        check(cancelled)
        paragraphs = [p for p in verse.paragraphs if p.strip()] or [verse.editorial or "…"]
        block: list[_Row] = []
        for paragraph in paragraphs:
            gap = font.pixelSize() * (0.20 if block else 0.34)
            for line in _paragraph(paragraph, font, box.width(), rtl, cancelled):
                block.append(_Row(verse.number, "" if block else label, line, gap))
                gap = font.pixelSize() * 0.06
        # Move the whole verse first. Only an oversized verse needs line-level breaks.
        if rows and (separate or used + sum(r.gap + r.line.height for r in block) > box.height()):
            yield rows, used
            rows, used = [], 0.0
        for index, row in enumerate(block):
            check(cancelled)
            if row.line.height > box.height() or row.line.width > box.width() + 1:
                raise ValueError("Text exceeds the projection area")
            if rows and used + row.gap + row.line.height > box.height():
                # Keep a lone final line with its predecessor when both pages can hold a pair.
                last = rows[-1]
                if (
                    index == len(block) - 1
                    and len(rows) >= 3
                    and last.line.height + row.gap + row.line.height <= box.height()
                ):
                    yield rows[:-1], used - last.gap - last.line.height
                    rows, used = [last], last.line.height
                else:
                    yield rows, used
                    rows, used = [], 0.0
            used += row.line.height + (row.gap if rows else 0)
            rows.append(row)
    if rows:
        yield rows, used


def _areas(canvas: Canvas) -> tuple[QRectF, QRectF]:
    w, h = canvas.frame.width(), canvas.frame.height()
    band = w * SIDEBAR if canvas.theme.placement == "side" else 0
    margin = (w - band) * 0.075
    area = QRectF(margin + (0 if canvas.rtl else band), h * 0.075, w - band - 2 * margin, h * 0.85)
    if band:
        x = (w - band if canvas.rtl else 0) + band * 0.08
        return area, QRectF(x, area.top(), band * 0.84, area.height())
    return area, QRectF(area.left(), area.top(), area.width(), h * 0.21)


class _Layout:
    """Worker-local measurements shared by every page of this passage."""

    def __init__(
        self, canvas: Canvas, style: Style, reference: str, labels: list[str], cancelled: Callable[[], bool]
    ):
        theme = canvas.theme
        self.placement = theme.placement
        self.area, self.heading = _areas(canvas)
        system = tuple(QFont().families())
        serif = ("Georgia", "Noto Serif", "DejaVu Serif") if theme.serif else ()
        families = ((style.family,) if style.family else ()) + serif + system
        # The base body size is 100 pixels at the canvas design resolution.
        self.body = Face(families, style.scale, theme.text)
        self.title, self.lines = _heading(reference, canvas, self.heading, system, cancelled)
        self.title_height = sum(line.height for line in self.lines)
        self.reserve = 0 if self.placement == "side" else self.title_height + 48
        self.marker = Face(
            system, round(style.scale * 0.56), theme.number or theme.title, QFont.Weight.DemiBold
        )
        self.metrics = QFontMetricsF(self.marker.font())
        self.spacing = style.scale * 0.25
        self.gutter = max(self.metrics.horizontalAdvance(label) for label in labels) + self.spacing
        self.box = self.area.adjusted(0, 0, -self.gutter, -self.reserve)
        if self.box.isEmpty():
            raise ValueError("No space for verse text")

    def _body_runs(self, rows: list[_Row], y: float) -> Iterator[Run]:
        for i, row in enumerate(rows):
            line = row.line
            y += row.gap if i else 0
            label = row.label or (str(row.number) if not i else "")
            indent = self.metrics.horizontalAdvance(label) + self.spacing if label else 0
            if self.placement in ("center", "footer"):
                left = self.area.center().x() - (line.width + indent) / 2
                if not line.rtl:
                    left += indent
            elif line.rtl:
                left = self.area.right() - self.gutter - line.width
            else:
                left = self.area.left() + self.gutter
            if label:
                x = left + line.width + self.spacing if line.rtl else left - indent
                yield Run(self.marker, label, x, y + line.ascent * 0.83, line.rtl)
            yield Run(self.body, line.text, left, y + line.ascent, line.rtl)
            y += line.height

    def _title_runs(self, y: float) -> Iterator[Run]:
        for line in self.lines:
            if self.placement in ("side", "center"):
                x = self.heading.center().x() - line.width / 2
            elif line.rtl != (self.placement == "footer"):
                x = self.heading.right() - line.width
            else:
                x = self.heading.left()
            yield Run(self.title, line.text, x, y + line.ascent, line.rtl)
            y += line.height

    def page(self, rows: list[_Row], used: float) -> _Page:
        top = self.area.center().y() - (used + self.reserve) / 2
        body_y = top + self.reserve
        title_y = top
        if self.placement == "side":
            title_y = self.heading.center().y() - self.title_height / 2
        elif self.placement == "footer":
            body_y = top
            title_y = top + used + self.reserve - self.title_height
        return _Page(rows[0].number, (*self._body_runs(rows, body_y), *self._title_runs(title_y)))


def paginate(
    verses: tuple[Verse, ...], reference: str, style: Style, size: QSize, cancelled: Callable[[], bool]
) -> Document:
    """Compose the selected verses in source order, preserving their original numbers."""
    check(cancelled)
    width, height = size.width(), size.height()
    frame_size(width, height)
    theme = THEMES.get(style.theme)
    if not verses or not reference.strip() or not theme or type(style.scale) is not int or style.scale <= 0:
        raise ValueError("Invalid projection passage or style")
    first = next((p for v in verses for p in v.paragraphs if p.strip()), "")
    canvas = Canvas(width, height, theme, _rtl(first, _rtl(reference)))
    if style.scale > canvas.frame.height():
        raise ValueError("Font exceeds the projection height")
    labels = [
        ("…\u2009" if i and v.number != verses[i - 1].number + 1 else "") + str(v.number)
        for i, v in enumerate(verses)
    ]
    layout = _Layout(canvas, style, reference, labels, cancelled)
    sheets = _sheets(verses, labels, layout.body.font(), layout.box, style.separate, canvas.rtl, cancelled)
    pages = tuple(layout.page(rows, used) for rows, used in sheets)
    check(cancelled)
    return Document(reference, canvas, pages)
