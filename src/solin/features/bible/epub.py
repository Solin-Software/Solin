"""Atomic, worker-only NWT installation and offline catalog and chapter reads."""

import hashlib
import json
import os
import re
import stat
import threading
import zlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from http.client import HTTPException
from pathlib import Path
from tempfile import NamedTemporaryFile
from xml.etree.ElementTree import ParseError
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

from solin.core.jw import bible, transport
from solin.core.jw.archive import check

from . import epub_package, epub_text

_MAX_DOWNLOAD = 64 * 1024**2
_MAX_INDEX = 1024**2
_EDITION = "nwt.epub"
_INDEX = "index-v1.json"
# Windows cannot replace an open destination. Only local reads and the rename share this lock.
_PUBLICATION = threading.Lock()


@dataclass(frozen=True, slots=True)
class TextBook:
    number: int
    title: str
    chapters: tuple[int, ...]


class MissingChapter(ValueError):
    """The installed edition does not contain the requested chapter."""


@contextmanager
def _errors() -> Iterator[None]:
    try:
        yield
    except HTTPException as exc:
        raise OSError("Interrupted EPUB response") from exc
    except (BadZipFile, ParseError, zlib.error, KeyError, EOFError, RuntimeError) as exc:
        raise ValueError("Invalid EPUB archive") from exc


def _destination(root: Path, language: str) -> Path:
    if (
        not isinstance(language, str)
        or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", language)
        or root.is_symlink()
        or root.is_junction()
    ):
        raise ValueError("Invalid EPUB destination")
    return root.absolute() / f"nwt_{language}.zip"


def _download(bundle: ZipFile, language: str, cancelled: Callable[[], bool]) -> None:
    offer = bible.epub_offer(language)
    if not offer:
        raise ValueError("No matching EPUB")
    url, expected, size = offer
    if size > _MAX_DOWNLOAD:
        raise ValueError("Oversized EPUB")
    check(cancelled)
    digest = hashlib.md5(usedforsecurity=False)
    done = 0
    # An uncompressed outer member keeps the original bytes and supports direct seeks in the inner ZIP.
    with transport.open_resource(url) as response, bundle.open(_EDITION, "w") as output:
        length = response.headers.get("Content-Length")
        if length is not None:
            total = int(length)
            if not 0 < total <= _MAX_DOWNLOAD or (size and size != total):
                raise ValueError("Unexpected EPUB response size")
            size = total
        while chunk := response.read(256 * 1024):
            check(cancelled)
            done += len(chunk)
            if done > (size or _MAX_DOWNLOAD):
                raise ValueError("Oversized EPUB")
            output.write(chunk)
            digest.update(chunk)
    if not done or (size and size != done) or (expected and digest.hexdigest() != expected):
        raise ValueError("Incomplete or mismatched EPUB")


def install(root: Path, language: str, cancelled: Callable[[], bool]) -> None:
    """Publish the original EPUB and its validated navigation index as one file."""
    check(cancelled)
    destination = _destination(root, language)
    root.mkdir(parents=True, exist_ok=True)
    with _errors(), NamedTemporaryFile(dir=root, delete_on_close=False) as pending:
        with ZipFile(pending, "w") as bundle:
            _download(bundle, language, cancelled)
        check(cancelled)
        with ZipFile(pending, "a") as bundle:
            with bundle.open(_EDITION) as source, ZipFile(source) as archive:
                index = epub_package.build_index(archive, language, cancelled)
            rows = [[book, chapter, path, numbers] for (book, chapter), (path, numbers) in index.items()]
            data = json.dumps([language, rows], separators=(",", ":")).encode()
            if len(data) > _MAX_INDEX:
                raise ValueError("Oversized EPUB index")
            bundle.writestr(_INDEX, data, compress_type=ZIP_DEFLATED)
        pending.flush()
        os.fsync(pending.fileno())
        pending.close()
        with _PUBLICATION:
            check(cancelled)
            Path(pending.name).replace(destination)
            _load_index.cache_clear()
            _books.cache_clear()
            _chapter.cache_clear()


