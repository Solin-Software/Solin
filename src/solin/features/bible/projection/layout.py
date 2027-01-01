"""Measure passages on a worker. No font engines or painters cross threads."""

from collections.abc import Callable, Iterator
from dataclasses import KW_ONLY, dataclass, replace
from functools import cache, partial
from itertools import islice, pairwise
from pathlib import Path
from unicodedata import bidirectional

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QFont, QFontMetricsF, QImage, QTextLayout, QTextOption

from solin.core.jw.archive import check
from solin.core.media.frame_channel import frame_size

from ..epub_text import Verse
from ..selection import range_label
from .regions import Regions
from .render import Canvas, Face, Run
from .themes import THEMES, Theme, prepare_background


@dataclass(frozen=True, slots=True)
class Style:
    theme: str
    family: str
    scale: int
    separate: bool
    _: KW_ONLY
    reference: str = "selection"
    chapter: str = ""
    design: Theme | None = None
    assets: Path | None = None


@dataclass(frozen=True, slots=True)
class _Page:
    first: int
    runs: tuple[Run, ...]
    divider: float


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

    @property
    def rtl(self) -> bool:
        return self._canvas.rtl

    @property
    def vertical_margin(self) -> float:
        return self._canvas.theme.margin_y

    def divider_position(self, index: int) -> float:
        """Gap center in frame fractions, along x for columns and y otherwise."""
        return self._page(index).divider

    def render(self, index: int) -> QImage:
        page = self._page(index)
        return self._canvas.render(page.runs, page.divider)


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


_MIN_TITLE = 34


@dataclass(frozen=True, slots=True)
class _Heading:
    face: Face
    lines: tuple[_Line, ...]
    height: float


def _heading(
    reference: str, chapter: str, face: Face, box: QRectF, rtl: bool, cancelled: Callable[[], bool]
) -> _Heading:
    def fit(text: str, pixels: int) -> _Heading | None:
        candidate = replace(face, pixels=pixels)
        lines: list[_Line] = []
        height = 0.0
        mode = (
            QTextOption.WrapMode.WordWrap
            if pixels > _MIN_TITLE
            else QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere
        )
        for line in _wrap(text, candidate.font(), box.width(), _rtl(text, rtl), cancelled, mode):
            height += line.height
            if height > box.height() or line.width > box.width():
                return None
            lines.append(line)
        return _Heading(candidate, tuple(lines), height)

    for text in dict.fromkeys((reference, chapter)):
        full = fit(text, face.pixels)
        if full:
            return full
        reduced = _largest_fit(_MIN_TITLE, face.pixels - 1, partial(fit, text))
        if reduced:
            return reduced

    # Even the bare book name can exceed a very narrow band. Preserve the chapter suffix.
    minimum = replace(face, pixels=_MIN_TITLE)
    metrics = QFontMetricsF(minimum.font())
    text = metrics.elidedText(chapter, Qt.TextElideMode.ElideMiddle, box.width())
    short = fit(text, _MIN_TITLE)
    if short is None:
        raise ValueError("No space for the reference")
    return short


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


def _visible(rows: list[_Row]) -> str:
    # A continuation has no initial label. The verse number belongs to every row.
    first = last = rows[0].number
    ranges: list[str] = []
    for row in rows:
        if row.number == last:
            continue
        if row.number != last + 1:
            ranges.append(range_label(first, last))
            first = row.number
        last = row.number
    ranges.append(range_label(first, last))
    return ", ".join(ranges)


def _families(family: str, fallback: tuple[str, ...]) -> tuple[str, ...]:
    return (family, *fallback) if family else fallback


