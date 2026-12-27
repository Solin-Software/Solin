"""Profile-independent NWT MP3 snapshots. Only the current recording owns its timings."""

import sqlite3
from collections import defaultdict
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from solin.core.jw.archive import Cancelled, check
from solin.core.jw.bible import Recording, Timing
from solin.core.jw.transport import validate_url


def create_tables(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS bible_books (
            language TEXT NOT NULL,
            book INTEGER NOT NULL CHECK (book BETWEEN 1 AND 66),
            title TEXT NOT NULL CHECK (title <> ''),
            fetched_at REAL NOT NULL,
            PRIMARY KEY (language, book)
        ) STRICT
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS bible_recordings (
            id INTEGER PRIMARY KEY,
            language TEXT NOT NULL,
            book INTEGER NOT NULL CHECK (book BETWEEN 1 AND 66),
            chapter INTEGER NOT NULL CHECK (chapter BETWEEN 1 AND 150),
            url TEXT NOT NULL,
            checksum TEXT NOT NULL,
            size INTEGER NOT NULL CHECK (size >= 0),
            duration_ms INTEGER NOT NULL CHECK (duration_ms > 0),
            marker_hash TEXT NOT NULL,
            fetched_at REAL NOT NULL,
            UNIQUE (language, book, chapter)
        ) STRICT
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS bible_markers (
            recording_id INTEGER NOT NULL REFERENCES bible_recordings(id) ON DELETE CASCADE,
            position INTEGER NOT NULL CHECK (position >= 0),
            verse INTEGER NOT NULL CHECK (verse BETWEEN 0 AND 999),
            start_ms INTEGER NOT NULL CHECK (start_ms >= 0),
            end_ms INTEGER NOT NULL CHECK (end_ms > start_ms),
            PRIMARY KEY (recording_id, position)
        ) STRICT
    """)


def validate(db: sqlite3.Connection) -> None:
    db.execute("SELECT language,book,title,fetched_at FROM bible_books LIMIT 0")
    db.execute(
        "SELECT id,language,book,chapter,url,checksum,size,duration_ms,marker_hash,fetched_at "
        "FROM bible_recordings LIMIT 0"
    )
    db.execute("SELECT recording_id,position,verse,start_ms,end_ms FROM bible_markers LIMIT 0")


@contextmanager
def _snapshot(database: Path, cancelled: Cancelled | None = None) -> Iterator[sqlite3.Connection]:
    mode = "rw" if cancelled is not None else "ro"
    try:
        with closing(sqlite3.connect(database.absolute().as_uri() + "?mode=" + mode, uri=True)) as db, db:
            if cancelled is None:
                db.execute("BEGIN")
            else:
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("BEGIN IMMEDIATE")
                check(cancelled)
            yield db
            if cancelled is not None:
                check(cancelled)
    except sqlite3.Error as exc:
        raise OSError("Could not access Bible catalog") from exc


def read_books(database: Path, language: str) -> tuple[float, tuple[tuple[int, str], ...]]:
    with _snapshot(database) as db:
        rows = db.execute(
            "SELECT book,title,fetched_at FROM bible_books WHERE language=? ORDER BY book", (language,)
        ).fetchall()
    return (rows[0][2] if rows else 0, tuple((book, title) for book, title, _ in rows))


def save_books(
    database: Path, language: str, books: tuple[tuple[int, str], ...], fetched_at: float, cancelled: Cancelled
) -> None:
    with _snapshot(database, cancelled) as db:
        db.execute("DELETE FROM bible_books WHERE language=?", (language,))
        db.executemany(
            "INSERT INTO bible_books(language,book,title,fetched_at) VALUES(?,?,?,?)",
            ((language, book, title, fetched_at) for book, title in books),
        )


def read_chapters(database: Path, language: str, book: int) -> tuple[float, tuple[Recording, ...]]:
    timings: dict[int, list[Timing]] = defaultdict(list)
    with _snapshot(database) as db:
        rows = db.execute(
            """SELECT id,chapter,url,checksum,size,duration_ms,marker_hash,fetched_at
            FROM bible_recordings WHERE language=? AND book=? ORDER BY chapter""",
            (language, book),
        ).fetchall()
        if not rows:
            return 0, ()
        for identity, verse, start, end in db.execute(
            """SELECT recording_id,verse,start_ms,end_ms FROM bible_recordings
            JOIN bible_markers ON recording_id=id WHERE language=? AND book=? ORDER BY chapter,position""",
            (language, book),
        ):
            timings[identity].append((verse, start, end))
    recordings = []
    for identity, number, url, checksum, size, duration, marker_hash, _ in rows:
        validate_url(url)
        recordings.append(
            Recording(number, url, checksum, size, duration, marker_hash, tuple(timings[identity]))
        )
    return rows[0][-1], tuple(recordings)


def save_chapters(
    database: Path,
    language: str,
    book: int,
    recordings: tuple[Recording, ...],
    fetched_at: float,
    cancelled: Cancelled,
) -> None:
    # A marker revision can change independently of the MP3 checksum or CDN URL.
    with _snapshot(database, cancelled) as db:
        db.execute("DELETE FROM bible_recordings WHERE language=? AND book=?", (language, book))
        for r in recordings:
            check(cancelled)
            identity = db.execute(
                """INSERT INTO bible_recordings
                (language,book,chapter,url,checksum,size,duration_ms,marker_hash,fetched_at)
                VALUES(?,?,?,?,?,?,?,?,?)""",
                (
                    language,
                    book,
                    r.number,
                    r.url,
                    r.checksum,
                    r.size,
                    r.duration_ms,
                    r.marker_hash,
                    fetched_at,
                ),
            ).lastrowid
            db.executemany(
                "INSERT INTO bible_markers(recording_id,position,verse,start_ms,end_ms) VALUES(?,?,?,?,?)",
                ((identity, position, *timing) for position, timing in enumerate(r.timings)),
            )
