"""Publish extracted files by content and reclaim unreferenced binaries before activation."""

import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import file_digest, sha256
from pathlib import Path
from shutil import rmtree
from threading import Event
from uuid import uuid4

from solin.core.media.catalog import MediaCatalog

# A device writes here directly, before promotion.
STAGE_PREFIX = "receive-"
_RENDER_PREFIX = "render-"
_STAGE = re.compile(rf"(?:{STAGE_PREFIX}|{_RENDER_PREFIX})[a-f0-9]{{32}}")
_MANAGED = re.compile(r"[a-f0-9]{64}\.[a-z0-9]{1,12}")


@contextmanager
def render_stage(directory: Path) -> Iterator[Path]:
    """Start a private render that startup can reclaim after a forced exit."""
    stage = directory.resolve() / f"{_RENDER_PREFIX}{uuid4().hex}"
    stage.mkdir(mode=0o700, parents=True)
    try:
        yield stage
    finally:
        rmtree(stage, ignore_errors=True)


def promote_asset(value: str, stage: Path, stop: Event) -> str:
    if not value or not (path := Path(value)).is_absolute():
        return value
    # Archives and publications return canonical paths, including expanded Windows aliases.
    directory = stage.resolve()
    if not (path.is_relative_to(stage) or path.is_relative_to(directory)):
        return value
    path = path.resolve(strict=True)
    if not path.is_relative_to(directory):
        raise ValueError("Invalid staged path")
    digest = sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            if stop.is_set():
                raise InterruptedError
            digest.update(chunk)
    target = directory.parent / "assets" / (digest.hexdigest() + path.suffix.lower())
    if not _MANAGED.fullmatch(target.name) or target.parent.is_symlink() or target.parent.is_junction():
        raise ValueError("Invalid managed asset")
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        path.replace(target)
    elif target.is_symlink() or not target.is_file() or target.stat().st_size != path.stat().st_size:
        raise ValueError("Inconsistent managed asset")
    return str(target)


def collect(database: Path) -> None:
    """Only the single-instance startup worker may sweep, before readers or writers exist."""
    media = database.parent / "playlist_media"
    if not media.is_dir() or media.is_symlink() or media.is_junction():
        return
    for stage in media.iterdir():
        if _STAGE.fullmatch(stage.name) and not (stage.is_symlink() or stage.is_junction()):
            rmtree(stage, ignore_errors=True)
    folder = media / "assets"
    if not folder.is_dir() or folder.is_symlink() or folder.is_junction():
        return
    paths = {
        p.name: p
        for p in folder.iterdir()
        if _MANAGED.fullmatch(p.name) and not p.is_symlink() and p.is_file()
    }
    if not paths:
        return
    with MediaCatalog(database).connect(readonly=True) as db:
        _retain(db, paths)
    for path in paths.values():
        with path.open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != path.stem:
                continue
        path.unlink(missing_ok=True)


def _retain(db: sqlite3.Connection, paths: dict[str, Path]) -> None:
    # An image may have been reused by a different profile or by an inactive scene.
    for (value,) in db.execute("""
        SELECT path FROM media_nodes UNION ALL SELECT artwork FROM media_nodes
        UNION ALL SELECT j.atom FROM scene_collections,json_tree(document) AS j WHERE j.type='text'
        UNION ALL SELECT j.atom FROM meetings,json_tree(canonical) AS j WHERE j.type='text'
        """):
        if value:
            paths.pop(Path(value).name.lower(), None)
