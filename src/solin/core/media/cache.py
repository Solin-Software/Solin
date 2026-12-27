"""Offline HTTP media shared by the profiles of one installation."""

import filecmp
import re
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import dataclass, field, replace
from logging import getLogger
from pathlib import Path

from .catalog import Asset, MediaCatalog, download_path
from .deletion import DeletionReason, FileIdentity, MediaDeletionError, MediaLease, delete_file
from .remote import is_remote, valid_url


class PlaybackLease(MediaLease):
    """Resolve remote downloads and protect local sources through decoder retirement."""

    def acquire(self, catalog: MediaCatalog | None, source: str, *, checksum: str = "") -> str:
        if not is_remote(source):
            self.pin(Path(source))
            return source
        try:
            local = catalog.resolve_download(source, checksum) if catalog else ""
        except (OSError, sqlite3.Error, ValueError):
            # An unavailable catalog cannot establish the requested recording's identity.
            local = ""
        if local:
            path = Path(local)
            self.pin(path)
            # A deletion may have completed between catalog lookup and admission.
            if path.is_file():
                return local
        self.release()
        return source


_NAME = re.compile(r"[a-f0-9]{64}\.(?:mp4|m4a|mp3|webm|ogg|opus|mov|aac|mkv|wav|flac|media)")
_PROFILE = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")


@dataclass(frozen=True, slots=True)
class CachedMedia(FileIdentity):
    title: str = field(default="", compare=False)
    url: str = field(default="", compare=False)
    media_type: str = field(default="", compare=False)


def _directory(path: Path) -> bool:
    return path.is_dir() and not path.is_symlink() and not path.is_junction()


def _item(path: Path) -> CachedMedia | None:
    if not _NAME.fullmatch(path.name):
        return None
    try:
        item = CachedMedia.capture(path)
    except MediaDeletionError as exc:
        if exc.reason in (DeletionReason.MISSING, DeletionReason.PROTECTED):
            return None
        raise
    return item if item.size else None


def _items(root: Path, cancelled: Callable[[], bool]) -> Iterator[CachedMedia]:
    if _directory(root):
        for path in root.iterdir():
            if cancelled():
                break
            if item := _item(path):
                yield item


def _local_paths(database: Path) -> set[Path]:
    with closing(sqlite3.connect(database.absolute().as_uri() + "?mode=ro", uri=True)) as db:
        return {
            Path(path)
            for (path,) in db.execute("SELECT DISTINCT path FROM media_nodes WHERE path<>''")
            if Path(path).is_absolute()
        }


def _adopt_downloads(database: Path, cancelled: Callable[[], bool]) -> None:
    """Adopt completed downloads only. Keep conflicts, local references and failed links."""
    old = database.parent / "profiles"
    if cancelled() or not _directory(old):
        return
    shared = MediaCatalog(database).downloads
    local = _local_paths(database)
    for profile in old.iterdir():
        if cancelled():
            return
        if not _PROFILE.fullmatch(profile.name) or not _directory(profile):
            continue
        for item in _items(profile / "media", cancelled):
            target = shared / item.path.name
            try:
                shared.mkdir(exist_ok=True)
                if not _directory(shared):
                    return
                try:
                    target.hardlink_to(item.path)
                except FileExistsError:
                    if not _item(target) or not filecmp.cmp(item.path, target, shallow=False):
                        continue
                if item.path not in local:
                    delete_file(item.path, expected=item)
            except OSError:
                getLogger(__name__).warning("Skipped unavailable offline media during upgrade", exc_info=True)


def migrate_media_cache(database: Path, cancelled: Callable[[], bool]) -> None:
    """Recover legacy files before the old trees and their URL mappings expire."""
    if cancelled():
        return
    _adopt_downloads(database, cancelled)
    catalog = MediaCatalog(database)
    root = catalog.downloads
    if cancelled() or (root.exists() and not _directory(root)):
        return
    existing = {row.basename: row for row in catalog.entries("download")}
    sources = None
    for item in _items(root, cancelled):
        row = existing.pop(item.path.name, None)
        if row and row.url and row.title and row.size == item.size:
            continue
        if sources is None:
            with catalog.connect() as db:
                sources = {}
                for url, title in db.execute(
                    """SELECT path,title FROM media_nodes WHERE path<>'' AND media_type IN ('audio','video')
                    ORDER BY profile_id,context,id"""
                ):
                    if valid_url(url):
                        sources.setdefault(download_path(root, url), (url, title))
        url, title = sources.get(item.path, ("", ""))
        if not row or row.size != item.size or (url and not row.url):
            catalog.record_download(item.path, item.size, url, title=title)
        elif title:
            catalog.fill_download_title(row.digest, title)
    if not cancelled():
        catalog.forget(
            "download", [entry.digest for entry in existing.values() if not (root / entry.basename).exists()]
        )


def _describe(path: Path, row: Asset) -> CachedMedia | None:
    if item := _item(path):
        return replace(
            item, title=row.title or row.filename or row.basename, url=row.url, media_type=row.media_type
        )
    return None


def published_download(catalog: MediaCatalog, path: Path) -> CachedMedia | None:
    """Apply the same identity checks to a single completed transfer as to a full scan."""
    if path.parent != catalog.downloads or not _directory(path.parent):
        return None
    row = catalog.get("download", path.stem)
    return _describe(path, row) if row and row.basename == path.name else None


def list_cached_media(database: Path, cancelled: Callable[[], bool]) -> list[CachedMedia]:
    catalog = MediaCatalog(database)
    root = catalog.downloads
    if not _directory(root):
        return []
    items = []
    for row in catalog.entries("download"):
        if cancelled():
            break
        if item := _describe(root / row.basename, row):
            items.append(item)
    return items


def delete_cached_media(database: Path, item: CachedMedia) -> bool:
    catalog = MediaCatalog(database)
    root = catalog.downloads

    def authorized() -> bool:
        return (
            item.path.parent == root
            and bool(_NAME.fullmatch(item.path.name))
            and item.size > 0
            and _directory(root)
            and item.path not in _local_paths(database)
        )

    try:
        delete_file(item.path, expected=item, authorize=authorized)
    except MediaDeletionError as exc:
        if exc.reason in (DeletionReason.PERMISSION_DENIED, DeletionReason.IO):
            raise
        return False
    try:
        catalog.forget("download", [item.path.stem])
    except sqlite3.Error:
        # The file is already gone. The next cache reconciliation retires orphaned rows.
        getLogger(__name__).warning("Could not retire deleted download", exc_info=True)
    return True
