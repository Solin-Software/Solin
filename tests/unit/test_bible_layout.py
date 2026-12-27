"""Projection pagination, worker lifetime and the actual drawing boundary."""

from concurrent.futures import CancelledError, ThreadPoolExecutor
from dataclasses import replace

import pytest
from PySide6.QtCore import QSize
from PySide6.QtGui import QFontMetricsF, QGuiApplication, QImage

from solin.core.media.pages import ImagePages
from solin.features.bible.epub_text import Verse
from solin.features.bible.projection.layout import Style, paginate
from solin.features.bible.projection.render import Canvas, Run
from solin.features.bible.projection.themes import THEMES

_STYLE = Style("reading", "", 100, False)
_SHORT = (Verse(7, ("A short passage.",)),)


@pytest.fixture(scope="module", autouse=True)
def application():
    return QGuiApplication.instance() or QGuiApplication([])


@pytest.fixture
def painted(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Run, ...]]:
    """Observe text sent to the rasterizer without font-specific screenshot comparisons."""
    calls: list[tuple[Run, ...]] = []
    render = Canvas.render

    def record(canvas: Canvas, runs: tuple[Run, ...]) -> QImage:
        calls.append(runs)
        return render(canvas, runs)

    monkeypatch.setattr(Canvas, "render", record)
    return calls


@pytest.mark.parametrize("theme", ["reading", "night", "blue", "paper", "graphite", "margin"])
def test_each_theme_paints_text_and_reference_on_demand(theme, painted):
    size = QSize(800, 450)
    style = replace(_STYLE, theme=theme)
    pages: ImagePages = paginate(_SHORT, "Book 1:7", style, size, lambda: False)
    size.transpose()
    assert pages.count == 1 and pages.title(0) == "Book 1:7"
    assert not painted
    image = pages.render(0)
    assert image.size() == QSize(800, 450)
    rgb = image.convertToFormat(QImage.Format.Format_RGB888)
    pixels = bytes(rgb.constBits())
    palette = THEMES[theme]
    for color in (palette.text, palette.title):
        assert bytes.fromhex(color[1:]) in pixels


def test_whole_verses_move_together_and_paragraphs_and_gaps_survive(painted):
    verses = tuple(Verse(n, (f"Start {n}", f"End {n}")) for n in (2, 3, 4, 8, 9, 10))
    verses += (Verse(11, (), "——"),)
    doc = paginate(verses, "Book 1:2–4, 8–11", _STYLE, QSize(640, 360), lambda: False)
    assert 1 < doc.count < len(verses)
    for i in range(doc.count):
        doc.render(i)
    pages = [{r.text: r.baseline for r in page} for page in painted]
    for verse in verses[:-1]:
        start, end = verse.paragraphs
        matches = [page for page in pages if start in page]
        assert len(matches) == 1 and matches[0][start] < matches[0][end]
    assert any("…" in r.text and "8" in r.text for page in painted for r in page)
    assert any(r.text == "——" for r in painted[-1])


def test_a_long_verse_does_not_leave_a_single_short_line_on_a_continuation(painted):
    for count in range(5, 13):
        lines = tuple(f"Line {i}" for i in range(count))
        doc = paginate((Verse(1, lines),), "Book", _STYLE, QSize(640, 360), lambda: False)
        painted.clear()
        for index in range(doc.count):
            doc.render(index)
        pages = [[r.text for r in runs if r.text.startswith("Line")] for runs in painted]
        assert [line for page in pages for line in page] == list(lines)
        assert all(len(page) > 1 for page in pages)


def test_continuations_keep_all_unicode_text_and_the_original_anchor(painted):
    # Surrogate pairs, combining marks and words much wider than the projection.
    text = "First word. " * 40 + "A𝄞e\u0301界" * 150
    verses = (Verse(15, (text,)), Verse(16, ("Next",)))
    reference = "Book 10:15–16"
    style = Style("night", "Unavailable typeface", 150, True)
    doc = paginate(verses, reference, style, QSize(640, 360), lambda: False)
    assert doc.count > 2
    for index in range(doc.count):
        assert doc.first_verse(index) == (16 if index == doc.count - 1 else 15)
        assert reference in doc.title(index) and f"{index + 1}/{doc.count}" in doc.title(index)
        doc.render(index)
    parts = [r.text for page in painted[:-1] for r in page if r.text not in ("15", reference)]
    assert "".join(parts) == text
    assert any(r.text == "Next" for r in painted[-1])


def test_long_page_titles_remain_distinct_after_media_name_truncation():
    reference = "Book 119:" + ", ".join(str(i) for i in range(1, 177, 2))
    verses = (Verse(1, ("First",)), Verse(3, ("Next",)))
    doc = paginate(verses, reference, replace(_STYLE, separate=True), QSize(640, 360), lambda: False)
    assert all(reference in doc.title(i) for i in range(doc.count))
    assert doc.title(0)[:255] != doc.title(1)[:255]


