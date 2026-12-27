"""Blocking publication work. The Qt adapter submits bounded tasks and owns cancellation."""

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Event
from urllib.parse import urlsplit
from urllib.request import url2pathname
from zipfile import BadZipFile

from solin.core.jw.archive import open_archive
from solin.core.media.catalog import MediaCatalog
from solin.core.media.publication_assets import PublicationAssetLease, PublicationAssetStore
from solin.core.media.remote import valid_url

from ..ingest.resolve import cached_media
from . import images, publication
from .policy import DEFAULT_POLICY, MeetingContentPolicy, Operation
from .publication_content import read_week_cover
from .records import CoverUpdate, Edition, MeetingKey, Resolution, Snapshot, Source


@dataclass(frozen=True, slots=True)
class Prepared:
    status: str
    edition: Edition | None = None
    cover: CoverUpdate | None = None
    bindings: tuple[Resolution, ...] = ()
    missing: bool = False
    restored: bool = False


def _cover(directory: Path, content: bytes | None) -> str:
    if not content:
        return ""
    path = directory / (sha256(content).hexdigest() + ".img")
    if not path.is_file():
        directory.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=directory, delete_on_close=False) as file:
            file.write(content)
            file.close()
            Path(file.name).replace(path)
    return path.as_uri()


def _cached_cover(
    key: MeetingKey, revision: dict[str, str], root: Path, cache: Path, stop: Event
) -> CoverUpdate | None:
    checksum = revision.get("checksum")
    issue = revision.get("issue")
    pub = "mwb" if key.kind == "mwb" else "w"
    if not checksum or not issue or revision.get("pub") != pub or revision.get("language") != key.language:
        return None
    try:
        with open_archive(cache / "archives", (pub, key.language, issue), checksum, stop.is_set) as archive:
            image = read_week_cover(archive, key.day, key.kind == "mwb")
    except FileNotFoundError:
        return None
    if image is None:
        return None
    return CoverUpdate(checksum, image.member, _cover(root / "covers", image.content))


def prepare(
    key: MeetingKey,
    saved: Snapshot | None,
    database: Path,
    cache: Path,
    stop: Event,
    progress: Callable[[int], None],
    *,
    policy: MeetingContentPolicy = DEFAULT_POLICY,
    operation: Operation = Operation.MAINTAIN,
    assets: PublicationAssetLease | None = None,
) -> Prepared:
    root = database.parent
    images_store = assets or PublicationAssetStore(database)
    dependencies = list(saved.dependencies) if saved else []
    missing_cover = saved and saved.cover and not Path(url2pathname(urlsplit(saved.cover).path)).is_file()
    repair_cover = bool(
        key.kind in ("mwb", "wt")
        and dependencies
        and ("cover_member" not in dependencies[0] or missing_cover)
    )
    if (
        repair_cover
        and operation == Operation.MAINTAIN
        and saved
        and saved.complete
        and (cover_update := _cached_cover(key, dependencies[0], root, cache, stop))
    ):
        return Prepared("cover", cover=cover_update)
    update = operation == Operation.UPDATE
    recover = policy.auto_recover_images or operation == Operation.REPAIR
    assessment = images.Assessment((), False, False)
    if saved and not update:
        assessment = images.assess(saved, images_store, root, cache, stop, recover=recover)
        if assessment.bindings:
            return Prepared("bind", bindings=assessment.bindings, restored=assessment.restored)
        if operation == Operation.REPAIR and not assessment.missing:
            return Prepared("repaired", restored=assessment.restored)
        if assessment.missing and recover and not policy.auto_update:
            return Prepared("update_available", missing=True, restored=assessment.restored)
    monday = key.day - timedelta(days=key.day.weekday())
    needs_baseline = bool(saved and saved.complete and not saved.has_baseline)
    if needs_baseline and dependencies and operation == Operation.MAINTAIN:
        try:
            cached = publication.fetch(
                monday,
                key.kind,
                key.language,
                key.sign,
                images_store,
                stop.is_set,
                progress,
                cache=cache,
                dependencies=dependencies,
                force=True,
                cached_only=True,
            )
        except (OSError, ValueError, BadZipFile, sqlite3.Error):
            pass  # Let normal publication checks handle missing or expired packages.
        else:
            if cached.status == "ready" and cached.complete:
                return Prepared(
                    "baseline",
                    Edition(cached.title, cached.issue, "", cached.nodes, cached.dependencies, True),
                    restored=assessment.restored,
                )
    force = bool(
        saved
        and (
            update
            or needs_baseline
            or not saved.complete
            or missing_cover
            or repair_cover
            or (assessment.missing and recover)
        )
    )
    check_only = bool(saved and not policy.auto_update and not update)
    try:
        result = publication.fetch(
            monday,
            key.kind,
            key.language,
            key.sign,
            images_store,
            stop.is_set,
            progress,
            cache=cache,
            dependencies=dependencies,
            force=force,
            check_only=check_only,
        )
    except OSError:
        if not saved:
            raise
        # An offline check must still deliver local repairs and outstanding manual actions.
        return Prepared("offline", missing=assessment.missing, restored=assessment.restored)
    if result.status != "ready":
        return Prepared(result.status, missing=assessment.missing, restored=assessment.restored)
    cover = _cover(root / "covers", result.cover)
    return Prepared(
        "ready",
        Edition(result.title, result.issue, cover, result.nodes, result.dependencies, result.complete),
    )


