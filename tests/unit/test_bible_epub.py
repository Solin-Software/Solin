"""Offline NWT packages with the same navigation graph as the publisher's EPUB."""

import hashlib
import json
from concurrent.futures import CancelledError
from http.client import IncompleteRead
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from solin.core.jw import publication_links, transport
from solin.features.bible import epub

_URL = "https://example.jw-cdn.org/nwt_T.epub"
_BOOKS = '<a href="nav/biblebooknav.xhtml">Books</a>'
_TITLES = (
    '<a href="./single.xhtml">One <span>chapter</span></a>'
    '<a href="nav/biblechapternav19.xhtml">Songs&#160; of\n praise</a>'
)


def _html(body: str) -> str:
    return (
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
        f'<body class="jwac ml-T pub-nwt" xml:lang="pt">{body}</body></html>'
    )


def _toc(titles: str = "") -> str:
    return f'<nav epub:type="toc">{_BOOKS}{titles}</nav>'


def _package(*, replace: tuple[str, str] | None = None, extra: str = "", navigation: str = _toc()) -> bytes:
    documents = {
        "toc.xhtml": _html(
            navigation + '<nav epub:type="page-list"><a href="single.xhtml#page1">1</a></nav>'
        ),
        "nav/biblebooknav.xhtml": _html(
            '<table class="w_bibleBook"><tr><td><a href="biblechapternav19.xhtml">Poetry</a></td>'
            '<td><a href="../single.xhtml">Single</a></td></tr></table>'
        ),
        "nav/biblechapternav19.xhtml": _html(
            '<a href="biblebooknav.xhtml">Poetry book</a>'
            '<table class="w_bibleChapter"><tr><td><a href="../song.xhtml">119</a></td>'
            '<td><a href="../other.xhtml">3</a></td></tr></table>'
        ),
        "nav/bibleversenav19_119.xhtml": _html(
            '<table class="w_bibleVerse"><tr>'
            + "".join(f'<td><a href="../song.xhtml#chapter119_verse{i}">{i}</a></td>' for i in (1, 2, 3, 176))
            + "</tr></table>"
        ),
        "song.xhtml": _html(
            '<p class="w_navigation"><a href="nav/bibleversenav19_119.xhtml">1 - 176</a></p>'
            '<p class="ss">Title</p><p><span id="chapter119_verse1"></span>'
            '<span class="w_ch"><strong>119</strong></span>First <em>line</em>'
            '<a epub:type="noteref" href="#footnote1">*</a>.</p><p class="sz">Second&#160;line.</p>'
            '<p class="ss">Heading</p><p><span id="chapter119_verse2"></span>'
            '<span class="pageNum">123</span><strong>2</strong> Keep 2 &amp; 3.<br/>Next.'
            '<span id="chapter119_verse3"></span><strong><sup>3</sup></strong> —— '
            '<span id="chapter119_verse176"></span><strong><sup>176</sup></strong> Last.</p>'
            '<div class="groupFootnote"><aside id="footnote1">Note.</aside></div>'
        ),
        "nav/bibleversenav31_1.xhtml": _html(
            '<table class="w_bibleVerse"><tr><td><a href="../single.xhtml#chapter1_verse1">1</a>'
            "</td></tr></table>"
        ),
        "single.xhtml": _html(
            '<p class="w_navigation"><a href="nav/bibleversenav31_1.xhtml">1</a></p>'
            '<header>Title</header><p><span id="chapter1_verse1"></span>'
            '<strong><sup>1</sup></strong> Alone.</p><p class="sd">End.</p>'
        ),
        "nav/bibleversenav19_3.xhtml": _html('<a href="../other.xhtml#chapter3_verse1">1</a>'),
        "other.xhtml": _html(
            '<a href="nav/bibleversenav19_3.xhtml">1</a><p id="chapter3_verse1">Another.</p>'
        ),
    }
    manifest = "".join(
        f'<item id="d{i}" href="{name}" media-type="application/xhtml+xml"'
        + (' properties="nav"' if not i else "")
        + "/>"
        for i, name in enumerate(documents)
    )
    files = {
        "mimetype": "application/epub+zip",
        "META-INF/container.xml": (
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OPS/package.opf"/></rootfiles></container>'
        ),
        "OPS/package.opf": (
            '<package xmlns="http://www.idpf.org/2007/opf">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            "<dc:title>Sample (nwt-T)</dc:title><dc:language>pt</dc:language></metadata>"
            f'<manifest>{manifest}</manifest><spine><itemref idref="d4"/></spine></package>'
        ),
        **{f"OPS/{path}": text for path, text in documents.items()},
    }
    if extra:
        files[extra] = "extra"
    data = BytesIO()
    with ZipFile(data, "w", ZIP_DEFLATED) as archive:
        for name, text in files.items():
            archive.writestr(name, text.replace(*replace) if replace else text)
    return data.getvalue()


