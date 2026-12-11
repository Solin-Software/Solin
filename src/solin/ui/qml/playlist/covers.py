"""Resolve playlist covers on a dedicated media worker, then decode them in Qt Quick."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QObject, QUrl, Signal, Slot
from PySide6.QtGui import QImageReader

from solin.controllers.media_operation_coordinator import MediaOperationCoordinator
from solin.core.media.download_storage import completed_cached_path, is_remote_url
from solin.core.media.operations import MediaOperationPresentation, MediaOperationSpec
from solin.core.media.presentation_probe import MediaPresentationProbeRequest, probe_media_presentation
from solin.core.media.thumbnail_identity import thumbnail_source_fingerprint, thumbnail_storage_id
from solin.core.media.thumbnail_store import ThumbnailStore


@dataclass(frozen=True, slots=True)
class CatalogCover:
    media_id: str
    source: str
    media_type: str
    artwork: str
    source_revision: tuple[int, int, int] | None = None

    @classmethod
    def from_media(cls, media: dict | None, *, track_source: bool = False) -> CatalogCover | None:
        if not media:
            return None
        source = str(media.get("url") or "")
        artwork = str(media.get("thumbnail_url") or "")
        if not (source or artwork):
            return None
        return cls(
            str(media.get("id") or ""), source, str(media.get("type") or ""), artwork,
            _local_revision(artwork or source) if track_source else None,
        )


def _local_revision(source: str) -> tuple[int, int, int] | None:
    if is_remote_url(source):
        return None
    try:
        info = Path(source).stat()
    except (OSError, ValueError):
        return None
    return info.st_ino, info.st_mtime_ns, info.st_size


@dataclass(slots=True)
class _CoverRequest:
    cover: CatalogCover
    operation_id: str = ""
    url: str | None = None


class PlaylistCoverLoader(QObject):
    """Keep only cover descriptors and resolved URLs on the GUI thread."""

    ready = Signal(str, str)

    def __init__(
        self,
        thumbnails: ThumbnailStore | None,
        media_cache_dir: Path,
        parent: QObject,
    ):
        super().__init__(parent)
        self._coordinator = MediaOperationCoordinator(max_workers=1, parent=self)
        self._thumbnails = thumbnails
        self._media_cache_dir = media_cache_dir
        self._requests: dict[str, _CoverRequest] = {}

    def add(self, cover: CatalogCover | None) -> str:
        if cover is None:
            return ""
        key = uuid4().hex
        self._requests[key] = _CoverRequest(cover)
        return key

    def discard(self, key: str) -> None:
        request = self._requests.pop(key, None)
        if request is not None:
            self._cancel(request)

    def unresolved(self, key: str) -> bool:
        request = self._requests.get(key)
        return request is not None and request.url == ""

    def cleanup(self) -> None:
        for key in tuple(self._requests):
            self.discard(key)
        self._coordinator.shutdown(wait_ms=150)

    @Slot(str)
    def request(self, key: str) -> None:
        request = self._requests.get(key)
        coordinator = self._coordinator
        if request is None or request.operation_id:
            return
        if request.url is not None:
            self.ready.emit(key, request.url)
            return

        operation_id = f"playlist-cover:{uuid4().hex}"
        request.operation_id = operation_id
        cover = request.cover
        thumbnails = self._thumbnails
        cache_dir = self._media_cache_dir

        def run(_progress, cancellation):
            return "" if cancellation.is_set() else resolve_cover_path(cover, thumbnails, cache_dir)

        def commit(path: object) -> None:
            if request.operation_id != operation_id:
                return
            request.operation_id = ""
            url = QUrl.fromLocalFile(path) if isinstance(path, str) and path else QUrl()
            if not url.isEmpty():
                url.setQuery(key)
            request.url = url.toString()
            self.ready.emit(key, request.url)

        def finish(*_args) -> None:
            if request.operation_id == operation_id:
                request.operation_id = ""

        if not coordinator.submit(MediaOperationSpec(
            operation_id=operation_id,
            scope_id="playlist-catalog",
            operation_type="playlist_cover_lookup",
            conflict_key=operation_id,
            presentation=MediaOperationPresentation.BACKGROUND,
            runner=run,
            commit=commit,
            failed=finish,
            cancelled=finish,
            priority=-70,
        )):
            finish()

    @Slot(str)
    def release(self, key: str) -> None:
        request = self._requests.get(key)
        if request is not None:
            self._cancel(request)

    def _cancel(self, request: _CoverRequest) -> None:
        if request.operation_id:
            operation_id, request.operation_id = request.operation_id, ""
            self._coordinator.cancel(operation_id)


def resolve_cover_path(
    cover: CatalogCover, thumbnails: ThumbnailStore | None, cache_dir: Path,
) -> str:
    """Find a usable cached thumbnail or locally available artwork without downloading."""
    storage_id = thumbnail_storage_id(cover.media_id, cover.source)
    if thumbnails is not None and storage_id:
        try:
            cache_path = thumbnails.path(storage_id)
        except ValueError:
            cache_path = None
        if cache_path is not None:
            probe = probe_media_presentation(MediaPresentationProbeRequest(cover.source, cache_dir, cache_path))
            expected = thumbnail_source_fingerprint(cover.artwork) if cover.artwork else ""
            if (probe.thumbnail_exists and probe.thumbnail_matches_source(expected)
                    and QImageReader(str(cache_path)).canRead()):
                return str(cache_path)

    for source in dict.fromkeys((cover.artwork, cover.source if cover.media_type == "image" else "")):
        if is_remote_url(source):
            try:
                source = completed_cached_path(source, cache_dir) or ""
            except (OSError, UnicodeError, ValueError):
                continue
        if source and QImageReader(source).canRead():
            return source
    return ""
