"""Worker-owned, offline publication inspection and transactional staging."""

import hashlib
import os
import shutil
import sqlite3
import stat
from collections.abc import Collection, Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import mkdtemp
from typing import BinaryIO, TypedDict

from solin.core.media.catalog import media_type
from solin.core.media.publication_assets import image_filename

from .archive import Archive, Cancelled, check, database, local_archive
from .jwpub_catalog import JwpubCatalog, JwpubMedia, MediaType, read_catalog


class PublicationItem(TypedDict):
    source_item_id: str
    title: str
    title_pending: bool
    url: str
    type: MediaType
    key_symbol: str | None
    track: int | None
    issue_tag: int | None
    doc_id: int | None
    meps_language: int
    language: str


class SourceChanged(ValueError):
    """The selected path no longer identifies the inspected bytes."""


def _identity(info: os.stat_result) -> tuple[int, ...]:
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Expected a regular publication file")
    # Windows stat and fstat disagree on ctime. Both expose the same birth time.
    return (
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mtime_ns,
        getattr(info, "st_birthtime_ns", info.st_ctime_ns),
    )


def _digest(source: BinaryIO, cancelled: Cancelled) -> bytes:
    digest = hashlib.sha256()
    while chunk := source.read(256 * 1024):
        check(cancelled)
        digest.update(chunk)
    return digest.digest()


def _suffix(media: JwpubMedia) -> str:
    suffix = Path(media.member_path).suffix.lower()
    if media.media_type == "image":
        image_filename(media.member_path)
        return {".jpeg": ".jpg", ".tif": ".tiff"}.get(suffix, suffix)
    if media_type(suffix) != media.media_type:
        raise ValueError("Invalid embedded media extension")
    return suffix


class Publication:
    """Use sequentially on a worker. Until release, close rolls back even a completed batch."""

    def __init__(self, archive: Archive, catalog: JwpubCatalog, identity: tuple[int, ...], digest: bytes):
        self.catalog = catalog
        self._archive = archive
        self._source = Path(catalog.source_path)
        self._identity = identity
        self._digest = digest
        self._media = {m.id: m for doc in catalog.documents for m in doc.media}
        self._pending = ExitStack()

    def validate(self, *, content: bool = True) -> None:
        check(self._archive.cancelled)
        try:
            if _identity(self._source.stat()) != self._identity:
                raise SourceChanged()
            if content:
                with self._source.open("rb") as stream:
                    if (
                        _identity(os.fstat(stream.fileno())) != self._identity
                        or _digest(stream, self._archive.cancelled) != self._digest
                    ):
                        raise SourceChanged()
                self.validate(content=False)
        except OSError as exc:
            raise SourceChanged() from exc

    def preview(self, media_id: str) -> bytes | None:
        self.validate(content=False)
        return self._archive.image(self._media[media_id].preview_member_path)

    def prepare(self, selected: Collection[str], staging: Path) -> tuple[PublicationItem, ...]:
        ids = set(selected)
        if ids - self._media.keys():
            raise ValueError("Unknown publication media")
        self.validate()
        self._pending.close()
        resources: dict[str, str] = {}
        items: list[PublicationItem] = []
        directory = None
        with ExitStack() as rollback:
            for key, media in self._media.items():
                check(self._archive.cancelled)
                if key not in ids:
                    continue
                member = media.member_path
                if member and member not in resources:
                    suffix = _suffix(media)
                    if directory is None:
                        staging.mkdir(parents=True, exist_ok=True)
                        if staging.is_symlink() or staging.is_junction():
                            raise ValueError("Unsafe publication staging directory")
                        directory = Path(mkdtemp(dir=staging, prefix="jwpub-"))
                        rollback.callback(shutil.rmtree, directory)
                    part = directory / "media.part"
                    digest = self._archive.extract(member, part)
                    target = directory / (digest + suffix)
                    if target.exists():
                        part.unlink()
                    else:
                        part.rename(target)
                    resources[member] = str(target)
                items.append(
                    PublicationItem(
                        source_item_id=key,
                        title=media.title,
                        title_pending=media.title_pending,
                        url=resources.get(member, ""),
                        type=media.media_type,
                        key_symbol=media.key_symbol or None,
                        track=media.track or None,
                        issue_tag=media.issue_tag or None,
                        doc_id=media.doc_id or None,
                        meps_language=media.meps_language,
                        language=media.language,
                    )
                )
            self.validate()
            self._pending = rollback.pop_all()
        return tuple(items)

    def release(self) -> None:
        """Transfer the completed batch to the insertion owner without filesystem I/O."""
        self._pending.pop_all()

    def rollback(self) -> None:
        self._pending.close()


@contextmanager
def open_publication(path: Path, language: str, cancelled: Cancelled) -> Iterator[Publication]:
    path = path.expanduser().absolute()
    check(cancelled)
    identity = _identity(path.stat())
    with ExitStack() as stack:
        with path.open("rb") as source:
            if _identity(os.fstat(source.fileno())) != identity:
                raise SourceChanged()
            digest = _digest(source, cancelled)
            archive, manifest = stack.enter_context(local_archive(source, cancelled))
        with database(archive) as connection:
            connection.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_VIEW, False)
            catalog = read_catalog(
                connection,
                manifest,
                str(path),
                language,
                {m.filename for m in archive.contents.infolist() if not m.is_dir()},
                lambda: check(cancelled),
            )
        publication = Publication(archive, catalog, identity, digest)
        stack.callback(publication.rollback)
        publication.validate()
        yield publication