class _Response(BytesIO):
    def __init__(self, data: bytes, length: int):
        super().__init__(data)
        self.headers = {"Content-Length": str(length)}


@pytest.fixture
def offer(monkeypatch: pytest.MonkeyPatch):
    def publish(data: bytes, *, checksum: str | None = None, length: int | None = None):
        def catalog(params: dict) -> dict:
            assert params["pub"] == "nwt" and params["langwritten"] == "T"
            assert params["fileformat"] == "EPUB" and int(params["booknum"]) == 0
            digest = hashlib.md5(data, usedforsecurity=False).hexdigest() if checksum is None else checksum
            item = {"file": {"url": _URL, "checksum": digest}, "filesize": len(data)}
            return {"pub": "nwt", "files": {"T": {"EPUB": [item]}}}

        def resource(url: str) -> _Response:
            assert url == _URL
            return _Response(data, len(data) if length is None else length)

        monkeypatch.setattr(publication_links, "catalog", catalog)
        monkeypatch.setattr(transport, "open_resource", resource)

    return publish


def _offline_reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    monkeypatch.setattr(publication_links, "catalog", lambda _: pytest.fail("Unexpected catalog request"))
    monkeypatch.setattr(transport, "open_resource", lambda _: pytest.fail("Unexpected download"))
    opened: list[str] = []
    original = ZipFile.open

    def observe(self, name, *args, **kwargs):
        opened.append(str(name))
        return original(self, name, *args, **kwargs)

    monkeypatch.setattr(ZipFile, "open", observe)
    return opened


def test_books_resolve_full_titles_offline_without_reading_chapters(tmp_path: Path, offer, monkeypatch):
    offer(_package(navigation=_toc(_TITLES)))
    epub.install(tmp_path, "T", lambda: False)
    opened = _offline_reads(monkeypatch)
    assert epub.books(tmp_path, "T") == (
        epub.TextBook(19, "Songs of praise", (3, 119)),
        epub.TextBook(31, "One chapter", (1,)),
    )
    assert not {"OPS/song.xhtml", "OPS/other.xhtml", "OPS/single.xhtml"}.intersection(opened)
    opened.clear()
    assert len(epub.books(tmp_path, "T")) == 2
    assert not opened
    with pytest.raises(FileNotFoundError):
        epub.books(tmp_path, "E")


def _existing_installation(
    bundle: Path, single: str = "OPS/single.xhtml", *, navigation: str = _toc('<a href="single.xhtml"> </a>')
) -> None:
    # Reproduce the v1 publisher's output without passing through today's download validator.
    rows = [
        [19, 119, "OPS/song.xhtml", [1, 2, 3, 176]],
        [19, 3, "OPS/other.xhtml", [1]],
        [31, 1, single, [1]],
    ]
    with ZipFile(bundle, "w") as archive:
        archive.writestr("nwt.epub", _package(navigation=navigation))
        archive.writestr("index-v1.json", json.dumps(["T", rows], separators=(",", ":")), ZIP_DEFLATED)


@pytest.mark.parametrize(
    "navigation",
    [
        f"<div>{_BOOKS}{_TITLES}</div>",
        f"<nav>{_BOOKS}{_TITLES}</nav>",
        f'<nav epub:type="landmarks">{_BOOKS}{_TITLES}</nav>',
        f'{_BOOKS}<nav epub:type="toc">{_TITLES}</nav>',
        f'{_BOOKS}{_TITLES}<nav epub:type="toc"><a href="single.xhtml"> </a></nav>',
        f'<section>{_BOOKS}{_TITLES}</section><section><a href="single.xhtml">Index</a></section>',
    ],
)
def test_v1_books_outside_toc_are_read_offline(tmp_path: Path, monkeypatch, navigation: str):
    bundle = tmp_path / "nwt_T.zip"
    other = '<nav epub:type="page-list"><a href="single.xhtml">8</a><a href="single.xhtml">9</a></nav>'
    _existing_installation(bundle, navigation=other + navigation)
    original = bundle.read_bytes()
    opened = _offline_reads(monkeypatch)
    assert epub.installed(tmp_path, "T")
    assert epub.read_chapter(tmp_path, "T", 31, 1) == {1: "Alone."}
    opened.clear()
    assert epub.books(tmp_path, "T") == (
        epub.TextBook(19, "Songs of praise", (3, 119)),
        epub.TextBook(31, "One chapter", (1,)),
    )
    assert not {"OPS/song.xhtml", "OPS/other.xhtml", "OPS/single.xhtml"}.intersection(opened)
    assert bundle.read_bytes() == original


