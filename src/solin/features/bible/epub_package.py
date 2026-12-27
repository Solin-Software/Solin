"""Validate an NWT EPUB in place and resolve its book → chapter → verse links."""

import posixpath
import re
import stat
from collections.abc import Callable, Iterator
from urllib.parse import unquote
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from solin.core.jw.archive import check

from .epub_text import visible_ids

type Index = dict[tuple[int, int], tuple[str, tuple[int, ...]]]
type _Link = tuple[str, str, ET.Element]

_MAX_EXPANDED = 128 * 1024**2
_MAX_DOCUMENT = 2 * 1024**2
_MAX_MEMBER = 16 * 1024**2
_XHTML = "application/xhtml+xml"
_BOOK_LIST = "biblebooknav.xhtml"
_EPUB_TYPE = "{http://www.idpf.org/2007/ops}type"
_XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"
_ACTIVE = {"script", "object", "embed", "iframe", "frame", "form", "base", "audio", "video", "svg"}
_VERSES = re.compile(r"bibleversenav([1-9][0-9]?)_([1-9][0-9]{0,2})\.xhtml")
_CHAPTERS = re.compile(r"biblechapternav([1-9][0-9]?)\.xhtml")
_ANCHOR = re.compile(r"chapter([1-9][0-9]{0,2})_verse([1-9][0-9]{0,2})")


def _path(base: str, href: str) -> str:
    name = unquote(href, errors="strict")
    if not name or name.startswith("/") or re.search(r"[:\\?#\x00-\x1f]", name):
        raise ValueError("Invalid EPUB resource path")
    path = posixpath.normpath(posixpath.join(posixpath.dirname(base), name))
    if path in {".", ".."} or path.startswith("../"):
        raise ValueError("Resource outside EPUB")
    return path


def _members(archive: ZipFile, cancelled: Callable[[], bool]) -> set[str]:
    if len(archive.infolist()) > 10_000:
        raise ValueError("Too many EPUB members")
    remaining = _MAX_EXPANDED
    names = set()
    for member in archive.infolist():
        check(cancelled)
        name = member.filename.removesuffix("/")
        remaining -= member.file_size
        if (
            remaining < 0
            or member.file_size > _MAX_MEMBER
            or member.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
            or member.flag_bits & 1
            or stat.S_IFMT(member.external_attr >> 16)
            not in (0, stat.S_IFDIR if member.is_dir() else stat.S_IFREG)
            or member.orig_filename != member.filename
            or len(name) > 512
            or name != _path("", name)
            or name in names
        ):
            raise ValueError("Invalid or oversized EPUB member")
        names.add(name)
    if archive.read("mimetype") != b"application/epub+zip":
        raise ValueError("Expected an EPUB")
    return set(archive.namelist()) - {"mimetype"}


def document(archive: ZipFile, path: str) -> ET.Element:
    if archive.getinfo(path).file_size > _MAX_DOCUMENT:
        raise ValueError("Oversized EPUB document")
    text = archive.read(path).decode("utf-8-sig")
    if "\0" in text or "<!ENTITY" in text or "<!DOCTYPE" in text.replace("<!DOCTYPE html>", ""):
        raise ValueError("Unsupported EPUB declaration")
    root = ET.fromstring(text)
    pending = [(root, 1)]
    while pending:
        node, depth = pending.pop()
        if depth > 96:
            raise ValueError("Excessive EPUB nesting")
        pending.extend((child, depth + 1) for child in node)
        node.tag = node.tag.rsplit("}", 1)[-1]
        if node.tag.lower() in _ACTIVE:
            raise ValueError("Active EPUB content")
        for key, value in node.items():
            attr = key.rsplit("}", 1)[-1].lower()
            if attr.startswith("on") or attr in {"base", "srcdoc"}:
                raise ValueError("Active EPUB attribute")
            if attr in {"href", "src"} and not value.startswith("#"):
                _path(path, value.partition("#")[0])
    return root


