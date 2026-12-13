"""Blocking filesystem probe executed only by media-operation workers."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
import os
from pathlib import Path
import stat

from solin.core.media.download_storage import completed_cached_path, is_remote_url
from solin.core.media.local_source import source_signature_from_stat
from solin.core.media.thumbnail_store import read_thumbnail_source_signature


class ProbedMediaAvailability(StrEnum):
    AVAILABLE = "available"
    TEMPORARILY_UNAVAILABLE = "temporarily_unavailable"
    MISSING = "missing"


@dataclass(frozen=True, slots=True)
class MediaPresentationProbeRequest:
    source: str
    media_cache_dir: Path
    thumbnail_path: Path | None = None


@dataclass(frozen=True, slots=True)
class MediaPresentationProbeResult:
    availability: ProbedMediaAvailability
    local_path: str = ""
    cached: bool = False
    thumbnail_exists: bool = False
    thumbnail_source_signature: str = ""
    source_signature: str = ""
    error: str = ""

    def thumbnail_matches_source(self, expected_signature: str = "") -> bool:
        if expected_signature:
            return self.thumbnail_source_signature == expected_signature
        return not self.source_signature or self.thumbnail_source_signature == self.source_signature


def probe_media_presentation(
    request: MediaPresentationProbeRequest,
) -> MediaPresentationProbeResult:
    """Resolve local/cache/thumb state without touching any QObject or QPixmap."""

    thumbnail_exists = _is_regular_file(request.thumbnail_path)
    thumbnail_source_signature = (
        read_thumbnail_source_signature(request.thumbnail_path)
        if thumbnail_exists
        else ""
    )
    source = request.source
    if source.startswith("solin-part:"):  # a Part item: scenes, no file (core.playlists.part_items)
        return MediaPresentationProbeResult(
            ProbedMediaAvailability.AVAILABLE,
            thumbnail_exists=thumbnail_exists,
            thumbnail_source_signature=thumbnail_source_signature,
        )
    if not source:
        return MediaPresentationProbeResult(
            ProbedMediaAvailability.MISSING,
            thumbnail_exists=thumbnail_exists,
            thumbnail_source_signature=thumbnail_source_signature,
        )
    if is_remote_url(source):
        try:
            cached_path = completed_cached_path(source, request.media_cache_dir)
        except (OSError, UnicodeError, ValueError) as exc:
            return MediaPresentationProbeResult(
                ProbedMediaAvailability.AVAILABLE,
                thumbnail_exists=thumbnail_exists,
                thumbnail_source_signature=thumbnail_source_signature,
                error=str(exc),
            )
        return MediaPresentationProbeResult(
            ProbedMediaAvailability.AVAILABLE,
            local_path=cached_path or "",
            cached=cached_path is not None,
            thumbnail_exists=thumbnail_exists,
            thumbnail_source_signature=thumbnail_source_signature,
        )

    try:
        source_stat = os.stat(source)
    except FileNotFoundError:
        return MediaPresentationProbeResult(
            ProbedMediaAvailability.MISSING,
            thumbnail_exists=thumbnail_exists,
            thumbnail_source_signature=thumbnail_source_signature,
        )
    except OSError as exc:
        return MediaPresentationProbeResult(
            ProbedMediaAvailability.TEMPORARILY_UNAVAILABLE,
            thumbnail_exists=thumbnail_exists,
            thumbnail_source_signature=thumbnail_source_signature,
            error=str(exc),
        )
    if not stat.S_ISREG(source_stat.st_mode):
        return MediaPresentationProbeResult(
            ProbedMediaAvailability.MISSING,
            thumbnail_exists=thumbnail_exists,
            thumbnail_source_signature=thumbnail_source_signature,
        )
    return MediaPresentationProbeResult(
        ProbedMediaAvailability.AVAILABLE,
        local_path=os.path.abspath(source),
        thumbnail_exists=thumbnail_exists,
        thumbnail_source_signature=thumbnail_source_signature,
        source_signature=source_signature_from_stat(source_stat),
    )


def _is_regular_file(path: Path | None) -> bool:
    if path is None:
        return False
    try:
        return stat.S_ISREG(path.stat().st_mode)
    except OSError:
        return False