class _Body:
    """Worker-local measurements at one actual body size, including video fit probes."""

    def __init__(self, theme: Theme, area: QRectF, face: Face, system: tuple[str, ...], labels: list[str]):
        self.area = area
        self.alignment = theme.alignment
        self.face = face
        self.marker = Face(
            system, max(1, round(face.pixels * 0.56)), theme.number or theme.title, QFont.Weight.DemiBold
        )
        self.metrics = QFontMetricsF(self.marker.font())
        self.spacing = face.pixels * 0.25
        self.gutter = max(self.metrics.horizontalAdvance(label) for label in labels) + self.spacing
        self.box = area.adjusted(0, 0, -self.gutter, 0)

    def runs(self, rows: list[_Row], y: float) -> Iterator[Run]:
        for i, row in enumerate(rows):
            line = row.line
            y += row.gap if i else 0
            label = row.label or (str(row.number) if not i else "")
            indent = self.metrics.horizontalAdvance(label) + self.spacing if label else 0
            if self.alignment == "center":
                left = self.area.center().x() - (line.width + indent) / 2
                if not line.rtl:
                    left += indent
            elif self.alignment == "end":
                left = self.area.left() if line.rtl else self.area.right() - line.width
            elif line.rtl:
                left = self.area.right() - self.gutter - line.width
            else:
                left = self.area.left() + self.gutter
            if label:
                x = left + line.width + self.spacing if line.rtl else left - indent
                yield Run(self.marker, label, x, y + line.ascent * 0.83, line.rtl)
            yield Run(self.face, line.text, left, y + line.ascent, line.rtl)
            y += line.height


class _Layout:
    """Reserve space once, then resolve the audience reference after page breaks."""

    def __init__(
        self, canvas: Canvas, style: Style, reference: str, labels: list[str], cancelled: Callable[[], bool]
    ):
        self.canvas = canvas
        self.labels = labels
        self.cancelled = cancelled
        self.mode = style.reference
        self.chapter = style.chapter.strip() or reference.rsplit(":", 1)[0]
        self.reference = self.chapter if self.mode == "chapter" else reference
        self.headings: dict[str, _Heading] = {}

        theme = canvas.theme
        self.system = tuple(QFont().families())
        serif = ("Georgia", "Noto Serif", "DejaVu Serif") if theme.serif else ()
        self.body_face = Face(
            _families(style.family or theme.family, serif + self.system),
            max(1, round(theme.size * style.scale / 100)),
            theme.text,
            QFont.Weight.Bold if theme.bold else QFont.Weight.Normal,
        )
        self.title_face = Face(
            _families(theme.title_family, self.system),
            theme.title_size,
            theme.title,
            QFont.Weight.Bold if theme.title_bold else QFont.Weight.Normal,
        )
        # Shape one unwrapped line so fallback scripts contribute their real ascent
        # and descent. Include range punctuation independently of the selected pages.
        frame = canvas.frame
        sample = _wrap(
            f"{self.chapter}:1–2, 3",
            self.title_face.font(),
            frame.width(),
            _rtl(self.chapter, canvas.rtl),
            cancelled,
            QTextOption.WrapMode.NoWrap,
        )
        self.regions = Regions(frame, theme, canvas.rtl, max(line.height for line in sample))

    def body_at(self, pixels: int) -> _Body:
        face = replace(self.body_face, pixels=pixels)
        return _Body(self.canvas.theme, self.regions.body, face, self.system, self.labels)

    def _title_runs(self, heading: _Heading, y: float) -> Iterator[Run]:
        placement = self.canvas.theme.placement
        box = self.regions.title
        for line in heading.lines:
            if placement in ("side", "end", "center"):
                x = box.center().x() - line.width / 2
            elif line.rtl != (placement == "footer"):
                x = box.right() - line.width
            else:
                x = box.left()
            yield Run(heading.face, line.text, x, y + line.ascent, line.rtl)
            y += line.height

    def page(self, body: _Body, rows: list[_Row], used: float) -> _Page:
        text = f"{self.chapter}:{_visible(rows)}" if self.mode == "visible" else self.reference
        if text not in self.headings:
            self.headings[text] = _heading(
                text, self.chapter, self.title_face, self.regions.title, self.canvas.rtl, self.cancelled
            )
        heading = self.headings[text]
        origins = self.regions.origins(heading.height, used)
        runs = (*body.runs(rows, origins.body), *self._title_runs(heading, origins.title))
        return _Page(rows[0].number, runs, origins.divider)


