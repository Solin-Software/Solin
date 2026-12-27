"""Worker-facing contracts for staged Bible metadata and persistent snapshots."""

import sqlite3
from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

import pytest

from solin.core.jw import bible, publication_links
from solin.features.bible import catalog
from solin.features.bible.domain import Book, Marker
from solin.features.profiles.repository import ProfileRepository
from tests.support.bible import catalog_reply, recording
from tests.support.storage import create_database

BOOK = Book(40, "Localized name")


def active() -> bool:
    return False


@pytest.fixture
def database(tmp_path: Path) -> Path:
    return create_database(tmp_path)


@pytest.fixture
def request_catalog(monkeypatch) -> Mock:
    request = Mock(side_effect=catalog_reply)
    monkeypatch.setattr(publication_links, "catalog", request)
    return request


def reply(*items: dict) -> dict:
    return {"pub": "nwt", "booknum": BOOK.number, "files": {"T": {"MP3": list(items)}}}


def test_only_two_audio_requests_and_no_profile_ownership(database, request_catalog):
    with closing(ProfileRepository(database)) as profiles:
        first = profiles.create("First")
        profiles.create("Second")
        assert catalog.cached_books_state(database, "T") == ((), False)
        assert catalog.cached_chapters_state(database, "T", BOOK) == ((), False)
        books = catalog.books(database, "T", active)
        chapters = catalog.chapters(database, "T", books[1], active)
        profiles.remove(first)
    assert all(c.title == books[1].title for c in chapters)
    assert catalog.books(database, "T", active) == books
    assert catalog.chapters(database, "T", books[1], active) == chapters
    assert catalog.cached_books_state(database, "T") == (books, True)
    assert catalog.cached_chapters_state(database, "T", books[1]) == (chapters, True)
    assert catalog.cached_books_state(database, "E") == ((), False)
    assert catalog.cached_chapters_state(database, "E", books[1]) == ((), False)
    requests = [call.args[0] for call in request_catalog.call_args_list]
    assert [p["booknum"] for p in requests] == [0, books[1].number]
    for params in requests:
        assert params["langwritten"] == params["txtCMSLang"] == "T"
        assert params["fileformat"] == "MP3" and params["pub"] == "nwt"


def test_read_only_miss_does_not_create_a_store(tmp_path, request_catalog):
    path = tmp_path / "missing.db"
    assert (
        catalog.cached_books_state(path, "T") == catalog.cached_chapters_state(path, "T", BOOK) == ((), False)
    )
    assert not path.exists()
    request_catalog.assert_not_called()


def test_partial_index_and_track_identity_preserve_order_duplicates_and_fractional_ends(
    database, request_catalog
):
    item = recording(40, 3, 3)
    item.update(title="Chapter", duration=16.9996, filesize=500)
    item["markers"].update(
        bibleBookNumber=40, bibleBookChapter=2, mepsLanguageWritten="T", mepsLanguageSpoken="T"
    )
    markers = item["markers"]["markers"]
    markers[0].update(startTime="00:00:02.1004", duration="00:00:04.8994")
    markers[1]["verseNumber"] = 1
    request_catalog.side_effect = [
        {"pub": "nwt", "files": {"T": {"MP3": [{"booknum": 40, "title": BOOK.title}]}}},
        reply(item, recording(40, 1, 1)),
    ]
    assert catalog.books(database, "T", active) == (BOOK,)
    first, third = catalog.chapters(database, "T", BOOK, active)
    assert (first.number, third.number, third.title, third.duration_ms) == (1, 3, BOOK.title, 17000)
    assert third.markers == (Marker(1, 2100, 7000), Marker(1, 7000, 12000), Marker(3, 12000, 17000))
    assert catalog.cached_chapters_state(database, "T", BOOK) == ((first, third), True)


def test_timing_language_follows_the_recording_when_written_and_spoken_codes_differ(
    database, request_catalog
):
    spoken, unrelated = recording(40, 1, 2), recording(40, 2, 2)
    spoken["markers"].update(mepsLanguageWritten="TPO", mepsLanguageSpoken="T")
    unrelated["markers"].update(mepsLanguageWritten="T", mepsLanguageSpoken="TPO")
    request_catalog.side_effect = [reply(spoken, unrelated)]
    first, second = catalog.chapters(database, "T", BOOK, active)
    assert first.markers and not second.markers


@pytest.mark.parametrize("bad", ["00:00:00.000", "00:60:00", None, True, "-1"])
def test_unusable_marker_does_not_create_a_false_verse_group(database, request_catalog, bad):
    item = recording(40, 1, 3)
    item["markers"]["markers"][1]["duration"] = bad
    request_catalog.side_effect = [reply(item)]
    (chapter,) = catalog.chapters(database, "T", BOOK, active)
    assert chapter.duration_ms and chapter.markers == ()


@pytest.mark.parametrize(
    "invalid",
    [
        {"pub": "other"},
        {"mimetype": "video/mp4"},
        {"booknum": 41},
        {"track": True},
        {"track": 0},
        {"duration": float("inf")},
        {"file": {"url": "https://example.org/audio.mp3"}},
        {"file": {"url": "https://example.jw.org/audio.mp3", "checksum": "invalid"}},
    ],
)
def test_invalid_track_rejects_the_entire_response(database, request_catalog, invalid):
    request_catalog.side_effect = [reply(recording(40, 1, 2), recording(40, 2, 2) | invalid)]
    with pytest.raises(ValueError):
        catalog.chapters(database, "T", BOOK, active)
    assert catalog.cached_chapters_state(database, "T", BOOK) == ((), False)


