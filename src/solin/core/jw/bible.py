"""Blocking NWT metadata requests. Each request targets one publication language."""

import re
from dataclasses import dataclass
from decimal import Decimal
from html import unescape

from . import payload, publication_links
from .publication_links import PubMediaFile

_CLOCK = re.compile(r"([0-9]{1,3}):([0-5][0-9]):([0-5][0-9](?:\.[0-9]{1,9})?)")
type Timing = tuple[int, int, int]  # Verse, start and exclusive end in milliseconds.


@dataclass(frozen=True, slots=True)
class Recording:
    number: int
    url: str
    checksum: str
    size: int
    duration_ms: int
    marker_hash: str
    timings: tuple[Timing, ...]


def _items(language: str, book: int, fmt: str, *, track: int = 0) -> list[dict]:
    if not language:
        return []
    if not re.fullmatch(r"[A-Za-z0-9_-]+", language):
        raise ValueError("Invalid JW language")
    params: dict[str, str | int] = {
        "output": "json",
        "pub": "nwt",
        "fileformat": fmt,
        "langwritten": language,
        "alllangs": "0",
        "txtCMSLang": language,
        "booknum": book,
    }
    if track:
        params["track"] = track
    data = publication_links.catalog(params)
    if not data:  # The shared transport maps an unavailable publication (400/404) to {}.
        return []
    files = data.get("files")
    edition = files.get(language) if isinstance(files, dict) else None
    items = edition.get(fmt) if isinstance(edition, dict) else None
    if (
        data.get("pub") != "nwt"
        or data.get("booknum", book) != book
        or data.get("fileformat", [fmt]) != [fmt]
        or not isinstance(files, dict)
    ):
        raise ValueError("Unexpected Bible catalog")
    if language not in files or (isinstance(edition, dict) and fmt not in edition):
        return []
    if not isinstance(items, list):
        raise ValueError("Invalid Bible file list")
    mime = "audio/mpeg" if fmt == "MP3" else "application/epub+zip"
    for item in items:
        if (
            not isinstance(item, dict)
            or item.get("pub", "nwt") != "nwt"
            or item.get("mimetype", mime) != mime
            or (book and (type(item.get("booknum")) is not int or item["booknum"] != book))
        ):
            raise ValueError("Unexpected Bible file")
    return items


def fetch_books(language: str) -> tuple[tuple[int, str], ...]:
    books = {}
    for item in _items(language, 0, "MP3"):
        number = item.get("booknum")
        raw_title = item.get("title")
        title = payload.line(unescape(raw_title)) if isinstance(raw_title, str) else ""
        if type(number) is not int or not 1 <= number <= 66 or number in books or not title:
            raise ValueError("Invalid Bible book index")
        books[number] = title
    return tuple(sorted(books.items()))


def _milliseconds(value: object) -> Decimal:
    if not isinstance(value, str) or not (match := _CLOCK.fullmatch(value)):
        raise ValueError("Invalid Bible marker time")
    hours, minutes, seconds = match.groups()
    return (int(hours) * 3600 + int(minutes) * 60 + Decimal(seconds)) * 1000


def _timings(markers: dict, language: str, book: int) -> tuple[Timing, ...]:
    rows = markers.get("markers")
    # A recording may use a different written edition. The spoken language identifies the audio.
    spoken = markers.get("mepsLanguageSpoken", markers.get("mepsLanguageWritten", language))
    if (
        not isinstance(rows, list)
        or markers.get("type", "bible") != "bible"
        or markers.get("bibleBookNumber", book) != book
        or spoken != language
    ):
        return ()
    timings = []
    for row in rows:
        # Dropping an individual bad marker could join unrelated verses into one clip.
        if not isinstance(row, dict):
            return ()
        verse = row.get("verseNumber")
        if type(verse) is not int or not 0 <= verse <= 999:
            return ()
        try:
            start = _milliseconds(row.get("startTime"))
            end = start + _milliseconds(row.get("duration"))
        except ValueError:
            return ()
        start_ms, end_ms = round(start), round(end)
        if end_ms <= start_ms:
            return ()
        timings.append((verse, start_ms, end_ms))
    return tuple(timings)


def _file(item: dict) -> tuple[str, str]:
    file = item.get("file")
    if not isinstance(file, dict) or not (url := payload.url(file.get("url"))):
        raise ValueError("Invalid Bible file URL")
    checksum = file.get("checksum")
    if checksum is None:
        checksum = ""
    if not isinstance(checksum, str) or (checksum and not re.fullmatch("[a-fA-F0-9]{32}", checksum)):
        raise ValueError("Invalid Bible file checksum")
    return url, checksum.lower()


def _audio(item: dict) -> PubMediaFile:
    url, checksum = _file(item)
    return PubMediaFile(
        url=url,
        title=payload.line(item.get("title")),
        checksum=checksum,
        duration_ticks=round(payload.seconds(item, item["file"]) * 10_000_000),
    )


def fetch_chapters(language: str, book: int) -> tuple[Recording, ...]:
    if type(book) is not int or not 1 <= book <= 66:
        raise ValueError("Invalid Bible book")
    recordings = {}
    for item in _items(language, book, "MP3"):
        number = item.get("track")
        file = _audio(item)
        duration = round(file.duration_ticks / 10_000)
        size = item.get("filesize", 0)
        if (
            type(number) is not int
            or not 1 <= number <= 150
            or number in recordings
            or not duration
            or type(size) is not int
            or not 0 <= size < 2**63
        ):
            raise ValueError("Invalid Bible recording")
        markers = item.get("markers")
        if not isinstance(markers, dict):
            markers = {}
        recordings[number] = Recording(
            number,
            file.url,
            file.checksum,
            size,
            duration,
            payload.text(markers.get("hash")),
            _timings(markers, language, book),
        )
    return tuple(recordings[number] for number in sorted(recordings))


def resolve(language: str, book: int, chapter: int) -> PubMediaFile | None:
    """Renew only the exact recording requested, even for a multi-track response."""
    if type(book) is not int or type(chapter) is not int or not 1 <= book <= 66 or not 1 <= chapter <= 150:
        return None
    items = _items(language, book, "MP3", track=chapter)
    matches = [i for i in items if type(i.get("track")) is int and i["track"] == chapter]
    return _audio(matches[0]) if len(matches) == 1 else None


def epub_offer(language: str) -> tuple[str, str, int] | None:
    """Return the complete edition's download URL, checksum and declared size."""
    for item in _items(language, 0, "EPUB"):
        if item.get("booknum", 0) != 0:
            continue
        url, checksum = _file(item)
        size = item.get("filesize", 0)
        if type(size) is not int or size < 0:
            raise ValueError("Invalid EPUB size")
        return url, checksum, size
    return None