def test_separate_controls_short_verses_and_invalid_indexes_never_wrap():
    verses = _SHORT + (Verse(8, ("Next.",)),)
    size = QSize(640, 360)
    assert paginate(verses, "Book", _STYLE, size, lambda: False).count == 1
    doc = paginate(verses, "Book", replace(_STYLE, separate=True), size, lambda: False)
    assert [doc.first_verse(i) for i in range(doc.count)] == [7, 8]
    for read in (doc.first_verse, doc.title, doc.render):
        for index in (-1, doc.count):
            with pytest.raises(IndexError):
                read(index)


@pytest.mark.parametrize("size", [QSize(360, 640), QSize(800, 600), QSize(960, 360)])
def test_rtl_margin_and_long_reference_stay_in_their_columns(size, painted):
    reference = "מזמור 119:" + ", ".join(str(i) for i in range(1, 177, 2))
    verses = (Verse(1, ("שלום 123 עולם",)),)
    style = Style("margin", "", 150, False)
    doc = paginate(verses, reference, style, size, lambda: False)
    assert doc.title(0) == reference
    image = doc.render(0)
    assert image.size() == size
    assert image.pixelColor(0, 0).lightness() > image.pixelColor(size.width() - 1, 0).lightness()
    canvas = Canvas(size.width(), size.height(), THEMES["margin"], True)
    for run in painted[0]:
        metrics = QFontMetricsF(run.face.font())
        left = run.left
        right = left + metrics.horizontalAdvance(run.text.rstrip())
        assert 0 <= left < right <= canvas.frame.width()
        assert 0 < run.baseline < canvas.frame.height()
        for x in (left, right):
            background = image.pixelColor(int(x * canvas.zoom), 0)
            assert (background.lightness() < 128) == (run.face.color == canvas.theme.title)


def test_worker_document_survives_its_creator_and_renders_independently():
    verses = (Verse(1, ("Continuous text. " * 40,)),)
    style = Style("blue", "", 100, False)
    with ThreadPoolExecutor(1) as worker:
        doc = worker.submit(paginate, verses, "Book", style, QSize(640, 360), lambda: False).result()
    assert doc.count > 1
    with ThreadPoolExecutor(4) as workers:
        images = list(workers.map(doc.render, [0, 1, 0, 1]))
    assert images[0] == images[2] and images[1] == images[3]
    original = images[2].copy()
    images[0].fill(0)
    assert images[0] != images[2] == original


def test_worker_rendering_is_independent_of_page_order():
    verses = (Verse(1, ("The first line.", "Another line.")), Verse(3, ("The third verse.",)))
    doc = paginate(verses, "John 3", Style("paper", "", 100, True), QSize(1920, 1080), lambda: False)
    with ThreadPoolExecutor(1) as forward, ThreadPoolExecutor(1) as backward:
        first, second = forward.map(doc.render, (0, 1))
        other_second, other_first = backward.map(doc.render, (1, 0))
    assert first != second
    assert first == other_first and second == other_second


def test_scale_changes_capacity_but_resolution_alone_does_not():
    verses = tuple(Verse(n, ("Sample " * 16,)) for n in range(1, 20))

    def anchors(scale: int, width: int):
        doc = paginate(
            verses, "Book", replace(_STYLE, scale=scale), QSize(width, width * 9 // 16), lambda: False
        )
        return [doc.first_verse(i) for i in range(doc.count)]

    assert anchors(100, 640) == anchors(100, 1920)
    assert len(anchors(75, 640)) < len(anchors(150, 640))


@pytest.mark.parametrize("after", [0, 25])
def test_cancel_before_start_or_inside_a_single_long_paragraph(after):
    def cancelled() -> bool:
        nonlocal after
        after -= 1
        return after < 0

    with pytest.raises(CancelledError):
        paginate((Verse(1, ("Text " * 1000,)),), "Book", _STYLE, QSize(640, 360), cancelled)


@pytest.mark.parametrize(
    ("verses", "style", "size"),
    [
        ((), _STYLE, QSize(640, 360)),
        (_SHORT, replace(_STYLE, scale=0), QSize(640, 360)),
        (_SHORT, replace(_STYLE, theme="unknown"), QSize(640, 360)),
        (_SHORT, _STYLE, QSize(0, 360)),
        (_SHORT, _STYLE, QSize(100_000, 100_000)),
    ],
)
def test_invalid_input_is_rejected_before_render(verses, style, size):
    with pytest.raises(ValueError):
        paginate(verses, "Book", style, size, lambda: False)
