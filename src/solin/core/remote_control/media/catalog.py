"""A public catalog and its private playback and artwork indexes, published together."""

from dataclasses import dataclass, field
from hashlib import sha256
from json import dumps

from .contracts import CatalogCollection, ProjectionOrigin, ProjectionQueueItem
from .thumbnails import ThumbnailSource


def public_id(*parts: str) -> str:
    """Occurrence keys can include arbitrary imported paths, URLs and delimiters."""
    return sha256(dumps(parts, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Selection[Track]:
    tracks: tuple[Track, ...]
    key: str


@dataclass(slots=True)
class CatalogBuild[Track]:
    """Created by a single worker. Readers only see a completed build."""

    collections: list[CatalogCollection] = field(default_factory=list)
    revisions: dict[str, int] = field(default_factory=dict)
    selections: dict[ProjectionOrigin, Selection[Track] | None] = field(default_factory=dict)
    occurrences: dict[tuple[str, str], ProjectionQueueItem] = field(default_factory=dict)
    thumbnails: dict[tuple[str, str, str], ThumbnailSource] = field(default_factory=dict)