def test_v1_book_list_ignores_unrelated_navigation(tmp_path: Path):
    other = (
        '<nav epub:type="landmarks"><a href="single.xhtml">Start reading</a>'
        '<a href="unlisted.xhtml">Other</a></nav>'
    )
    _existing_installation(tmp_path / "nwt_T.zip", navigation=f"<nav>{_BOOKS}</nav>{other}")
    assert [b.title for b in epub.books(tmp_path, "T")] == ["Poetry book", "Single"]


@pytest.mark.parametrize(
    "navigation",
    [
        _TITLES,
        _BOOKS + '<a href="other/biblebooknav.xhtml">Other books</a>',
        _BOOKS + '<a href="missing.xhtml">Missing</a>',
        _BOOKS + _TITLES + '<a href="single.xhtml">Conflicting title</a>',
        f'<nav epub:type="toc">{_BOOKS}</nav><nav epub:type="toc">{_TITLES}</nav>',
        f'<nav epub:type="toc">{_BOOKS}<a href="missing.xhtml">Missing</a></nav>',
        _BOOKS + '<a href="https://other.example/single.xhtml">External</a>',
    ],
)
def test_installed_catalog_rejects_ambiguous_or_invalid_navigation(tmp_path: Path, navigation: str):
    _existing_installation(tmp_path / "nwt_T.zip", navigation=navigation)
    with pytest.raises(ValueError):
        epub.books(tmp_path, "T")


def test_v1_compatibility_does_not_allow_an_invalid_download_to_replace_the_bundle(tmp_path: Path, offer):
    bundle = tmp_path / "nwt_T.zip"
    navigation = f'{_BOOKS}<nav epub:type="toc">{_TITLES}</nav>'
    _existing_installation(bundle, navigation=navigation)
    original = bundle.read_bytes()
    offer(_package(navigation=navigation))
    with pytest.raises(ValueError):
        epub.install(tmp_path, "T", lambda: False)
    assert bundle.read_bytes() == original
    assert epub.books(tmp_path, "T")[1].title == "One chapter"


def test_books_reuse_an_existing_index_and_follow_replacements(tmp_path: Path, offer):
    bundle = tmp_path / "nwt_T.zip"
    _existing_installation(bundle)
    original = bundle.read_bytes()
    assert epub.books(tmp_path, "T") == (
        epub.TextBook(19, "Poetry book", (3, 119)),
        epub.TextBook(31, "Single", (1,)),
    )
    assert bundle.read_bytes() == original
    offer(_package(navigation=_toc('<a href="single.xhtml">New title</a>')))
    epub.install(tmp_path, "T", lambda: False)
    assert epub.books(tmp_path, "T")[1].title == "New title"


@pytest.mark.parametrize("single", ["OPS/other.xhtml", "OPS/missing.xhtml"])
def test_books_reject_duplicate_or_divergent_index_paths(tmp_path: Path, single: str):
    _existing_installation(tmp_path / "nwt_T.zip", single)
    with pytest.raises(ValueError):
        epub.books(tmp_path, "T")


def test_chapters_are_lazy_offline_and_isolated(tmp_path: Path, offer, monkeypatch):
    offer(_package())
    assert not epub.installed(tmp_path, "T")
    epub.install(tmp_path, "T", lambda: False)
    opened = _offline_reads(monkeypatch)
    assert epub.installed(tmp_path, "T") and not epub.installed(tmp_path, "E")
    with pytest.raises(FileNotFoundError):
        epub.read_chapter(tmp_path, "E", 19, 119)
    with pytest.raises(epub.MissingChapter):
        epub.read_chapter(tmp_path, "T", 19, 120)
    assert not any(name.endswith(".xhtml") for name in opened)
    chapter = epub.read_chapter(tmp_path, "T", 19, 119)
    assert chapter == {1: "First line.\nSecond line.", 2: "Keep 2 & 3.\nNext.", 3: "", 176: "Last."}
    chapter.clear()
    assert epub.read_chapter(tmp_path, "T", 19, 119)[176] == "Last."
    verses = epub.read_verses(tmp_path, "T", 19, 119)
    assert verses[0].paragraphs == ("First line.", "Second line.")
    assert verses[2].editorial and not verses[2].paragraphs
    assert [name for name in opened if name.endswith(".xhtml")] == ["OPS/song.xhtml"]
    assert epub.read_chapter(tmp_path, "T", 31, 1) == {1: "Alone."}


