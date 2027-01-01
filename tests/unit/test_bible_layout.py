"""Projection pagination, worker lifetime and the actual drawing boundary."""

from concurrent.futures import CancelledError, ThreadPoolExecutor
from dataclasses import replace
from unittest.mock import patch

import pytest
from PySide6.QtCore import QSize
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QGuiApplication, QImage

from solin.core.media.managed_images import digest
from solin.core.media.pages import ImagePages
from solin.features.bible.epub_text import Verse
from solin.features.bible.projection import layout
from solin.features.bible.projection.layout import Style, paginate, paginate_video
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

    def record(canvas: Canvas, runs: tuple[Run, ...], divider: float) -> QImage:
        calls.append(runs)
        return render(canvas, runs, divider)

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


@pytest.mark.parametrize("compose", [paginate, paginate_video])
def test_reading_and_night_share_fixed_heading_divider_and_first_line_positions(compose, painted):
    verses = (Verse(1, ("First",)), Verse(2, ("First", "Second", "Third")))
    reference = "Book 1:1–2"
    positions = set()
    for theme in ("reading", "night"):
        style = Style(theme, "", 100, True)
        doc = compose(verses, reference, style, QSize(1920, 1080), lambda: False)
        assert doc.count == 2
        for index in range(doc.count):
            image = doc.render(index)
            divider = doc.divider_position(index)
            y = int(divider * image.height())
            assert image.pixelColor(image.width() // 2, y) == QColor(THEMES[theme].title)
            anchors = {r.text: (r.left, r.baseline) for r in painted.pop()}
            positions.add((anchors[reference], divider, anchors["First"]))
    assert len(positions) == 1


@pytest.mark.parametrize("compose", [paginate, paginate_video])
def test_night_leaves_only_one_line_above_the_gap_even_with_font_fallback(compose, painted):
    theme = replace(THEMES["night"], title_family="Missing title family")
    style = replace(_STYLE, design=theme)
    doc = compose(_SHORT, "Book 1:7", style, QSize(612, 344), lambda: False)
    doc.render(0)
    title = next(r for r in painted.pop() if r.text == "Book 1:7")
    assert title.face.pixels == theme.title_size
    metrics = QFontMetricsF(title.face.font())
    gap_start = doc.divider_position(0) * 1080 - theme.gap / 2
    assert title.baseline < gap_start <= title.baseline + metrics.descent() + metrics.height() * 0.15


@pytest.mark.parametrize("chapter", ["מזמור 119", "भजन संहिता 119"])
def test_compact_title_font_reserves_space_for_taller_fallback_scripts(chapter, painted):
    theme = replace(THEMES["night"], title_size=40, title_family="Bahnschrift", margin_y=0.18, gap=120)
    style = replace(_STYLE, design=theme, chapter=chapter)
    doc = paginate(_SHORT, chapter, style, QSize(640, 360), lambda: False)
    doc.render(0)
    title = next(r for r in painted.pop() if r.text == chapter)
    assert title.face.pixels == theme.title_size
    assert title.baseline < doc.divider_position(0) * 1080


@pytest.mark.parametrize("compose", [paginate, paginate_video])
def test_page_references_use_real_ranges_without_changing_the_selection(compose, painted):
    chapter = "Book: Part 2"
    reference = f"{chapter}:1–4, 7"
    verses = tuple(Verse(n, ("Line",)) for n in (1, 3, 4, 7))
    style = replace(_STYLE, chapter=chapter, scale=75)
    for mode, label in (("selection", reference), ("visible", f"{chapter}:1, 3–4, 7"), ("chapter", chapter)):
        doc = compose(verses, reference, replace(style, reference=mode), QSize(640, 360), lambda: False)
        assert doc.count == 1 and doc.title(0) == reference
        doc.render(0)
        runs = painted.pop()
        assert any(r.text == label for r in runs)
        assert sum(r.text == "Line" for r in runs) == len(verses)


def test_visible_reference_includes_the_continuing_verse_and_preserves_breaks(painted):
    verses = (Verse(4, ("Line",) * 17), Verse(5, ("Next",)))
    reference = "Book 2:4–5"
    style = Style("night", "", 100, False, chapter="Book 2")
    size = QSize(640, 360)
    original = paginate(verses, reference, style, size, lambda: False)
    doc = paginate(verses, reference, replace(style, reference="visible"), size, lambda: False)
    assert doc.count == original.count > 2
    for index in range(doc.count):
        assert doc.first_verse(index) == original.first_verse(index)
        assert doc.divider_position(index) == original.divider_position(0)
        doc.render(index)
        page = painted.pop()
        texts = {r.text for r in page}
        label = "4–5" if {"Line", "Next"} <= texts else str(doc.first_verse(index))
        assert f"Book 2:{label}" in texts


def test_night_keeps_the_body_fixed_when_a_long_heading_shrinks_or_falls_back(painted):
    chapter = "Second Letter to the Thessalonians 3"
    theme = THEMES["night"]
    style = Style("night", "", 100, False, chapter=chapter)
    # A fixed verse list can already require the chapter fallback with a wide system font.
    font = QFont()
    font.setBold(theme.title_bold)
    font.setPixelSize(theme.title_size)
    metrics = QFontMetricsF(font)
    ranges = ", ".join(str(i) for i in range(1, 177, 2))
    medium = next(
        ranges[:end]
        for end, char in enumerate(ranges)
        if char == "," and metrics.horizontalAdvance(f"{chapter}:{ranges[:end]}") > 1920
    )
    positions = []
    for suffix, fallback in (("7", False), (medium, False), (ranges, True)):
        reference = f"{chapter}:{suffix}"
        doc = paginate(_SHORT, reference, style, QSize(1920, 1080), lambda: False)
        assert doc.title(0) == reference
        doc.render(0)
        runs = painted.pop()
        body = [r for r in runs if r.face.color == theme.text]
        assert "".join(r.text for r in body) == _SHORT[0].paragraphs[0]
        positions.append((body[0].baseline, body[0].face.pixels, doc.divider_position(0)))
        title = [r for r in runs if r.baseline < doc.divider_position(0) * 1080]
        assert "".join(r.text for r in title) == (chapter if fallback else reference)
        assert body[0].baseline > doc.divider_position(0) * 1080
        if suffix == medium:
            assert title[0].face.pixels < theme.title_size
    assert len(set(positions)) == 1


@pytest.mark.parametrize("placement", ["leading", "center", "footer"])
@pytest.mark.parametrize("vertical", ["fixed", "body", "group"])
def test_stacked_positions_and_guide_match_the_drawn_divider(placement, vertical, painted):
    theme = replace(
        THEMES["reading"],
        placement=placement,
        vertical=vertical,
        gap=80,
        divider=6,
        divider_color="#FF00FF",
        margin_x=0.13,
        margin_y=0.12,
    )
    style = Style("personal", "", 100, True, design=theme)
    verses = (Verse(1, ("First",)), Verse(2, ("First", "Next")))
    size = QSize(960, 540)
    doc = paginate(verses, "Book", style, size, lambda: False)
    hidden = paginate(verses, "Book", replace(style, design=replace(theme, divider=0)), size, lambda: False)
    for index in range(2):
        y = doc.divider_position(index)
        assert y == hidden.divider_position(index)
        image = doc.render(index)
        assert image.pixelColor(480, int(y * 540)) == QColor(theme.divider_color)
        assert image.pixelColor(80, int(y * 540)) == QColor(theme.background)
        for run in painted[-1]:
            above = (run.text == "Book") != (placement == "footer")
            assert (run.baseline < y * 1080) == above
    first, second = ({r.text: r.baseline for r in page} for page in painted)
    assert (first["Book"] == second["Book"]) == (vertical != "group")
    assert (first["First"] == second["First"]) == (vertical == "fixed")


@pytest.mark.parametrize("placement", ["side", "end"])
@pytest.mark.parametrize("rtl", [True, False])
def test_column_guide_and_text_follow_the_same_mirrored_split(placement, rtl, painted):
    theme = replace(
        THEMES["margin"],
        placement=placement,
        split=0.4,
        gap=120,
        divider=8,
        divider_color="#00FF00",
        alignment="end",
    )
    text = "שלום" if rtl else "Line"
    style = replace(_STYLE, design=theme)
    doc = paginate((Verse(9, (text,)),), "Book", style, QSize(1920, 1080), lambda: False)
    right = rtl != (placement == "end")
    assert doc.divider_position(0) == pytest.approx(0.6 if right else 0.4)
    x = doc.divider_position(0) * 1920
    image = doc.render(0)
    assert image.pixelColor(round(x), 540) == QColor(theme.divider_color)
    for run in painted.pop():
        end = run.left + QFontMetricsF(run.face.font()).horizontalAdvance(run.text)
        if (run.text == "Book") == right:
            assert run.left >= x + theme.gap / 2 - 1
        else:
            assert end <= x - theme.gap / 2 + 1


def test_widening_the_reference_column_reflows_the_passage_at_the_same_size(painted):
    text = "The path led along the river. " * 12
    counts = []
    for split in (0.2, 0.45):
        theme = replace(THEMES["margin"], split=split, margin_x=0.18, gap=120, vertical="body")
        style = replace(_STYLE, design=theme)
        doc = paginate((Verse(7, (text,)),), "Book", style, QSize(320, 180), lambda: False)
        counts.append(doc.count)
        painted.clear()
        for index in range(doc.count):
            assert doc.divider_position(index) == pytest.approx(split)
            doc.render(index)
        body = [r for page in painted for r in page if r.face.color == theme.text]
        assert "".join(r.text for r in body) == text
        assert {r.face.pixels for r in body} == {theme.size}
    assert counts[0] < counts[1]


@pytest.mark.parametrize("compose", [paginate, paginate_video])
@pytest.mark.parametrize("family", ["", "Override"])
def test_theme_typography_and_quick_overrides_are_independent(compose, family, painted):
    theme = replace(
        THEMES["night"],
        family="Body",
        title_family="Heading",
        size=120,
        title_size=55,
        bold=True,
        title_bold=False,
        alignment="end",
        margin_x=0.12,
    )
    style = Style("personal", family, 115, False, design=theme)
    doc = compose(_SHORT, "Book", style, QSize(640, 360), lambda: False)
    doc.render(0)
    runs = painted.pop()
    body = [r for r in runs if r.face.color == theme.text]
    assert "".join(r.text for r in body) == _SHORT[0].paragraphs[0]
    for line in body:
        assert line.face.families[0] == (family or theme.family)
        assert line.face.pixels == 138 and line.face.weight == QFont.Weight.Bold
        width = QFontMetricsF(line.face.font()).horizontalAdvance(line.text.rstrip())
        assert line.left + width == pytest.approx(1920 * (1 - theme.margin_x), abs=1)
    title = next(r.face for r in runs if r.text == "Book")
    assert title.families[0] == theme.title_family
    assert title.pixels == 55 and title.weight == QFont.Weight.Normal


@pytest.mark.parametrize("compose", [paginate, paginate_video])
def test_background_is_prepared_once_and_survives_file_removal(compose, tmp_path):
    source = tmp_path / "photo.png"
    photo = QImage(16, 16, QImage.Format.Format_RGB32)
    photo.fill(QColor("#FF0099"))
    assert photo.save(str(source))
    path = source.rename(tmp_path / f"{digest(source)}.png")
    theme = replace(THEMES["night"], image=path.name)
    style = Style("personal", "", 100, True, design=theme, assets=tmp_path)
    verses = (Verse(1, ("Line",) * 20), Verse(2, ("Other",)))
    size = QSize(640, 360)
    with patch.object(layout, "prepare_background", wraps=layout.prepare_background) as prepare:
        with ThreadPoolExecutor(1) as worker:
            doc = worker.submit(compose, verses, "Book", style, size, lambda: False).result()
        path.unlink()
        with ThreadPoolExecutor(2) as workers:
            first, last = workers.map(doc.render, (0, doc.count - 1))
        assert first != last
        assert first.pixelColor(0, 0) == last.pixelColor(0, 0) == photo.pixelColor(0, 0)
        prepare.assert_called_once()
    with pytest.raises(ValueError):
        compose(verses, "Book", style, size, lambda: False)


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
    for read in (doc.first_verse, doc.title, doc.divider_position, doc.render):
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


@pytest.mark.parametrize("compose", [paginate, paginate_video])
@pytest.mark.parametrize("after", [0, 25])
def test_cancel_before_start_or_inside_a_single_long_paragraph(compose, after):
    def cancelled() -> bool:
        nonlocal after
        after -= 1
        return after < 0

    with pytest.raises(CancelledError):
        compose((Verse(1, ("Text " * 1000,)),), "Book", _STYLE, QSize(640, 360), cancelled)


@pytest.mark.parametrize(
    ("verses", "style", "size"),
    [
        ((), _STYLE, QSize(640, 360)),
        (_SHORT, replace(_STYLE, scale=0), QSize(640, 360)),
        (_SHORT, replace(_STYLE, theme="unknown"), QSize(640, 360)),
        (_SHORT, replace(_STYLE, reference="unknown"), QSize(640, 360)),
        (_SHORT, _STYLE, QSize(0, 360)),
        (_SHORT, _STYLE, QSize(100_000, 100_000)),
    ],
)
@pytest.mark.parametrize("compose", [paginate, paginate_video])
def test_invalid_input_is_rejected_before_render(compose, verses, style, size):
    with pytest.raises(ValueError):
        compose(verses, "Book", style, size, lambda: False)


def test_video_balances_pages_without_shrinking_for_the_same_page_count(painted):
    size = QSize(640, 360)
    style = replace(_STYLE, scale=75)
    verses = tuple(Verse(n, ("Line",)) for n in range(1, 20))
    # Derive the capacity from the platform font. Greedy packing leaves a sparse last page.
    capacity = paginate(verses, "Book", style, size, lambda: False).first_verse(1) - 1
    per_page = capacity - 1
    doc = paginate_video(verses[: 2 * per_page], "Book", style, size, lambda: False)
    assert [doc.first_verse(i) for i in range(doc.count)] == [1, per_page + 1]
    for i in range(doc.count):
        doc.render(i)
    assert {r.face.pixels for page in painted for r in page if r.text == "Line"} == {style.scale}


def test_video_uses_the_largest_uniform_size_that_saves_a_page(painted):
    verses = tuple(Verse(n, ("Line",)) for n in range(1, 20))
    size = QSize(640, 360)

    def capacity(scale: int) -> int:
        return paginate(verses, "Book", replace(_STYLE, scale=scale), size, lambda: False).first_verse(1) - 1

    # Find a real Qt line-fit threshold without assuming any specific font metrics.
    limit = capacity(75)
    scale = next(s for s in range(76, 151) if capacity(s) < limit)
    passage = verses[: 2 * limit]
    style = replace(_STYLE, scale=scale)
    assert paginate(passage, "Book", style, size, lambda: False).count > 2
    doc = paginate_video(passage, "Book", style, size, lambda: False)
    assert [doc.first_verse(i) for i in range(doc.count)] == [1, limit + 1]
    for i in range(doc.count):
        doc.render(i)
    assert {r.face.pixels for page in painted for r in page if r.text == "Line"} == {scale - 1}


@pytest.mark.parametrize("separate", [False, True])
def test_video_fits_an_oversized_verse_locally_and_keeps_every_line(separate, painted):
    lines = tuple(f"Line {i}" for i in range(50))
    verses = (Verse(3, ("Before",)), Verse(4, lines), Verse(7, ("After",)))
    style = replace(_STYLE, separate=separate)
    size = QSize(640, 360)
    projection = paginate(verses[1:2], "Book", style, size, lambda: False)
    assert projection.count > 1 and projection.first_verse(0) == projection.first_verse(1) == 4
    doc = paginate_video(verses, "Book", style, size, lambda: False)
    assert [doc.first_verse(i) for i in range(doc.count)] == [3, 4, 7]
    assert not painted
    for index in range(doc.count):
        doc.render(index)
    body = [[r for r in page if r.face.color == THEMES[style.theme].text] for page in painted]
    assert [[r.text for r in page] for page in body] == [["Before"], list(lines), ["After"]]
    assert body[0][0].face.pixels == body[2][0].face.pixels == style.scale
    assert 1 <= body[1][0].face.pixels < style.scale
    assert any("…" in r.text and "7" in r.text for r in painted[2])


def test_video_separate_keeps_short_verses_and_rtl_text_intact(painted):
    text = "שלום עולם " * 6 + "𝄞e\u0301"
    verses = (Verse(5, (text,)), Verse(6, (), "——"))
    style = Style("margin", "Unavailable typeface", 90, True)
    doc = paginate_video(verses, "Book", style, QSize(640, 360), lambda: False)
    assert [doc.first_verse(i) for i in range(doc.count)] == [5, 6]
    for index in range(doc.count):
        doc.render(index)
    body = [r for r in painted[0] if r.face.color == THEMES[style.theme].text]
    assert "".join(r.text for r in body) == text
    assert all(r.rtl for r in body)
    assert any(r.text == "——" for r in painted[1])


@pytest.mark.parametrize(
    "style", [_STYLE, replace(_STYLE, scale=150, design=replace(THEMES["reading"], size=160))]
)
def test_video_fits_down_to_one_pixel_and_rejects_only_physical_overflow(style, painted):
    size = QSize(1920, 1080)
    # Let Qt determine the one-pixel capacity on this platform.
    lines = ("Line",) * 1000
    minimum = replace(_STYLE, scale=1)
    projection = paginate((Verse(8, lines),), "Book", minimum, size, lambda: False)
    projection.render(0)
    capacity = sum(r.text == "Line" for r in painted.pop())
    doc = paginate_video((Verse(8, lines[:capacity]),), "Book", style, size, lambda: False)
    assert doc.count == 1 and doc.first_verse(0) == 8
    doc.render(0)
    runs = painted.pop()
    assert sum(r.text == "Line" for r in runs) == capacity
    assert {r.face.pixels for r in runs if r.text in ("8", "Line")} == {1}
    with pytest.raises(ValueError):
        paginate_video((Verse(8, lines),), "Book", style, size, lambda: False)
    assert not painted
