"""Index verified files from the desktop store without touching external caches."""

import hashlib
import json
import os
import re
import stat
from collections.abc import Callable
from dataclasses import dataclass
from itertools import batched
from logging import getLogger
from pathlib import Path

from solin.core.media.cache import migrate_media_cache
from solin.core.media.catalog import MediaCatalog
from solin.core.media.publication_assets import image_filename


def _original_names(catalog: MediaCatalog) -> dict[str, str]:
    with catalog.connect() as db:
        return {
            digest: name
            for digest, name in db.execute("""
            SELECT json_extract(payload,'$.media_ref.asset_hash'),
                   json_extract(payload,'$.media_ref.publication_source.member')
              FROM meeting_origins
             WHERE json_type(payload,'$.media_ref.publication_source.member')='text'
             ORDER BY profile_id,context,node_id""")
        }


@dataclass(frozen=True, slots=True)
class _Sidecar:
    path: Path
    info: os.stat_result
    checksum: bytes
    filename: str
    title: str
    size: int

    def retire(self) -> None:
        current = self.path.lstat()
        if (
            os.path.samestat(current, self.info)
            and current.st_size == self.info.st_size
            and hashlib.sha256(self.path.read_bytes()).digest() == self.checksum
        ):
            self.path.unlink()


def _read_image(sidecar: Path, originals: dict[str, str]) -> _Sidecar:
    digest = sidecar.stem
    info = sidecar.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > 1024 * 1024:
        raise ValueError("Invalid image sidecar")
    raw = sidecar.read_bytes()
    data = json.loads(raw)
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("filename"), str)
        or not isinstance(data.get("title"), str)
    ):
        raise ValueError("Invalid image metadata")
    name = image_filename(data["filename"])
    extension = Path(name).suffix.lower()
    if Path(name).stem == digest and digest in originals:
        member = image_filename(originals[digest])
        if Path(member).suffix.lower() == extension:
            name = member
    image = sidecar.with_suffix(extension)
    try:
        binary = image.lstat()
    except FileNotFoundError:
        size = 0  # A manual deletion can leave only the stable filename.
    else:
        if not stat.S_ISREG(binary.st_mode) or not binary.st_size:
            raise ValueError("Invalid original")
        with image.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise ValueError("Unverified image")
        size = binary.st_size
    return _Sidecar(sidecar, info, hashlib.sha256(raw).digest(), name, data["title"], size)


def migrate_media(database: Path, cancelled: Callable[[], bool]) -> None:
    migrate_media_cache(database, cancelled)
    catalog = MediaCatalog(database)
    root = catalog.images
    if cancelled() or root.is_symlink() or root.is_junction() or not root.is_dir():
        return
    names = None
    files = (p for p in root.iterdir() if re.fullmatch(r"[a-f0-9]{64}\.json", p.name))
    for batch in batched(files, 64, strict=False):
        if names is None:
            names = _original_names(catalog)
        verified = []
        for path in batch:
            if cancelled():
                return
            try:
                verified.append(_read_image(path, names))
            except (OSError, ValueError, RecursionError):
                getLogger(__name__).warning(
                    "Preserved unverified image metadata %s", path.name, exc_info=True
                )
        if not verified:
            continue
        entries = catalog.register_images([(s.path.stem, s.filename, s.title, s.size) for s in verified])
        for source in verified:
            entry = entries[source.path.stem]
            if entry.filename == source.filename and entry.title == source.title:
                try:
                    source.retire()
                except OSError:
                    getLogger(__name__).warning(
                        "Could not retire migrated metadata %s", source.path.name, exc_info=True
                    )