def _prepare(
    verses: tuple[Verse, ...],
    reference: str,
    style: Style,
    size: QSize,
    cancelled: Callable[[], bool],
    photo: QImage | None = None,
) -> _Layout:
    check(cancelled)
    width, height = size.width(), size.height()
    frame_size(width, height)
    theme = style.design or THEMES.get(style.theme)
    if not verses or not reference.strip() or not theme or type(style.scale) is not int or style.scale <= 0:
        raise ValueError("Invalid projection passage or style")
    if style.reference not in ("selection", "visible", "chapter"):
        raise ValueError("Invalid reference format")
    first = next((p for v in verses for p in v.paragraphs if p.strip()), "")
    canvas = Canvas(width, height, theme, _rtl(first, _rtl(reference)))
    if theme.size * style.scale > 100 * canvas.frame.height():
        raise ValueError("Font exceeds the projection height")
    picture = prepare_background(theme, style.assets, size, photo)
    check(cancelled)
    if picture is not None:
        canvas = replace(canvas, picture=picture)
    labels = [
        ("…\u2009" if i and v.number != verses[i - 1].number + 1 else "") + str(v.number)
        for i, v in enumerate(verses)
    ]
    return _Layout(canvas, style, reference, labels, cancelled)


def paginate(
    verses: tuple[Verse, ...],
    reference: str,
    style: Style,
    size: QSize,
    cancelled: Callable[[], bool],
    *,
    photo: QImage | None = None,
) -> Document:
    """Compose the selected verses in source order, preserving their original numbers."""
    layout = _prepare(verses, reference, style, size, cancelled, photo)
    body = layout.body_at(layout.body_face.pixels)
    if body.box.isEmpty():
        raise ValueError("No space for verse text")
    sheets = _sheets(
        verses, layout.labels, body.face.font(), body.box, style.separate, layout.canvas.rtl, cancelled
    )
    pages = tuple(layout.page(body, rows, used) for rows, used in sheets)
    check(cancelled)
    return Document(reference, layout.canvas, pages)


@dataclass(slots=True)
class _Block:
    rows: list[_Row]
    height: float  # Excludes the gap before the first line.


def _video_block(
    verse: Verse, label: str, body: _Body, font: QFont, rtl: bool, cancelled: Callable[[], bool]
) -> _Block | None:
    if body.box.isEmpty():
        return None
    width, height = body.box.width(), body.box.height()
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
    body: _Body
    blocks: list[_Block | None]
    breaks: list[int]


def _video_plan(pixels: int, separate: bool, measure: Callable[[int], _VideoPlan]) -> _VideoPlan:
    requested = measure(pixels)
    # Limit uniform reduction to 5%. Only isolated verses may shrink further.
    floor = pixels - pixels // 20
    if separate or len(requested.breaks) == 2 or floor >= pixels:
        return requested

    compact = measure(floor)
    if len(compact.breaks) >= len(requested.breaks):
        return requested

    def same_count(size: int) -> _VideoPlan | None:
        candidate = measure(size)
        return candidate if len(candidate.breaks) <= len(compact.breaks) else None

    return _largest_fit(floor + 1, pixels - 1, same_count) or compact


def paginate_video(
    verses: tuple[Verse, ...], reference: str, style: Style, size: QSize, cancelled: Callable[[], bool]
) -> Document:
    """Compose whole verses only. Every page starts at an audio marker."""
    layout = _prepare(verses, reference, style, size, cancelled)
    body_at = cache(layout.body_at)
    rtl = layout.canvas.rtl

    def measure(pixels: int) -> _VideoPlan:
        body = body_at(pixels)
        font = body.face.font()
        blocks = [
            _video_block(verse, label, body, font, rtl, cancelled)
            for verse, label in zip(verses, layout.labels, strict=True)
        ]
        breaks = (
            list(range(len(blocks) + 1))
            if style.separate
            else _video_breaks(blocks, body.box.height(), cancelled)
        )
        return _VideoPlan(body, blocks, breaks)

    plan = _video_plan(layout.body_face.pixels, style.separate, measure)

    def fit_verse(index: int) -> _Page:
        def probe(pixels: int) -> tuple[_Body, _Block] | None:
            body = body_at(pixels)
            block = _video_block(verses[index], layout.labels[index], body, body.face.font(), rtl, cancelled)
            return (body, block) if block else None

        fit = _largest_fit(1, plan.body.face.pixels - 1, probe)
        if fit is None:
            raise ValueError(f"Verse {verses[index].number} exceeds the video area even at one pixel")
        body, block = fit
        return layout.page(body, block.rows, block.height)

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
        pages.append(layout.page(plan.body, rows, used))
    check(cancelled)
    return Document(reference, layout.canvas, tuple(pages))
