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

_MAX_EXPANDED = 128 * 1024**2
_MAX_DOCUMENT = 2 * 1024**2
_MAX_MEMBER = 16 * 1024**2
_XHTML = "application/xhtml+xml"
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


def _links(root: ET.Element, path: str) -> Iterator[tuple[str, str, ET.Element]]:
    for link in root.iter("a"):
        target, _, fragment = link.get("href", "").partition("#")
        yield _path(path, target) if target else path, unquote(fragment, errors="strict"), link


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
        label = "".join(link.itertext()).strip()
        if label.isdecimal() and (len(label) > 3 or int(label) != number):
            raise ValueError("Mismatched EPUB verse label")
        numbers.append(number)
        anchors.append(fragment)
    ids = [key for key in visible_ids(text) if _ANCHOR.fullmatch(key)]
    if not numbers or numbers != sorted(set(numbers)) or numbers[-1] > 176 or ids != anchors:
        raise ValueError("Inconsistent EPUB verse anchors")
    return tuple(numbers)


def build_index(archive: ZipFile, language: str, cancelled: Callable[[], bool]) -> Index:
    remaining = _members(archive, cancelled)

    def load(path: str) -> ET.Element:
        check(cancelled)
        if path not in remaining:
            raise ValueError("Missing or repeated EPUB destination")
        remaining.remove(path)
        return document(archive, path)

    container = load("META-INF/container.xml")
    (rootfile,) = container.findall("rootfiles/rootfile")
    path = _path("", rootfile.get("full-path", ""))
    package = load(path)
    title = package.findtext("metadata/title", "")
    locale = package.findtext("metadata/language", "")
    if not locale or f"(nwt-{language})" not in title:
        raise ValueError("Wrong EPUB edition")
    pages, toc = _manifest(package, path, remaining)

    def page(name: str) -> ET.Element:
        if name not in pages:
            raise ValueError("Undeclared EPUB document")
        body = load(name).find("body")
        if body is None:
            raise ValueError("Missing EPUB body")
        classes = body.get("class", "").split()
        if (
            "pub-nwt" not in classes
            or f"ml-{language}" not in classes
            or body.get(_XML_LANG, locale) != locale
        ):
            raise ValueError("Wrong EPUB publication or language")
        return body

    index: Index = {}
    (books,) = {
        name for name, _, _ in _links(load(toc), toc) if posixpath.basename(name) == "biblebooknav.xhtml"
    }
    for book_page, _, _ in _links(page(books), books):
        group = _CHAPTERS.fullmatch(posixpath.basename(book_page))
        targets = (
            (name for name, _, _ in _links(page(book_page), book_page) if name != books)
            if group
            else (book_page,)
        )
        for target in targets:
            text = page(target)
            ((nav, match),) = [
                (name, ref)
                for name, _, _ in _links(text, target)
                if (ref := _VERSES.fullmatch(posixpath.basename(name)))
            ]
            book, chapter = int(match[1]), int(match[2])
            if (
                book > 66
                or chapter > 150
                or (book, chapter) in index
                or (group and int(group[1]) != book)
                or (not group and chapter != 1)
            ):
                raise ValueError("Invalid EPUB chapter")
            index[book, chapter] = target, _verses(page(nav), nav, text, target, chapter)

    if not index:
        raise ValueError("Empty EPUB chapter index")
    # Verify the rest of the package too, including CRCs, before replacing a working edition.
    for name in remaining:
        check(cancelled)
        if _VERSES.fullmatch(posixpath.basename(name)):
            raise ValueError("Unreachable EPUB verse navigation")
        if name in pages or name.endswith((".xml", ".ncx", ".xhtml")):
            document(archive, name)
        else:
            archive.read(name)
    return index
