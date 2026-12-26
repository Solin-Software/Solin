"""Atomic music editions, independent of profiles and downloaded files."""

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from itertools import groupby
from pathlib import Path
from threading import Event

from solin.core.jw.music import MusicCollection, MusicKey, MusicTrack, MusicVariant


def create_tables(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS music_collections (
            id INTEGER PRIMARY KEY,
            language TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('songs', 'clips')),
            video INTEGER NOT NULL CHECK (video IN (0, 1)),
            signing INTEGER NOT NULL CHECK (signing IN (0, 1)),
            title TEXT NOT NULL,
            fetched_at REAL NOT NULL,
            UNIQUE (language, kind, video, signing)
        ) STRICT
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS music_tracks (
            collection_id INTEGER NOT NULL REFERENCES music_collections(id) ON DELETE CASCADE,
            position INTEGER NOT NULL,
            track_key TEXT NOT NULL,
            title TEXT NOT NULL,
            duration_ms INTEGER NOT NULL CHECK (duration_ms >= 0),
            number INTEGER,
            thumbnail TEXT NOT NULL,
            PRIMARY KEY (collection_id, position),
            UNIQUE (collection_id, track_key)
        ) STRICT
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS music_variants (
            collection_id INTEGER NOT NULL,
            position INTEGER NOT NULL,
            height INTEGER NOT NULL CHECK (height >= 0),
            url TEXT NOT NULL,
            checksum TEXT NOT NULL,
            PRIMARY KEY (collection_id, position, height),
            FOREIGN KEY (collection_id, position)
                REFERENCES music_tracks(collection_id, position) ON DELETE CASCADE
        ) STRICT
    """)


def upgrade_to_v23(db: sqlite3.Connection) -> None:
    """Restore missing numbers only when the saved title and published source agree."""
    db.execute("""
        WITH sources(digest, url) AS (
            SELECT digest, url FROM media_assets WHERE family='download' AND url<>''
            UNION ALL SELECT digest, url FROM download_aliases
        ), songs AS (
            SELECT s.digest, t.title, min(t.number) AS number
            FROM sources s
            JOIN music_variants v ON v.url=s.url
            JOIN music_tracks t USING(collection_id, position)
            WHERE t.number IS NOT NULL
            GROUP BY s.digest, t.title
            HAVING min(t.number)=max(t.number)
        )
        UPDATE media_assets AS asset SET title=songs.number || '. ' || songs.title
        FROM songs
        WHERE asset.family='download' AND asset.digest=songs.digest AND asset.title=songs.title
    """)


def validate(db: sqlite3.Connection) -> None:
    db.execute("SELECT id,language,kind,video,signing,title,fetched_at FROM music_collections LIMIT 0")
    db.execute(
        "SELECT collection_id,position,track_key,title,duration_ms,number,thumbnail FROM music_tracks LIMIT 0"
    )
    db.execute("SELECT collection_id,position,height,url,checksum FROM music_variants LIMIT 0")


@dataclass(frozen=True, slots=True)
class Edition:
    collection: MusicCollection
    fetched_at: float


def read(database: Path, key: MusicKey) -> Edition | None:
    with closing(sqlite3.connect(database.absolute().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        row = db.execute(
            "SELECT id,title,fetched_at FROM music_collections WHERE language=? AND kind=? AND video=? AND signing=?",
            (key.language, key.kind, key.video, key.is_sign_language),
        ).fetchone()
        if row is None:
            return None
        records = db.execute(
            """SELECT position,track_key,title,duration_ms,number,thumbnail,height,url,checksum
            FROM music_tracks JOIN music_variants USING(collection_id,position)
            WHERE collection_id=? ORDER BY position,height""",
            (row[0],),
        )
        tracks = []
        for fields, variants in groupby(records, lambda result: result[:6]):
            files = tuple(MusicVariant(*v[6:]) for v in variants)
            _, track_key, title, duration, number, thumbnail = fields
            tracks.append(MusicTrack(track_key, title, duration, number, thumbnail, files))
        return Edition(MusicCollection(key, row[1], tuple(tracks)), row[2]) if tracks else None


def save(database: Path, edition: Edition, stop: Event) -> None:
    collection = edition.collection
    key = collection.key
    if not collection.tracks or any(not track.variants for track in collection.tracks):
        raise ValueError("Incomplete music catalog")
    with closing(sqlite3.connect(database.absolute().as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        if stop.is_set():
            return
        row = db.execute(
            """INSERT INTO music_collections(language,kind,video,signing,title,fetched_at) VALUES(?,?,?,?,?,?)
            ON CONFLICT(language,kind,video,signing) DO UPDATE SET
                title=excluded.title,fetched_at=excluded.fetched_at RETURNING id""",
            (key.language, key.kind, key.video, key.is_sign_language, collection.title, edition.fetched_at),
        ).fetchone()
        identity = row[0]
        db.execute("DELETE FROM music_tracks WHERE collection_id=?", (identity,))
        db.executemany(
            "INSERT INTO music_tracks(collection_id,position,track_key,title,duration_ms,number,thumbnail) VALUES(?,?,?,?,?,?,?)",
            (
                (identity, i, t.key, t.title, t.duration_ms, t.number, t.thumbnail_url)
                for i, t in enumerate(collection.tracks)
            ),
        )
        db.executemany(
            "INSERT INTO music_variants(collection_id,position,height,url,checksum) VALUES(?,?,?,?,?)",
            (
                (identity, i, v.height, v.url, v.checksum)
                for i, t in enumerate(collection.tracks)
                for v in t.variants
            ),
        )
        if stop.is_set():
            db.rollback()


def known_signing(database: Path, language: str) -> bool | None:
    """Recover the last successful classification if the language cache was cleared offline."""
    with closing(sqlite3.connect(database.absolute().as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute(
            "SELECT signing FROM music_collections WHERE language=? ORDER BY fetched_at DESC LIMIT 1",
            (language,),
        ).fetchone()
        return bool(row[0]) if row else None