type _Revision = tuple[Path, int, int, int]


def _revision(root: Path, language: str) -> _Revision:
    path = _destination(root, language)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_DOWNLOAD + _MAX_INDEX + 4096:
        raise ValueError("Invalid EPUB installation")
    return path, info.st_ino, info.st_mtime_ns, info.st_size


@lru_cache(maxsize=4)
def _load_index(revision: _Revision, language: str) -> epub_package.Index:
    with ZipFile(revision[0]) as bundle:
        source = bundle.getinfo(_EDITION)
        if (
            source.compress_type != ZIP_STORED
            or not 0 < source.file_size <= _MAX_DOWNLOAD
            or bundle.getinfo(_INDEX).file_size > _MAX_INDEX
        ):
            raise ValueError("Invalid EPUB bundle")
        data = json.loads(bundle.read(_INDEX))
    if not isinstance(data, list) or len(data) != 2 or data[0] != language or not isinstance(data[1], list):
        raise ValueError("Invalid EPUB index")
    index: epub_package.Index = {}
    for row in data[1]:
        if not isinstance(row, list) or len(row) != 4:
            raise ValueError("Invalid EPUB index entry")
        book, chapter, path, numbers = row
        if (
            type(book) is not int
            or not 1 <= book <= 66
            or type(chapter) is not int
            or not 1 <= chapter <= 150
            or (book, chapter) in index
            or not isinstance(path, str)
            or not isinstance(numbers, list)
            or not numbers
            or any(type(n) is not int or not 1 <= n <= 176 for n in numbers)
            or numbers != sorted(set(numbers))
        ):
            raise ValueError("Invalid EPUB chapter index")
        index[book, chapter] = path, tuple(numbers)
    if not index:
        raise ValueError("Empty EPUB index")
    return index


def installed(root: Path, language: str) -> bool:
    """Check the local installation without downloading or parsing any chapter."""
    try:
        with _errors(), _PUBLICATION:
            _load_index(_revision(root, language), language)
    except (OSError, ValueError):
        return False
    return True


@lru_cache(maxsize=4)
def _books(revision: _Revision, language: str) -> tuple[TextBook, ...]:
    index = _load_index(revision, language)
    with ZipFile(revision[0]) as bundle, bundle.open(_EDITION) as source, ZipFile(source) as archive:
        titles = epub_package.book_titles(archive, language, index)
    chapters: dict[int, list[int]] = {}
    for book, chapter in sorted(index):
        chapters.setdefault(book, []).append(chapter)
    return tuple(TextBook(book, titles[book], tuple(numbers)) for book, numbers in chapters.items())


def books(root: Path, language: str) -> tuple[TextBook, ...]:
    """Return the installed text edition's books and chapters in canonical order."""
    with _errors(), _PUBLICATION:
        return _books(_revision(root, language), language)


@lru_cache(maxsize=12)
def _chapter(revision: _Revision, language: str, book: int, chapter: int) -> tuple[epub_text.Verse, ...]:
    entry = _load_index(revision, language).get((book, chapter))
    if entry is None:
        raise MissingChapter("Chapter not in this edition")
    path, numbers = entry
    with ZipFile(revision[0]) as bundle, bundle.open(_EDITION) as source, ZipFile(source) as archive:
        root = epub_package.document(archive, path)
    return epub_text.extract(root, chapter, numbers)


def read_verses(root: Path, language: str, book: int, chapter: int) -> tuple[epub_text.Verse, ...]:
    """Return ordered verse paragraphs and separate editorial marks for one chapter."""
    if type(book) is not int or type(chapter) is not int:
        raise ValueError("Invalid chapter reference")
    with _errors(), _PUBLICATION:
        return _chapter(_revision(root, language), language, book, chapter)


def read_chapter(root: Path, language: str, book: int, chapter: int) -> dict[int, str]:
    """Return plain text. Editorial placeholders have an empty value, absent references have no key."""
    return {v.number: "\n".join(v.paragraphs) for v in read_verses(root, language, book, chapter)}
