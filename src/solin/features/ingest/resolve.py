"""Blocking resolution of pending and cached media sources. Call on a worker."""

from collections.abc import Iterable
from dataclasses import replace

from solin.core.jw import bible, publication_links
from solin.core.jw.meps import meps_to_lang
from solin.core.media.catalog import MediaCatalog
from solin.features.media_tree.details import MediaDetails
from solin.features.media_tree.domain import Node


def cached_media(catalog: MediaCatalog, sources: Iterable[tuple[str, str]]) -> dict[str, str]:
    """Keep ordinary URL lookups batched and verify each distinct recording only once."""
    expected: dict[str, str] = {}
    for url, checksum in sources:
        if checksum or url not in expected:
            expected[url] = checksum
    paths = catalog.cached_paths(url for url, checksum in expected.items() if not checksum)
    for url, checksum in expected.items():
        if checksum and (path := catalog.resolve_download(url, checksum)):
            paths[url] = path
    return paths


def _language(details: MediaDetails) -> str:
    language = details.language.strip().upper()
    if not language or language.isdecimal():
        return meps_to_lang(details.meps_language, fallback="")
    return language


def chapter_link(details: MediaDetails, media_type: str) -> publication_links.PubMediaFile | None:
    """NWT audio is only addressable by language, book and chapter together."""
    if media_type != "audio" or not details.has_chapter or not (language := _language(details)):
        return None
    return bible.resolve(language, details.book_number, details.track)


def resolve(node: Node, preferred: int) -> Node:
    """Fill missing source metadata without replacing authored labels, edits or identity."""
    details = node.details
    if (
        not node.pending
        or node.kind != "media"
        or node.media_type not in ("audio", "video")
        or not details.resolvable
    ):
        return node

    try:
        if details.is_nwt:
            link = chapter_link(details, node.media_type)
        elif language := _language(details):
            link = publication_links.resolve_publication_media_link(
                details.key_symbol,
                details.track,
                details.issue_tag,
                details.doc_id,
                language,
                media_type=node.media_type,
                preferred=preferred,
            )
        else:
            return node
    except (OSError, ValueError, OverflowError, RecursionError):
        return node
    if not link or not link.url:
        return node
    if details.is_nwt:
        recording = details.chapter_recording(link.url, link.checksum, link.duration_ticks)
        if not recording:
            return node
        details = recording
    duration = details.base_duration_ticks or node.duration * 10_000 or link.duration_ticks
    if duration and details.start_trim_ticks + details.end_trim_ticks >= duration:
        return node
    return replace(
        node,
        title=(link.title.strip() or node.title) if details.title_pending else node.title,
        path=link.url,
        duration=duration // 10_000,
        artwork=node.artwork or link.thumbnail_url,
        details=replace(details, base_duration_ticks=duration, title_pending=False),
    )
