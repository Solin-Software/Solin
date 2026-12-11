"""Resolve playlist covers on a dedicated media worker, then decode them in Qt Quick."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QObject, QUrl, Signal, Slot
from PySide6.QtGui import QImageReader

from solin.controllers.media_operation_coordinator import MediaOperationCoordinator
from solin.core.media.download_storage import completed_cached_path, is_remote_url
from solin.core.media.local_source import local_source_signature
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

    @property
    def has_local_source(self) -> bool:
        return any(source and not is_remote_url(source) for source in (self.source, self.artwork))

    @classmethod
    def from_media(cls, media: dict | None) -> CatalogCover | None:
        if not media:
            return None
        source = str(media.get("url") or "")
        artwork = str(media.get("thumbnail_url") or "")
        if not (source or artwork):
            return None
        return cls(str(media.get("id") or ""), source, str(media.get("type") or ""), artwork)


@dataclass(slots=True)
class _CoverRequest:
    cover: CatalogCover
    demanded: bool = False
    needs_lookup: bool = True
    operation_id: str = ""
    url: str = ""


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

    def refresh(self, key: str) -> None:
        """Recheck local covers and previous misses when a card needs them."""
        if not key:
            return
        request = self._requests.get(key)
        if request is not None and (not request.url or request.cover.has_local_source):
            request.needs_lookup = True
            self._schedule_lookup(key, request)

    def cleanup(self) -> None:
        for key in tuple(self._requests):
            self.discard(key)
        self._coordinator.shutdown(wait_ms=150)

    @Slot(str)
    def request(self, key: str) -> None:
        request = self._requests.get(key)
        if request is None:
            return
        request.demanded = True
        if request.url:
            self.ready.emit(key, request.url)
        self._schedule_lookup(key, request)

    def _schedule_lookup(self, key: str, request: _CoverRequest) -> None:
        if not request.demanded or not request.needs_lookup or request.operation_id:
            return
        operation_id = f"playlist-cover:{uuid4().hex}"
        request.operation_id = operation_id
        request.needs_lookup = False
        cover = request.cover
        thumbnails = self._thumbnails
        cache_dir = self._media_cache_dir

        def run(_progress, cancellation):
            if cancellation.is_set():
                return ""
            path = resolve_cover_path(cover, thumbnails, cache_dir)
            revision = local_source_signature(path) if path else ""
            if not revision:
                return ""
            url = QUrl.fromLocalFile(path)
            url.setQuery(f"{key}-{revision}")
            return url.toString()

        def commit(url: object) -> None:
            if request.operation_id != operation_id:
                return
            request.operation_id = ""
            if not isinstance(url, str):
                raise TypeError("Playlist cover lookup returned an invalid result")
            if request.needs_lookup:
                self._schedule_lookup(key, request)
                return
            if url != request.url:
                request.url = url
                self.ready.emit(key, url)

        def finish(*_args) -> None:
            if request.operation_id == operation_id:
                request.operation_id = ""
                if request.needs_lookup:
                    self._schedule_lookup(key, request)
                else:
                    request.needs_lookup = True

        if not self._coordinator.submit(MediaOperationSpec(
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
            request.demanded = False
            request.needs_lookup |= bool(request.operation_id)
            self._cancel(request)

    def _cancel(self, request: _CoverRequest) -> None:
        if request.operation_id:
            operation_id, request.operation_id = request.operation_id, ""
            self._coordinator.cancel(operation_id)


def resolve_cover_path(
    cover: CatalogCover, thumbnails: ThumbnailStore | None, cache_dir: Path,
) -> str:
    """Find a usable cached thumbnail or locally available artwork without downloading."""
    remote_artwork = cover.artwork if is_remote_url(cover.artwork) else ""
    if cover.artwork and not remote_artwork and QImageReader(cover.artwork).canRead():
        return cover.artwork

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

    for source in dict.fromkeys((remote_artwork, cover.source if cover.media_type == "image" else "")):
        if is_remote_url(source):
            try:
                source = completed_cached_path(source, cache_dir) or ""
            except (OSError, UnicodeError, ValueError):
                continue
        if source and QImageReader(source).canRead():
            return source
    return ""
