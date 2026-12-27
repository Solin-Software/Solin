"""Materialize the exact coverage accepted by the user as ordinary media occurrences."""

from dataclasses import replace
from uuid import uuid4

from solin.core.jw.meps import lang_to_meps

from ..media_tree.details import MediaDetails
from ..media_tree.domain import Node
from .domain import Chapter, Clip
from .selection import reference

_TICKS_PER_MS = 10_000


def occurrences(language: str, chapter: Chapter, clips: tuple[Clip, ...]) -> tuple[Node, ...]:
    base = chapter.duration_ms * _TICKS_PER_MS
    source = MediaDetails(
        key_symbol="nwt",
        language=language,
        meps_language=lang_to_meps(language),
        book_number=chapter.book,
        track=chapter.number,
        base_duration_ticks=base,
        source_url=chapter.url,
        checksum=chapter.checksum,
    )
    items = []
    for clip in clips:
        details = source
        if clip.start_ms or clip.end_ms != chapter.duration_ms:
            details = source.cut(
                clip.start_ms * _TICKS_PER_MS,
                base - clip.end_ms * _TICKS_PER_MS,
                base,
            )
        items.append(
            Node(
                uuid4().hex,
                "media",
                reference(chapter, (clip,)),
                path=chapter.url,
                media_type="audio",
                duration=chapter.duration_ms,
                details=replace(details, requested_verses=clip.requested),
            )
        )
    return tuple(items)