def _resolution(source: Source, item: dict, preferred: int) -> Resolution | None:
    if not (url := item.get("url")) or not valid_url(url):
        return None
    return Resolution(
        source,
        url,
        item.get("thumbnail", ""),
        int(item.get("duration_ticks") or 0),
        item.get("title", ""),
        item.get("checksum", ""),
        preferred if source.media_type == "video" else 0,
    )


def video_download(
    catalog: MediaCatalog | None, key: MeetingKey, source: Source, preferred: int, stop: Event
) -> Resolution | str | None:
    """Keep an existing local copy, otherwise choose a fresh file for a new transfer."""
    if catalog and (path := catalog.cached_path(source.url)):
        return path
    if stop.is_set():
        return None
    try:
        item = publication.resolve(source.ref, key.language, key.sign, source.media_type, preferred)
    except (OSError, ValueError, TypeError):
        return None
    return _resolution(source, item, preferred)


def resolve(
    key: MeetingKey,
    sources: tuple[Source, ...],
    stop: Event,
    publish: Callable[[tuple[Resolution, ...]], None],
    preferred: int,
) -> None:
    results = []
    seen = {}
    batch_size = 1
    for source in sources:
        if stop.is_set():
            break
        ref = source.ref
        signature = (
            source.media_type,
            *(ref.get(k) for k in ("key_symbol", "track", "issue_tag", "meps_doc_id")),
        )
        if ref.get("book_number"):
            signature += (ref["book_number"], ref.get("language"), ref.get("meps_language"))
        if signature not in seen:
            try:
                seen[signature] = publication.resolve(
                    ref, key.language, key.sign, source.media_type, preferred
                )
            except (OSError, ValueError, TypeError):
                seen[signature] = {}
        if patch := _resolution(source, seen[signature], preferred):
            # Background artwork and duration repair must never switch a saved transfer.
            if valid_url(source.url) and patch.url != source.url:
                patch = replace(
                    patch, url=source.url, checksum=source.checksum, preferred_height=source.preferred_height
                )
            results.append(patch)
            if len(results) >= batch_size:
                publish(tuple(results))
                results.clear()
                batch_size = 3
    if results and not stop.is_set():
        publish(tuple(results))


def available(catalog: MediaCatalog, snapshot: Snapshot) -> dict[str, str]:
    return cached_media(
        catalog,
        (
            (s.url, s.checksum if s.ref.get("book_number") else "")
            for s in snapshot.sources
            if valid_url(s.url)
        ),
    )
