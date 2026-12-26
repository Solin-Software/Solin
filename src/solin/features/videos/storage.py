"""Atomic video sections, independent of profiles and downloaded files."""

import sqlite3
from contextlib import closing
from itertools import groupby
from pathlib import Path
from threading import Event

from solin.core.jw.videos import Video, VideoFile, VideoSection

from .catalog import Edition, entries


def create_tables(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS video_sections (
            id INTEGER PRIMARY KEY,
            language TEXT NOT NULL,
            section_key TEXT NOT NULL,
            position INTEGER NOT NULL,
            title TEXT NOT NULL,
            fetched_at REAL NOT NULL DEFAULT 0,
            UNIQUE (language, section_key)
        ) STRICT
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS video_items (
            section_id INTEGER NOT NULL REFERENCES video_sections(id) ON DELETE CASCADE,
            position INTEGER NOT NULL,
            video_key TEXT NOT NULL,
            title TEXT NOT NULL,
            duration_ms INTEGER NOT NULL CHECK (duration_ms >= 0),
            published INTEGER NOT NULL,
            thumbnail TEXT NOT NULL,
            PRIMARY KEY (section_id, position),
            UNIQUE (section_id, video_key)
        ) STRICT
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS video_files (
            section_id INTEGER NOT NULL,
            position INTEGER NOT NULL,
            height INTEGER NOT NULL CHECK (height >= 0),
            url TEXT NOT NULL,
            PRIMARY KEY (section_id, position, height),
            FOREIGN KEY (section_id, position)
                REFERENCES video_items(section_id, position) ON DELETE CASCADE
        ) STRICT
    """)


def validate(db: sqlite3.Connection) -> None:
    db.execute("SELECT id,language,section_key,position,title,fetched_at FROM video_sections LIMIT 0")
    db.execute(
        "SELECT section_id,position,video_key,title,duration_ms,published,thumbnail FROM video_items LIMIT 0"
    )
    db.execute("SELECT section_id,position,height,url FROM video_files LIMIT 0")


def read(database: Path, language: str, stop: Event) -> tuple[Edition, ...]:
    """Every listed section in published order, including those never downloaded."""
    editions = []
    with closing(sqlite3.connect(database.absolute().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        for identity, section, name, fetched_at in db.execute(
            "SELECT id,section_key,title,fetched_at FROM video_sections WHERE language=? ORDER BY position",
            (language,),
        ).fetchall():
            if stop.is_set():
                break
            records = db.execute(
                """SELECT position,video_key,title,duration_ms,published,thumbnail,height,url
                FROM video_items JOIN video_files USING(section_id,position)
                WHERE section_id=? ORDER BY position,height""",
                (identity,),
            )
            items = [
                Video(key, title, duration, published, thumbnail, tuple(VideoFile(*row[6:]) for row in files))
                for (_, key, title, duration, published, thumbnail), files in groupby(
                    records, lambda row: row[:6]
                )
            ]
            editions.append(Edition(VideoSection(section, name), entries(items), fetched_at))
    return tuple(editions)


def save_index(database: Path, language: str, sections: tuple[VideoSection, ...], stop: Event) -> None:
    """Publish the current list first, so an interrupted download resumes at the missing sections."""
    with closing(sqlite3.connect(database.absolute().as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        if stop.is_set():
            return
        listed = {section.key for section in sections}
        saved = db.execute(
            "SELECT id,section_key FROM video_sections WHERE language=?", (language,)
        ).fetchall()
        db.executemany(
            "DELETE FROM video_sections WHERE id=?",
            [(identity,) for identity, key in saved if key not in listed],
        )
        db.executemany(
            """INSERT INTO video_sections(language,section_key,position,title) VALUES(?,?,?,?)
            ON CONFLICT(language,section_key) DO UPDATE SET position=excluded.position,title=excluded.title""",
            [(language, section.key, i, section.title) for i, section in enumerate(sections)],
        )


def save_section(database: Path, language: str, edition: Edition, stop: Event) -> None:
    with closing(sqlite3.connect(database.absolute().as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        if stop.is_set():
            return
        row = db.execute(
            "UPDATE video_sections SET fetched_at=? WHERE language=? AND section_key=? RETURNING id",
            (edition.fetched_at, language, edition.section.key),
        ).fetchone()
        if row is None:
            raise sqlite3.IntegrityError("Unlisted video section")
        identity = row[0]
        db.execute("DELETE FROM video_items WHERE section_id=?", (identity,))
        videos = [entry.video for entry in edition.entries]
        db.executemany(
            "INSERT INTO video_items(section_id,position,video_key,title,duration_ms,published,thumbnail) VALUES(?,?,?,?,?,?,?)",
            (
                (identity, i, v.key, v.title, v.duration_ms, v.published, v.thumbnail_url)
                for i, v in enumerate(videos)
            ),
        )
        db.executemany(
            "INSERT INTO video_files(section_id,position,height,url) VALUES(?,?,?,?)",
            ((identity, i, file.height, file.url) for i, v in enumerate(videos) for file in v.files),
        )
        if stop.is_set():
            db.rollback()
