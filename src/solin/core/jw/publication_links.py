from __future__ import annotations

import logging
import re
import urllib.parse
from collections.abc import Iterator
from dataclasses import dataclass, replace
from typing import Any

from . import payload
from .quality import DEFAULT_HEIGHT, choose_height, label_height
from .transport import read_json, validate_url

log = logging.getLogger(__name__)

PUB_MEDIA_URL = "https://b.jw-cdn.org/apis/pub-media/GETPUBMEDIALINKS"
MEDIATOR_MEDIA_ITEM_URL = "https://b.jw-cdn.org/apis/mediator/v1/media-items/{language}/{item_id}"
VIDEO_FORMATS = ("MP4", "M4V", "mp4", "m4v")
AUDIO_FORMATS = ("MP3", "M4A", "mp3", "m4a")


@dataclass(frozen=True, slots=True)
class PubMediaFile:
    url: str
    title: str = ""
    checksum: str = ""
    thumbnail_url: str = ""
    label: str = ""
    duration_ticks: int = 0


def catalog(params: dict[str, Any]) -> dict:
    return read_json(f"{PUB_MEDIA_URL}?{urllib.parse.urlencode(params)}")


def archive_link(pub: str, language: str, issue: str, *, memorial: bool = False) -> PubMediaFile | None:
    data = catalog(
        {
            "pub": pub,
            "issue": issue,
            "langwritten": language,
            "fileformat": "JWPUB",
            "output": "json",
            "alllangs": "0",
            "txtCMSLang": "E",
        }
    )
    return select_pub_media_file(data, language, ("JWPUB",), fallback_languages=("E",) if memorial else ())


def select_pub_media_file(
    data: dict,
    language: str,
    file_formats: tuple[str, ...],
    *,
    fallback_languages: tuple[str, ...] = (),
    track: int = 0,
    preferred: int = DEFAULT_HEIGHT,
) -> PubMediaFile | None:
    files_root = data.get("files", {})
    if not isinstance(files_root, dict):
        return None

    for lang in dict.fromkeys((language, *fallback_languages)):
        lang_files = files_root.get(lang)
        if not isinstance(lang_files, dict):
            continue

        videos: dict[int, PubMediaFile] = {}
        selected_track = str(track) if track else None
        for file_format in file_formats:
            items = lang_files.get(file_format, [])
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                # Targeted responses may omit the track. Never borrow another track's variant.
                item_track = str(item["track"]) if item.get("track") is not None else None
                if selected_track and item_track and item_track != selected_track:
                    continue
                media_file = _pub_media_file_from_item(data, item)
                if media_file is None:
                    continue
                if file_format not in VIDEO_FORMATS:
                    return media_file
                selected_track = selected_track or item_track
                videos.setdefault(label_height(media_file.label), media_file)
        if videos:
            return videos[choose_height(videos, preferred)]
    return None


def resolve_publication_media_link(
    key_symbol: str,
    track: int | None,
    issue_tag: int | None,
    meps_doc_id: int | None,
    language: str,
    *,
    is_sign_language: bool = False,
    media_type: str = "video",
    preferred: int = DEFAULT_HEIGHT,
) -> PubMediaFile | None:
    """Resolve a JW publication video/audio CDN link from known media identifiers."""
    try:
        track_number = int(track or 0)
        issue_number = int(issue_tag or 0)
        document_id = int(meps_doc_id or 0)
    except (TypeError, ValueError):
        return None

    publication_symbol = key_symbol or ""
    if is_sign_language and publication_symbol.lower() == "sjjm":
        publication_symbol = "sjj"

    normalized_media_type = str(media_type or "video").lower()
    is_audio = normalized_media_type == "audio"
    requested_format = "mp3,m4a" if is_audio else "mp4,m4v"
    file_formats = AUDIO_FORMATS if is_audio else VIDEO_FORMATS

    if publication_symbol:
        params: dict[str, Any] = {
            "pub": publication_symbol,
            "track": track_number,
            "langwritten": language,
            "fileformat": requested_format,
            "output": "json",
            "alllangs": "0",
        }
        if issue_number != 0:
            params["issue"] = issue_number
    elif document_id:
        params = {
            "docid": document_id,
            "langwritten": language,
            "fileformat": requested_format,
            "output": "json",
            "alllangs": "0",
        }
    else:
        return None

    data = catalog(params)
    if not data:
        return None
    media_file = select_pub_media_file(
        data,
        language,
        file_formats,
        track=track_number,
        preferred=preferred,
    )
    if media_file is None or (media_file.thumbnail_url and media_file.duration_ticks > 0):
        return media_file

    media_item = resolve_mediator_media_item(
        publication_symbol,
        track_number,
        issue_number,
        document_id,
        language,
        media_type="AUDIO" if is_audio else "VIDEO",
    )
    if media_item is None:
        return media_file
    return replace(
        media_file,
        title=media_file.title or str(media_item.get("title") or ""),
        thumbnail_url=(media_file.thumbnail_url or payload.thumbnail(media_item)),
        duration_ticks=(media_file.duration_ticks or _ticks(media_item)),
    )


def resolve_mediator_media_item(
    publication_symbol: str,
    track: int,
    issue: int,
    document_id: int,
    language: str,
    media_type: str = "VIDEO",
) -> dict[str, Any] | None:
    """Return the first matching targeted Mediator item, when available."""
    for item_id in mediator_media_item_ids(
        publication_symbol,
        track,
        issue,
        document_id,
        media_type=media_type,
    ):
        url = MEDIATOR_MEDIA_ITEM_URL.format(
            language=urllib.parse.quote(language, safe=""),
            item_id=urllib.parse.quote(item_id, safe=""),
        )
        try:
            data = read_json(url)
        except (OSError, ValueError) as exc:
            # Only the optional thumbnail/duration enrichment failed.
            log.debug("GET %s -> %s", url, exc)
            return None
        media = data.get("media") if isinstance(data, dict) else None
        if not isinstance(media, list) or not media:
            continue
        first = media[0]
        if isinstance(first, dict):
            return first
    return None


def mediator_media_item_ids(
    publication_symbol: str,
    track: int | str,
    issue: int | str | None,
    document_id: int | str | None,
    media_type: str = "VIDEO",
) -> Iterator[str]:
    source = f"pub-{publication_symbol}" if publication_symbol else f"docid-{document_id}"
    normalized_issue = re.sub(r"(\d{6})00$", r"\1", str(issue)) if issue else ""
    tracks = (str(track), "x", "0", "1")
    seen: set[str] = set()
    for candidate_track in tracks:
        parts = [
            source,
            normalized_issue if publication_symbol and normalized_issue else "",
            candidate_track,
            str(media_type or "VIDEO").upper(),
        ]
        item_id = "_".join(part for part in parts if part)
        if item_id in seen:
            continue
        seen.add(item_id)
        yield item_id


def _pub_media_file_from_item(data: dict, item: dict) -> PubMediaFile | None:
    file_obj = item.get("file", {})
    if not isinstance(file_obj, dict):
        return None

    url = str(file_obj.get("url") or "")
    if not url:
        return None

    validate_url(url)
    title = str(item.get("title") or data.get("pubName") or "")
    checksum = str(file_obj.get("checksum") or "")
    label = str(item.get("label") or "")
    return PubMediaFile(
        url=url,
        title=title,
        checksum=checksum,
        thumbnail_url=payload.thumbnail(item),
        label=label,
        duration_ticks=_ticks(item, file_obj),
    )


def _ticks(*sources: dict) -> int:
    return round(payload.seconds(*sources) * 10_000_000)
