"""Measure passages on a worker. No font engines or painters cross threads."""

from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from functools import cache
from itertools import islice, pairwise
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


def _paragraph(
    text: str, font: QFont, width: float, rtl: bool, cancelled: Callable[[], bool]
) -> Iterator[_Line]:
    rtl = _rtl(text, rtl)
    wrapped = _wrap(text, font, width, rtl, cancelled)
    # Only short paragraphs can be rebalanced. Stream the rest so a failed
    # video fit can stop without shaping every remaining line.
    lines = list(islice(wrapped, 6))
    # A short final line draws attention away from the passage. Try a narrower measure
    # only for short paragraphs, without adding lines or splitting any more words.
    if 2 <= len(lines) <= 5 and lines[-1].width < width * 0.55:
        target = sum(line.width for line in lines) / len(lines) + font.pixelSize() * 1.8
        if target < width:
            balanced = list(_wrap(text, font, target, rtl, cancelled, QTextOption.WrapMode.WordWrap))
            if len(balanced) == len(lines) and all(line.width <= width for line in balanced):
                lines = balanced
    yield from lines
    yield from wrapped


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


def _verse_rows(
    verse: Verse, label: str, font: QFont, width: float, rtl: bool, cancelled: Callable[[], bool]
) -> Iterator[_Row]:
    check(cancelled)
    paragraphs = [p for p in verse.paragraphs if p.strip()] or [verse.editorial or "…"]
    for paragraph in paragraphs:
        gap = font.pixelSize() * (0.34 if label else 0.20)
        for line in _paragraph(paragraph, font, width, rtl, cancelled):
            yield _Row(verse.number, label, line, gap)
            label = ""
            gap = font.pixelSize() * 0.06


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
        block = list(_verse_rows(verse, label, font, box.width(), rtl, cancelled))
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
            system, max(1, round(style.scale * 0.56)), theme.number or theme.title, QFont.Weight.DemiBold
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


def _prepare(
    verses: tuple[Verse, ...], reference: str, style: Style, size: QSize, cancelled: Callable[[], bool]
) -> tuple[Canvas, list[str]]:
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
    return canvas, labels


def paginate(
    verses: tuple[Verse, ...], reference: str, style: Style, size: QSize, cancelled: Callable[[], bool]
) -> Document:
    """Compose the selected verses in source order, preserving their original numbers."""
    canvas, labels = _prepare(verses, reference, style, size, cancelled)
    layout = _Layout(canvas, style, reference, labels, cancelled)
    sheets = _sheets(verses, labels, layout.body.font(), layout.box, style.separate, canvas.rtl, cancelled)
    pages = tuple(layout.page(rows, used) for rows, used in sheets)
    check(cancelled)
    return Document(reference, canvas, pages)


@dataclass(slots=True)
class _Block:
    rows: list[_Row]
    height: float  # Excludes the gap before the first line.


def _video_block(
    verse: Verse, label: str, layout: _Layout, font: QFont, rtl: bool, cancelled: Callable[[], bool]
) -> _Block | None:
    width, height = layout.box.width(), layout.box.height()
    rows: list[_Row] = []
    used = 0.0
    for row in _verse_rows(verse, label, font, width, rtl, cancelled):
        used += row.line.height + (row.gap if rows else 0)
        if used > height or row.line.width > width + 1:
            return None
        rows.append(row)
    return _Block(rows, used)


def _video_breaks(blocks: list[_Block | None], height: float, cancelled: Callable[[], bool]) -> list[int]:
    """For each suffix, minimize page count first and squared unused space second."""
    n = len(blocks)
    costs = [(0, 0.0)] * (n + 1)
    ends = list(range(1, n + 1))
    for start in reversed(range(n)):
        check(cancelled)
        if blocks[start] is None:
            # An oversized verse always occupies one isolated page at a local size.
            count, waste = costs[start + 1]
            costs[start] = (count + 1, waste)
            continue
        used = 0.0
        for i in range(start, n):
            block = blocks[i]
            if block is None:
                break
            used += block.height + (block.rows[0].gap if i > start else 0)
            if used > height:
                break
            count, waste = costs[i + 1]
            cost = (count + 1, waste + (height - used) ** 2)
            if i == start or cost < costs[start]:
                costs[start], ends[start] = cost, i + 1
    breaks = [0]
    while breaks[-1] < n:
        breaks.append(ends[breaks[-1]])
    return breaks


def _largest_fit[T](low: int, high: int, probe: Callable[[int], T | None]) -> T | None:
    """Search integral font sizes, retaining only an actually measured fit."""
    best = None
    while low <= high:
        mid = (low + high) // 2
        candidate = probe(mid)
        if candidate is None:
            high = mid - 1
        else:
            best = candidate
            low = mid + 1
    return best


@dataclass(slots=True)
class _VideoPlan:
    layout: _Layout
    blocks: list[_Block | None]
    breaks: list[int]


def _video_plan(style: Style, measure: Callable[[int], _VideoPlan]) -> _VideoPlan:
    requested = measure(style.scale)
    # Limit uniform reduction to 5%. Only isolated verses may shrink further.
    floor = style.scale - style.scale // 20
    if style.separate or len(requested.breaks) == 2 or floor >= style.scale:
        return requested

    compact = measure(floor)
    if len(compact.breaks) >= len(requested.breaks):
        return requested

    def same_count(scale: int) -> _VideoPlan | None:
        candidate = measure(scale)
        return candidate if len(candidate.breaks) <= len(compact.breaks) else None

    return _largest_fit(floor + 1, style.scale - 1, same_count) or compact


def paginate_video(
    verses: tuple[Verse, ...], reference: str, style: Style, size: QSize, cancelled: Callable[[], bool]
) -> Document:
    """Compose whole verses only. Every page starts at an audio marker."""
    canvas, labels = _prepare(verses, reference, style, size, cancelled)

    @cache
    def layout_at(scale: int) -> _Layout:
        return _Layout(canvas, replace(style, scale=scale), reference, labels, cancelled)

    def measure(scale: int) -> _VideoPlan:
        layout = layout_at(scale)
        font = layout.body.font()
        blocks = [
            _video_block(verse, label, layout, font, canvas.rtl, cancelled)
            for verse, label in zip(verses, labels, strict=True)
        ]
        breaks = (
            list(range(len(blocks) + 1))
            if style.separate
            else _video_breaks(blocks, layout.box.height(), cancelled)
        )
        return _VideoPlan(layout, blocks, breaks)

    plan = _video_plan(style, measure)

    def fit_verse(index: int) -> _Page:
        def probe(scale: int) -> tuple[_Layout, _Block] | None:
            layout = layout_at(scale)
            block = _video_block(
                verses[index], labels[index], layout, layout.body.font(), canvas.rtl, cancelled
            )
            return (layout, block) if block else None

        fit = _largest_fit(1, plan.layout.body.pixels - 1, probe)
        if fit is None:
            raise ValueError(f"Verse {verses[index].number} exceeds the video area even at one pixel")
        layout, block = fit
        return layout.page(block.rows, block.height)

    pages: list[_Page] = []
    for start, end in pairwise(plan.breaks):
        check(cancelled)
        if plan.blocks[start] is None:
            pages.append(fit_verse(start))
            continue
        rows: list[_Row] = []
        used = 0.0
        for block in plan.blocks[start:end]:
            assert block is not None  # Breaks isolate every oversized verse.
            used += block.height + (block.rows[0].gap if rows else 0)
            rows.extend(block.rows)
        pages.append(plan.layout.page(rows, used))
    check(cancelled)
    return Document(reference, canvas, tuple(pages))