def _manifest(package: ET.Element, path: str, remaining: set[str]) -> tuple[set[str], str]:
    chapters: set[str] = set()
    items: dict[str, str] = {}
    nav = ""
    for item in package.findall("manifest/item"):
        key = item.get("id", "")
        name = _path(path, item.get("href", ""))
        properties = item.get("properties", "").split()
        mime = item.get("media-type", "")
        if (
            not key
            or key in items
            or name not in remaining
            or {"scripted", "remote-resources"}.intersection(properties)
            or mime in {"application/javascript", "text/javascript"}
        ):
            raise ValueError("Invalid EPUB manifest")
        items[key] = name
        if mime == _XHTML:
            chapters.add(name)
            if "nav" in properties:
                if nav:
                    raise ValueError("Duplicate EPUB navigation")
                nav = name
    if not nav or any(ref.get("idref") not in items for ref in package.findall("spine/itemref")):
        raise ValueError("Invalid EPUB navigation or spine")
    return chapters, nav


def _links(root: ET.Element, path: str) -> Iterator[_Link]:
    for link in root.iter("a"):
        target, _, fragment = link.get("href", "").partition("#")
        yield _path(path, target) if target else path, unquote(fragment, errors="strict"), link


def _label(link: ET.Element) -> str:
    return " ".join("".join(link.itertext()).split())


def _check_number(link: ET.Element, number: int) -> None:
    label = _label(link)
    if label.isdecimal() and (len(label) > 3 or int(label) != number):
        raise ValueError("Mismatched EPUB navigation label")


def _verses(nav: ET.Element, path: str, text: ET.Element, target: str, chapter: int) -> tuple[int, ...]:
    numbers: list[int] = []
    anchors = []
    for name, fragment, link in _links(nav, path):
        if not fragment:
            continue
        match = _ANCHOR.fullmatch(fragment)
        if name != target or not match or int(match[1]) != chapter:
            raise ValueError("Broken EPUB verse link")
        number = int(match[2])
        _check_number(link, number)
        numbers.append(number)
        anchors.append(fragment)
    ids = [key for key in visible_ids(text) if _ANCHOR.fullmatch(key)]
    if not numbers or numbers != sorted(set(numbers)) or numbers[-1] > 176 or ids != anchors:
        raise ValueError("Inconsistent EPUB verse anchors")
    return tuple(numbers)


