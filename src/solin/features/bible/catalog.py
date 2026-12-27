"""Blocking, cache-first Bible catalog operations for session workers."""

from collections.abc import Callable
from concurrent.futures import CancelledError, Future
from pathlib import Path
from threading import Lock
from time import time

from solin.core.jw import bible
from solin.core.jw.archive import Cancelled, check

from . import storage
from .domain import Book, Chapter, Marker

LIFETIME = 30 * 86400
type _Key = tuple[Path, str, int]
_lock = Lock()
_indexes: dict[_Key, Future[tuple[tuple[int, str], ...]]] = {}
_books: dict[_Key, Future[tuple[bible.Recording, ...]]] = {}


def _fresh(fetched_at: float) -> bool:
    return 0 <= time() - fetched_at < LIFETIME


def _load[T](
    pending: dict[_Key, Future[tuple[T, ...]]],
    key: _Key,
    read: Callable[[], tuple[float, tuple[T, ...]]],
    fetch: Callable[[], tuple[T, ...]],
    save: Callable[[tuple[T, ...]], None],
    cancelled: Cancelled,
    refresh: bool,
) -> tuple[T, ...]:
    """Share a refresh across profiles, without sharing connections or cancellation."""
    check(cancelled)
    fetched_at, result = read()
    check(cancelled)
    if not refresh and result and _fresh(fetched_at):
        return result
    while True:
        check(cancelled)
        with _lock:
            current = pending.get(key)
            if current is None:
                current = pending[key] = Future()
                break
        try:
            result = current.result()
        except CancelledError:
            continue  # A different session closed. Retry for this caller.
        check(cancelled)
        return result

    try:
        try:
            updated = fetch()
        except (OSError, ValueError):
            check(cancelled)
            if not result:
                raise
        else:
            check(cancelled)
            if updated:
                save(updated)
                result = updated
        current.set_result(result)
        return result
    except BaseException as exc:
        current.set_exception(exc)
        raise
    finally:
        with _lock:
            del pending[key]


def cached_books_state(database: Path, language: str) -> tuple[tuple[Book, ...], bool]:
    """Read the last complete index, including expired entries. Never create a database."""
    if not database.is_file():
        return (), False
    fetched_at, rows = storage.read_books(database, language)
    return tuple(Book(*row) for row in rows), bool(rows) and _fresh(fetched_at)


def books(database: Path, language: str, cancelled: Cancelled, *, refresh: bool = False) -> tuple[Book, ...]:
    rows = _load(
        _indexes,
        (database.absolute(), language, 0),
        lambda: storage.read_books(database, language),
        lambda: bible.fetch_books(language),
        lambda rows: storage.save_books(database, language, rows, time(), cancelled),
        cancelled,
        refresh,
    )
    return tuple(Book(*row) for row in rows)


def _chapters(book: Book, recordings: tuple[bible.Recording, ...]) -> tuple[Chapter, ...]:
    return tuple(
        Chapter(
            book.number,
            r.number,
            book.title,
            r.url,
            r.checksum,
            r.duration_ms,
            tuple(Marker(*timing) for timing in r.timings),
        )
        for r in recordings
    )


def cached_chapters_state(database: Path, language: str, book: Book) -> tuple[tuple[Chapter, ...], bool]:
    """Read one book without revalidating the index or contacting JW."""
    if not database.is_file():
        return (), False
    fetched_at, recordings = storage.read_chapters(database, language, book.number)
    return _chapters(book, recordings), bool(recordings) and _fresh(fetched_at)


def chapters(
    database: Path, language: str, book: Book, cancelled: Cancelled, *, refresh: bool = False
) -> tuple[Chapter, ...]:
    recordings = _load(
        _books,
        (database.absolute(), language, book.number),
        lambda: storage.read_chapters(database, language, book.number),
        lambda: bible.fetch_chapters(language, book.number),
        lambda rows: storage.save_chapters(database, language, book.number, rows, time(), cancelled),
        cancelled,
        refresh,
    )
    return _chapters(book, recordings)


def epub_available(language: str) -> bool:
    return bible.epub_offer(language) is not None
