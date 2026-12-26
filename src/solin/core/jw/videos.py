"""Immutable JW.org video sections for a single language."""

import re
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from logging import getLogger
from threading import Event

from . import payload
from .quality import label_height
from .transport import read_json

AUDIO_DESCRIPTIONS = "VODAudioDescriptions"
_INDEX = "VideoOnDemand"
_LATEST = "LatestVideos"
# Aggregated sections can silently stop at 700 distinct videos. Leaf categories advertise pagination.
_SUSPECT = 500
_CONCURRENCY = 3
_MAX_PAGES = 32
_NAME = re.compile(r"[A-Za-z0-9_-]+")
_VIDEO_KEY = re.compile(r"(?:pub|docid)-[^\s/]+_VIDEO")
_FORMATS = frozenset({"video/mp4", "video/x-m4v"})


@dataclass(frozen=True, slots=True)
class VideoFile:
    """Advertised resolution in pixels, or zero when the label is unknown."""

    height: int
    url: str


@dataclass(frozen=True, slots=True)
class Video:
    """JW natural key and display metadata, with files in ascending height order."""

    key: str
    title: str
    duration_ms: int
    published: int  # Unix seconds, or zero when unknown
    thumbnail_url: str
    files: tuple[VideoFile, ...]


@dataclass(frozen=True, slots=True)
class VideoSection:
    key: str
    title: str


def fetch_sections(language: str) -> tuple[VideoSection, ...]:
    """Top-level sections in published order. A language without videos is not an empty catalog."""
    sections: dict[str, VideoSection] = {}
    for row in payload.rows(_response(language, _INDEX)["category"].get("subcategories")):
        key = payload.text(row.get("key"))
        if _NAME.fullmatch(key) and (title := payload.line(row.get("name"))):
            sections.setdefault(key, VideoSection(key, title))
    if not sections:
        raise ValueError("No JW video sections")
    return tuple(sections.values())


def fetch_latest(language: str) -> tuple[Video, ...]:
    return _videos(_groups(_response(language, _LATEST)["category"]))


def fetch_section(language: str, key: str, stop: Event | None = None) -> tuple[Video, ...]:
    """One reply carries a whole section unless it is large enough to have been cut."""
    response = _response(language, key)
    if "pagination" in response:
        return _videos(_groups(_complete(language, key, response, stop)))
    groups = _groups(response["category"])
    seen: set[str] = set()
    last = 0
    for position, group in enumerate(groups):
        known = len(seen)
        seen.update(payload.text(item.get("naturalKey")) for item in payload.rows(group.get("media")))
        if len(seen) > known:
            last = position
    if len(seen) >= _SUSPECT and not (stop and stop.is_set()):
        # Subcategories are filled in order. Only those before the last one with new videos are complete.
        complete = {payload.text(group.get("key")) for group in groups[:last]}
        groups += _missing(language, key, complete, stop or Event())
    return _videos(groups)


class _WithdrawnCategory(ValueError):
    """The transport returned an empty response for a missing category."""


def _missing(language: str, section: str, complete: set[str], stop: Event) -> list[dict]:
    def fetch(key: str) -> dict:
        if stop.is_set():
            return {}
        try:
            response = _response(language, key)
        except _WithdrawnCategory:
            getLogger(__name__).warning("Skipping unavailable JW video category %s", key)
            return {}
        return _complete(language, key, response, stop)

    listed = payload.rows(_response(language, section, "&mediaLimit=0")["category"].get("subcategories"))
    keys = dict.fromkeys(payload.text(row.get("key")) for row in listed)
    wanted = [key for key in keys if _NAME.fullmatch(key) and key not in complete]
    with ThreadPoolExecutor(_CONCURRENCY) as pool:
        return list(pool.map(fetch, wanted))


def _response(language: str, key: str, options: str = "") -> dict:
    if not _NAME.fullmatch(language) or not _NAME.fullmatch(key):
        raise ValueError("Invalid JW video category")
    data = read_json(
        f"https://b.jw-cdn.org/apis/mediator/v1/categories/{language}/{key}?detailed=1&clientType=www{options}"
    )
    if not data:
        raise _WithdrawnCategory("Unavailable JW video category")
    category = data.get("category")
    if not isinstance(category, dict) or category.get("key", key) != key:
        raise ValueError("Unavailable JW video category")
    return data


def _complete(language: str, key: str, response: dict, stop: Event | None) -> dict:
    """Advance by raw rows, before filtering unplayable items and merging duplicate keys."""
    category = response["category"]
    if "pagination" not in response:
        return category
    items: list[object] = []
    total = None
    for page in range(_MAX_PAGES):
        if page:
            if stop and stop.is_set():
                return {}
            response = _response(language, key, f"&offset={len(items)}")
        paging = response.get("pagination")
        rows = response["category"].get("media")
        if not isinstance(paging, dict) or not isinstance(rows, list):
            raise ValueError("Missing JW video page")
        count, offset = paging.get("totalCount"), paging.get("offset")
        if type(count) is not int or type(offset) is not int or offset != len(items):
            raise ValueError("Invalid JW video pagination")
        if total is None:
            total = count
        if count != total or offset + len(rows) > total or (not rows and offset < total):
            raise ValueError("Inconsistent JW video page")
        items.extend(rows)
        if len(items) == total:
            return {**category, "media": items}
    raise ValueError("Too many JW video pages")


def _groups(category: dict) -> list[dict]:
    return [category, *payload.rows(category.get("subcategories"))]


def _videos(groups: Iterable[dict]) -> tuple[Video, ...]:
    found: dict[str, Video] = {}
    listed = False
    for group in groups:
        for item in payload.rows(group.get("media")):
            listed = True
            key = payload.text(item.get("naturalKey"))
            if key not in found and (video := _video(key, item)):
                found[key] = video
    # An empty section is valid. A changed response format must not look like one.
    if listed and not found:
        raise ValueError("No playable JW videos")
    return tuple(found.values())


def _video(key: str, item: dict) -> Video | None:
    title = payload.line(item.get("title"))
    if not title or not _VIDEO_KEY.fullmatch(key) or item.get("type", "video") != "video":
        return None
    clean: dict[int, VideoFile] = {}
    subtitled: dict[int, VideoFile] = {}
    source: dict = {}
    for file in payload.rows(item.get("files")):
        if file.get("mimetype", "video/mp4") not in _FORMATS:
            continue
        if link := payload.url(file.get("progressiveDownloadURL")):
            height = label_height(payload.text(file.get("label")))
            # Burned-in subtitles are acceptable only when no other edition exists.
            editions = subtitled if file.get("subtitled") is True else clean
            editions.setdefault(height, VideoFile(height, link))
            source = source or file
    files = clean or subtitled
    if not files:
        return None
    return Video(
        key,
        title,
        payload.duration_ms(item, source),
        _published(item.get("firstPublished")),
        payload.thumbnail(item),
        tuple(files[height] for height in sorted(files)),
    )


def _published(value: object) -> int:
    try:
        moment = datetime.fromisoformat(payload.text(value))
        return max(0, int(moment.timestamp())) if moment.tzinfo else 0
    except (ValueError, OverflowError, OSError):
        return 0
