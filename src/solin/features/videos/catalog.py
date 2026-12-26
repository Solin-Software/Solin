"""Video catalog policy. Each section is an independent edition."""

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from uuid import uuid4

from solin.core.jw import videos
from solin.core.jw.meps import lang_to_meps
from solin.core.jw.quality import choose_height
from solin.core.jw.videos import Video, VideoSection

from ..library.matching import search_key
from ..media_tree.details import MediaDetails
from ..media_tree.domain import Node

LIFETIME = 12 * 3600
_IDENTITY = re.compile(
    r"(?:pub-([^_]+)|docid-([0-9]{1,12}))_[^_]+(?:_([0-9]{6}|[0-9]{8}))?_(?:([0-9]{1,8})|x)_VIDEO"
)


@dataclass(frozen=True, slots=True)
class Entry:
    video: Video
    search: str
    order: tuple[int, str, str]  # Newest first, then stable by title and identity


@dataclass(frozen=True, slots=True)
class Edition:
    """Entries in display order. A zero timestamp marks a listed section never downloaded."""

    section: VideoSection
    entries: tuple[Entry, ...] = field(repr=False)
    fetched_at: float

    def fresh(self, now: float) -> bool:
        return 0 <= now - self.fetched_at < LIFETIME


def entries(items: Iterable[Video]) -> tuple[Entry, ...]:
    """Prepare matching and order on the worker, once per edition."""
    result = []
    for video in items:
        search = search_key(video.title)
        result.append(Entry(video, search, (-video.published, search, video.key)))
    return tuple(sorted(result, key=lambda entry: entry.order))


def merge(editions: Iterable[Edition], latest: Iterable[Entry]) -> tuple[Entry, ...]:
    """Every distinct video. Audio descriptions repeat other titles and stay in their own section."""
    found = {entry.video.key: entry for entry in latest}
    for edition in editions:
        if edition.section.key != videos.AUDIO_DESCRIPTIONS:
            found.update((entry.video.key, entry) for entry in edition.entries)
    return tuple(sorted(found.values(), key=lambda entry: entry.order))


def matching(items: tuple[Entry, ...], query: str) -> tuple[Entry, ...]:
    terms = search_key(query).split()
    if not terms:
        return items
    return tuple(entry for entry in items if all(term in entry.search for term in terms))


def node(video: Video, language: str, quality: int) -> Node:
    """Capture one new occurrence at the selected quality."""
    height = choose_height((file.height for file in video.files), quality)
    url = next(file.url for file in video.files if file.height == height)
    symbol, document, issue, track = "", "", "", ""
    if identity := _IDENTITY.fullmatch(video.key):
        symbol, document, issue, track = (value or "" for value in identity.groups())
    return Node(
        uuid4().hex,
        "media",
        video.title,
        path=url,
        media_type="video",
        duration=video.duration_ms,
        artwork=video.thumbnail_url,
        details=MediaDetails(
            key_symbol=symbol,
            track=int(track or 0),
            # Publications store monthly issues with an empty day.
            issue_tag=int(issue.ljust(8, "0")) if issue else 0,
            doc_id=int(document or 0),
            language=language,
            meps_language=lang_to_meps(language),
            base_duration_ticks=video.duration_ms * 10_000,
            source_url=url,
        ),
    )
