"""A complete page set and its integrity index move into place together."""

import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import BinaryIO

from .limits import MAX_BYTES, MAX_PAGES, Cancelled, check, check_size
from .pdf import page_path


def digest(source: Path, cancelled: Cancelled, copy: BinaryIO | None = None) -> bytes:
    checksum = hashlib.sha256()
    size = 0
    with source.open("rb") as stream:
        while chunk := stream.read(256 * 1024):
            check(cancelled)
            size += len(chunk)
            check_size(size)
            checksum.update(chunk)
            if copy is not None:
                copy.write(chunk)
    check_size(size)
    return checksum.digest()


def index(directory: Path, identity: str, pages: tuple[Path, ...], cancelled: Cancelled) -> None:
    hashes = [(digest(path, cancelled),) for path in pages]
    with closing(sqlite3.connect(directory / "pages.sqlite3")) as db, db:
        db.execute("CREATE TABLE document (identity TEXT PRIMARY KEY, page_count INTEGER NOT NULL)")
        db.execute("INSERT INTO document VALUES (?, ?)", (identity, len(pages)))
        db.execute("CREATE TABLE pages (digest BLOB NOT NULL)")
        db.executemany("INSERT INTO pages VALUES (?)", hashes)


def cached(directory: Path, cancelled: Cancelled) -> tuple[Path, ...]:
    if directory.is_symlink() or directory.is_junction() or (directory.exists() and not directory.is_dir()):
        raise ValueError("Unsafe document cache directory")
    metadata = directory / "pages.sqlite3"
    if not metadata.is_file() or metadata.is_symlink() or metadata.stat().st_size > 1024**2:
        return ()
    try:
        with closing(sqlite3.connect(metadata.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            record = db.execute(
                "SELECT page_count FROM document WHERE identity=?", (directory.name,)
            ).fetchone()
            hashes = db.execute(
                "SELECT digest FROM pages ORDER BY rowid LIMIT ?", (MAX_PAGES + 1,)
            ).fetchall()
    except sqlite3.DatabaseError:
        return ()
    if not 0 < len(hashes) <= MAX_PAGES or record != (len(hashes),):
        return ()
    pages = []
    total = 0
    for number, (expected,) in enumerate(hashes, 1):
        check(cancelled)
        path = page_path(directory, number)
        if path.is_symlink() or not path.is_file():
            return ()
        size = path.stat().st_size
        total += size
        if not size or total > MAX_BYTES or digest(path, cancelled) != expected:
            return ()
        pages.append(path)
    return tuple(pages)
