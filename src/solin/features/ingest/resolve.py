"""Blocking resolution of pending imported occurrences. Call on a worker."""

from dataclasses import replace

from solin.core.jw import publication_links
from solin.core.jw.meps import meps_to_lang
from solin.features.media_tree.domain import Node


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

    language = details.language.strip().upper()
    if not language or language.isdecimal():
        language = meps_to_lang(details.meps_language, fallback="")
    if not language:
        return node
    try:
        link = publication_links.resolve_publication_media_link(
            details.key_symbol,
            details.track,
            details.issue_tag,
            details.doc_id,
            language,
            media_type=node.media_type,
            preferred=preferred,
        )
    except (OSError, ValueError, OverflowError, RecursionError):
        return node
    if not link or not link.url:
        return node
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