class _Package:
    """Traverse the same declared navigation for installation and offline lookup."""

    def __init__(self, archive: ZipFile, language: str, cancelled: Callable[[], bool]):
        self.archive = archive
        self.language = language
        self.cancelled = cancelled
        self.remaining = _members(archive, cancelled)
        container = self._load("META-INF/container.xml")
        (rootfile,) = container.findall("rootfiles/rootfile")
        path = _path("", rootfile.get("full-path", ""))
        package = self._load(path)
        title = package.findtext("metadata/title", "")
        self.locale = package.findtext("metadata/language", "")
        if not self.locale or f"(nwt-{language})" not in title:
            raise ValueError("Wrong EPUB edition")
        self.pages, self.toc = _manifest(package, path, self.remaining)

    def _load(self, path: str) -> ET.Element:
        check(self.cancelled)
        if path not in self.remaining:
            raise ValueError("Missing or repeated EPUB destination")
        self.remaining.remove(path)
        return document(self.archive, path)

    def page(self, name: str) -> ET.Element:
        if name not in self.pages:
            raise ValueError("Undeclared EPUB document")
        body = self._load(name).find("body")
        if body is None:
            raise ValueError("Missing EPUB body")
        classes = body.get("class", "").split()
        if (
            "pub-nwt" not in classes
            or f"ml-{self.language}" not in classes
            or body.get(_XML_LANG, self.locale) != self.locale
        ):
            raise ValueError("Wrong EPUB publication or language")
        return body

    def _labels(self, links: Iterator[_Link]) -> dict[str, str]:
        labels: dict[str, str] = {}
        for target, fragment, link in links:
            if target not in self.pages:
                raise ValueError("Undeclared EPUB contents destination")
            # Section and page anchors do not name the whole book.
            if fragment:
                continue
            if target in labels:
                raise ValueError("Ambiguous EPUB contents destination")
            labels[target] = _label(link)
        return labels

    def _installed_contents(self, body: ET.Element) -> tuple[str, dict[str, str]]:
        # Early v1 installers located the book list anywhere in the manifest's navigation document.
        # Only its own section can supply labels, never a neighboring page list or landmarks.
        sections = {
            link: section
            for section in body.iter()
            if section.tag in {"nav", "section"}
            for link in section.iter("a")
        }
        links = list(_links(body, self.toc))
        candidates = {
            (path, sections.get(link)) for path, _, link in links if posixpath.basename(path) == _BOOK_LIST
        }
        if len(candidates) != 1:
            raise ValueError("Missing or ambiguous EPUB book list")
        books, section = candidates.pop()
        labels = self._labels(item for item in links if sections.get(item[2]) is section)
        return books, labels

    def _navigation(self, *, installed: bool) -> tuple[str, dict[str, str]]:
        body = self._load(self.toc).find("body")
        if body is None or body.get(_XML_LANG, self.locale) != self.locale:
            raise ValueError("Invalid EPUB contents")
        contents = [nav for nav in body.iter("nav") if "toc" in nav.get(_EPUB_TYPE, "").split()]
        if len(contents) > 1:
            raise ValueError("Ambiguous EPUB table of contents")
        labels = self._labels(_links(contents[0], self.toc)) if contents else {}
        lists = [path for path in labels if posixpath.basename(path) == _BOOK_LIST]
        if installed and not lists:
            books, older = self._installed_contents(body)
            return books, older | {path: title for path, title in labels.items() if title}
        if len(lists) != 1:
            raise ValueError("Missing or ambiguous EPUB book list")
        return lists[0], labels

    def titles(self, resolve: Callable[[str], tuple[int, int]], *, installed: bool) -> dict[int, str]:
        books, labels = self._navigation(installed=installed)
        titles: dict[int, str] = {}
        for path, _, link in _links(self.page(books), books):
            title = labels.get(path)
            if group := _CHAPTERS.fullmatch(posixpath.basename(path)):
                number = int(group[1])
                found = False
                for target, _, chapter_link in _links(self.page(path), path):
                    if target == books:
                        title = title or _label(chapter_link)
                        continue
                    book, chapter = resolve(target)
                    if book != number:
                        raise ValueError("Mismatched EPUB chapter link")
                    _check_number(chapter_link, chapter)
                    found = True
                if not found:
                    raise ValueError("Empty EPUB chapter navigation")
            else:
                # A one-chapter book links straight to the indexed text document.
                number, chapter = resolve(path)
                if chapter != 1:
                    raise ValueError("Invalid single-chapter EPUB book")
            title = title or _label(link)
            if not title or number in titles:
                raise ValueError("Invalid EPUB book")
            titles[number] = title
        if not titles:
            raise ValueError("Empty EPUB book navigation")
        return titles


def book_titles(archive: ZipFile, language: str, index: Index) -> dict[int, str]:
    """Join navigation to validated chapter paths without parsing the text again."""
    references = {path: key for key, (path, _) in index.items()}
    if len(references) != len(index):
        raise ValueError("Repeated EPUB chapter path")

    def resolve(path: str) -> tuple[int, int]:
        if path not in references:
            raise ValueError("Unknown or repeated EPUB chapter link")
        return references.pop(path)

    titles = _Package(archive, language, lambda: False).titles(resolve, installed=True)
    if references:
        raise ValueError("Unreachable EPUB chapter")
    return titles


def build_index(archive: ZipFile, language: str, cancelled: Callable[[], bool]) -> Index:
    package = _Package(archive, language, cancelled)
    index: Index = {}

    def resolve(target: str) -> tuple[int, int]:
        text = package.page(target)
        ((nav, match),) = [
            (name, ref)
            for name, _, _ in _links(text, target)
            if (ref := _VERSES.fullmatch(posixpath.basename(name)))
        ]
        book, chapter = int(match[1]), int(match[2])
        if book > 66 or chapter > 150 or (book, chapter) in index:
            raise ValueError("Invalid EPUB chapter")
        index[book, chapter] = target, _verses(package.page(nav), nav, text, target, chapter)
        return book, chapter

    package.titles(resolve, installed=False)
    # Verify the rest of the package too, including CRCs, before replacing a working edition.
    for name in package.remaining:
        check(cancelled)
        if _VERSES.fullmatch(posixpath.basename(name)):
            raise ValueError("Unreachable EPUB verse navigation")
        if name in package.pages or name.endswith((".xml", ".ncx", ".xhtml")):
            document(archive, name)
        else:
            archive.read(name)
    return index