def test_unavailable_is_distinct_from_offline_and_does_not_fall_back(database, request_catalog):
    request_catalog.side_effect = [
        {},
        {"pub": "nwt", "files": {"E": {"MP3": [recording(40, 1, 2)]}}},
        OSError("offline"),
    ]
    assert catalog.books(database, "", active) == ()
    assert catalog.books(database, "AC", active) == ()
    assert catalog.chapters(database, "AC", BOOK, active) == ()
    with pytest.raises(OSError):
        catalog.books(database, "AC", active)
    assert [c.args[0]["langwritten"] for c in request_catalog.call_args_list] == ["AC"] * 3


def test_stale_cache_survives_failures_and_remains_due_for_retry(database, request_catalog, monkeypatch):
    now = 1_800_000_000
    monkeypatch.setattr(catalog, "time", lambda: now)
    index = catalog.books(database, "T", active)
    chapters = catalog.chapters(database, "T", BOOK, active)
    now += catalog.LIFETIME
    request_catalog.side_effect = [
        OSError("offline"),
        {},
        {"pub": "wrong", "files": {}},
        reply(recording(40, 1, 1)),
    ]
    assert catalog.cached_books_state(database, "T") == (index, False)
    assert catalog.cached_chapters_state(database, "T", BOOK) == (chapters, False)
    assert catalog.books(database, "T", active) == index
    assert catalog.chapters(database, "T", BOOK, active) == chapters
    assert catalog.books(database, "T", active) == index
    assert len(catalog.chapters(database, "T", BOOK, active)) == 1
    assert request_catalog.call_count == 6


def test_marker_revision_and_audio_replacement_are_independent(database, request_catalog):
    original = recording(40, 1, 2)
    revised = recording(40, 1, 2)
    revised["markers"]["markers"][0]["startTime"] = "00:00:01.999"
    revised["markers"]["hash"] = "new"
    replacement = recording(40, 1, 2)
    replacement["file"]["checksum"] = "a" * 32
    replacement["markers"] = None
    request_catalog.side_effect = [reply(original), reply(revised), reply(replacement)]
    (a,) = catalog.chapters(database, "T", BOOK, active)
    (b,) = catalog.chapters(database, "T", BOOK, active, refresh=True)
    assert a.checksum == b.checksum and a.markers != b.markers
    assert catalog.cached_chapters_state(database, "T", BOOK) == ((b,), True)
    (c,) = catalog.chapters(database, "T", BOOK, active, refresh=True)
    assert c.checksum != b.checksum and not c.markers
    assert catalog.cached_chapters_state(database, "T", BOOK) == ((c,), True)
    with closing(sqlite3.connect(database)) as db:
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_failed_write_rolls_back_recordings_and_markers(database, request_catalog):
    initial = catalog.chapters(database, "T", BOOK, active)
    with closing(sqlite3.connect(database)) as db:
        db.execute("""CREATE TRIGGER interrupt BEFORE INSERT ON bible_recordings WHEN NEW.chapter=2
            BEGIN SELECT RAISE(ABORT, 'interrupted'); END""")
    request_catalog.side_effect = [reply(recording(40, 1, 1), recording(40, 2, 1))]
    with pytest.raises(OSError):
        catalog.chapters(database, "T", BOOK, active, refresh=True)
    assert catalog.cached_chapters_state(database, "T", BOOK) == (initial, True)


def test_cancelled_refresh_does_not_publish_or_silently_return_stale_data(database, request_catalog):
    initial = catalog.books(database, "T", active)
    stop = Event()

    def cancel(params):
        stop.set()
        return catalog_reply(params, books=1)

    request_catalog.side_effect = cancel
    with pytest.raises(CancelledError):
        catalog.books(database, "T", stop.is_set, refresh=True)
    with pytest.raises(CancelledError):
        catalog.books(database, "T", stop.is_set)
    assert catalog.cached_books_state(database, "T") == (initial, True)


def test_concurrent_forced_refresh_shares_one_request(database, request_catalog):
    started, joined = Event(), Event()

    def fetch(params):
        started.set()
        assert joined.wait(5)
        return catalog_reply(params)

    class SharedResult(catalog.Future):
        def result(self, timeout=None):
            joined.set()
            return super().result(timeout)

    request_catalog.side_effect = fetch
    with patch.object(catalog, "Future", SharedResult), ThreadPoolExecutor(2) as pool:
        first = pool.submit(catalog.books, database, "T", active, refresh=True)
        assert started.wait(5)
        second = pool.submit(catalog.books, database, "T", active, refresh=True)
        assert first.result(5) == second.result(5)
    request_catalog.assert_called_once()


def test_renewal_is_targeted_and_never_borrows_another_track(request_catalog):
    item = recording(40, 3, 1)
    item["duration"] = 7.1000123
    request_catalog.side_effect = [reply(recording(40, 1, 2), item), reply(recording(40, 1, 2)), {}]
    link = bible.resolve("T", 40, 3)
    assert link and link.url == item["file"]["url"] and link.checksum == item["file"]["checksum"]
    assert link.duration_ticks == 71_000_123
    assert bible.resolve("T", 40, 3) is None
    assert bible.resolve("T", 40, 3) is None
    assert all(c.args[0]["booknum"] == 40 and c.args[0]["track"] == 3 for c in request_catalog.call_args_list)


def test_epub_availability_only_queries_the_requested_language_metadata(request_catalog):
    offer = {"pub": "nwt", "files": {"T": {"EPUB": [{"file": {"url": "https://example.jw.org/a.epub"}}]}}}
    request_catalog.side_effect = [offer, offer, {}]
    assert catalog.epub_available("T")
    assert not catalog.epub_available("AC")
    assert not catalog.epub_available("AC")
    assert all(
        c.args[0]["booknum"] == 0 and c.args[0]["fileformat"] == "EPUB"
        for c in request_catalog.call_args_list
    )