@pytest.mark.parametrize(
    "change",
    [
        ("nwt-T", "nwt-E"),
        ("ml-T", "ml-E"),
        ("pub-nwt", "pub-other"),
        ('epub:type="toc"', 'epub:type="landmarks"'),
        ('epub:type="page-list"', 'epub:type="toc"'),
        ('xml:lang="pt"><nav', 'xml:lang="en"><nav'),
        ("Books</a>", 'Books</a><a href="missing.xhtml">Missing</a>'),
        ("Books</a>", 'Books</a><a href="single.xhtml">A</a><a href="./single.xhtml">B</a>'),
        (">Single</a>", "> </a>"),
        ('href="../other.xhtml">3', 'href="../other.xhtml">4'),
        ("../song.xhtml#", "../../song.xhtml#"),
        ("../song.xhtml#", "https://other.example/song.xhtml#"),
        ("#chapter119_verse2", "#chapter119_verse3"),
        ('id="chapter119_verse1"', 'id="missing"'),
        ("First", "<script>active()</script>"),
        ("First", "<span>" * 200 + "First" + "</span>" * 200),
        ("First", "x" * (2 * 1024**2)),
        ('<span id="chapter119_verse2"></span>', '<aside id="chapter119_verse2"></aside>'),
        ('href="../song.xhtml#chapter119_verse2">2', 'href="../song.xhtml#chapter119_verse2">5'),
        ("First", '<span onclick="active()">First</span>'),
        ("<html ", '<!DOCTYPE html [<!ENTITY x SYSTEM "file:///test">]><html '),
    ],
)
def test_invalid_package_is_never_published(tmp_path: Path, offer, change):
    offer(_package(replace=change))
    with pytest.raises(ValueError):
        epub.install(tmp_path, "T", lambda: False)
    assert not epub.installed(tmp_path, "T")
    assert not list(tmp_path.iterdir())


def test_numbered_text_after_verse_label_is_not_another_label(tmp_path: Path, offer):
    offer(_package(replace=(" Keep 2", " 2<em> items</em>")))
    epub.install(tmp_path, "T", lambda: False)
    assert epub.read_chapter(tmp_path, "T", 19, 119)[2].startswith("2 items")


def test_corrupt_local_installation_invalidates_cached_text(tmp_path: Path, offer):
    offer(_package())
    epub.install(tmp_path, "T", lambda: False)
    assert epub.books(tmp_path, "T")
    assert epub.read_chapter(tmp_path, "T", 31, 1)
    (bundle,) = tmp_path.iterdir()
    bundle.write_bytes(b"truncated")
    assert not epub.installed(tmp_path, "T")
    with pytest.raises(ValueError):
        epub.books(tmp_path, "T")
    with pytest.raises(ValueError):
        epub.read_chapter(tmp_path, "T", 31, 1)


def test_transport_failure_and_cancellation_cleanup(tmp_path: Path, offer, monkeypatch):
    offer(_package())

    def interrupted(url: str):
        raise IncompleteRead(b"partial")

    monkeypatch.setattr(transport, "open_resource", interrupted)
    with pytest.raises(OSError):
        epub.install(tmp_path, "T", lambda: False)
    with pytest.raises(CancelledError):
        epub.install(tmp_path, "T", lambda: True)
    assert not list(tmp_path.iterdir())


def test_cancel_after_transfer_preserves_the_old_edition(tmp_path: Path, offer, monkeypatch):
    offer(_package(), checksum="")
    epub.install(tmp_path, "T", lambda: False)
    update = _package(replace=("Alone.", "New."))
    offer(update)
    response = _Response(update, len(update))
    monkeypatch.setattr(transport, "open_resource", lambda _: response)
    with pytest.raises(CancelledError):
        epub.install(tmp_path, "T", lambda: response.closed)
    assert response.closed and len(list(tmp_path.iterdir())) == 1
    assert epub.read_chapter(tmp_path, "T", 31, 1) == {1: "Alone."}


def test_only_a_verified_update_replaces_the_cached_revision(tmp_path: Path, offer):
    offer(_package())
    epub.install(tmp_path, "T", lambda: False)
    assert epub.read_chapter(tmp_path, "T", 31, 1)[1] == "Alone."
    data = _package(replace=("Alone.", "Updated."))
    for invalid in (data[:-40], _package(extra="../outside")):
        offer(invalid)
        with pytest.raises(ValueError):
            epub.install(tmp_path, "T", lambda: False)
    offer(data, checksum="0" * 32)
    with pytest.raises(ValueError):
        epub.install(tmp_path, "T", lambda: False)
    offer(data, length=len(data) + 10)
    with pytest.raises(ValueError):
        epub.install(tmp_path, "T", lambda: False)
    offer(data)
    assert len(list(tmp_path.iterdir())) == 1
    assert epub.read_chapter(tmp_path, "T", 31, 1)[1] == "Alone."
    epub.install(tmp_path, "T", lambda: False)
    assert epub.read_chapter(tmp_path, "T", 31, 1)[1] == "Updated."
