"""Typed contracts for routing media to playlists and meeting trees."""

from __future__ import annotations

import copy
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Protocol

from solin.core.media.insertion import MediaInsertResult
from solin.core.media.placement import END_OF_LIST_INDEX


class MediaRouteAction(str, Enum):
    PLAY = "play"
    ADD = "add"


@dataclass(frozen=True, slots=True)
class MediaDestinationAsset:
    """One ordered source in a destination request."""

    title: str
    source_id: str
    item: Mapping[str, Any] | None = None
    import_path: str = ""
    import_kind: str = ""

    def __post_init__(self) -> None:
        has_item = self.item is not None
        has_import = bool(self.import_path)
        if has_item == has_import:
            raise ValueError("An asset must contain exactly one item or import path")


@dataclass(frozen=True, slots=True)
class MediaDestinationRequest:
    title: str
    assets: tuple[MediaDestinationAsset, ...] = field(default_factory=tuple)
    can_play: bool = False
    select_import_contents: bool = False

    @property
    def item_count(self) -> int:
        return len(self.assets) or 1


def create_media_destination_request(
    item: Mapping[str, Any],
) -> MediaDestinationRequest | None:
    """Build a single-item request with an isolated destination payload."""

    destination_item = copy.deepcopy(dict(item))
    source_id = str(destination_item.get("url") or "")
    if not source_id:
        return None
    title = str(destination_item.get("title") or "")
    return MediaDestinationRequest(
        title=title,
        assets=(
            MediaDestinationAsset(
                title=title,
                source_id=source_id,
                item=destination_item,
            ),
        ),
    )


@dataclass(frozen=True, slots=True)
class PlaylistDestinationTarget:
    playlist_id: str
    playlist_name: str
    create_new: bool = False
    list_id: str = "root"
    insert_index: int = END_OF_LIST_INDEX


@dataclass(frozen=True, slots=True)
class MeetingDestinationTarget:
    monday: str
    pub_type: str
    list_id: str
    insert_index: int


MediaDestinationTarget = PlaylistDestinationTarget | MeetingDestinationTarget


@dataclass(frozen=True, slots=True)
class PreparedMediaSource:
    source_id: str
    items: tuple[Mapping[str, Any], ...]


@dataclass(frozen=True, slots=True)
class PreparedMediaBatch:
    sources: tuple[PreparedMediaSource, ...] = ()

    @property
    def items(self) -> tuple[Mapping[str, Any], ...]:
        return tuple(item for source in self.sources for item in source.items)

    @property
    def source_ids(self) -> tuple[str, ...]:
        return tuple(source.source_id for source in self.sources)

    def confirmed_sources(self, item_indices: tuple[int, ...]) -> tuple[str, ...]:
        """Acknowledge a source only when all of its prepared items are confirmed."""
        confirmed = set(item_indices)
        incomplete = set()
        start = 0
        for source in self.sources:
            end = start + len(source.items)
            if start == end or any(index not in confirmed for index in range(start, end)):
                incomplete.add(source.source_id)
            start = end
        return tuple(source_id for source_id in self.source_ids if source_id not in incomplete)


@dataclass(frozen=True, slots=True)
class MediaDestinationSelection:
    action: MediaRouteAction
    target: MediaDestinationTarget | None = None


@dataclass(frozen=True, slots=True)
class MediaDestinationOutcome:
    added_count: int
    referenced_urls: tuple[str, ...] = field(default_factory=tuple)
    handled_sources: tuple[str, ...] = field(default_factory=tuple)
    destination_accepted: bool = True


class PlaylistWriteProblem(Enum):
    NAME_CONFLICT = "name_conflict"
    INVALID_NAME = "invalid_name"
    SAVE_FAILED = "save_failed"


@dataclass(frozen=True, slots=True)
class PlaylistInsertResult(MediaInsertResult):
    problem: PlaylistWriteProblem | None = None
    confirmed_item_indices: tuple[int, ...] = ()
    """Positions in the submitted batch that are durably represented."""
    existing_reference_urls: tuple[str, ...] = ()
    """Candidate URLs already referenced by the saved list."""


PrepareMedia = Callable[
    [Callable[[MediaDestinationRequest], None], Callable[[str], None]], None
]
CompletionCallback = Callable[[MediaDestinationOutcome], None]
# The release callback receives URLs that are or may be referenced on disk and
# preserves any held source matching those URLs.
HoldMediaSources = Callable[[], Callable[[tuple[str, ...]], None]]


class RouteMediaDestination(Protocol):
    def __call__(
        self,
        request: MediaDestinationRequest,
        /,
        *,
        play: Callable[[], None] | None = None,
        prepare: PrepareMedia | None = None,
        completed: CompletionCallback | None = None,
        hold_playlist_sources: HoldMediaSources | None = None,
    ) -> None: ...


__all__ = [
    "create_media_destination_request",
    "CompletionCallback",
    "HoldMediaSources",
    "MediaDestinationAsset",
    "MediaDestinationOutcome",
    "MediaDestinationRequest",
    "MediaDestinationSelection",
    "MediaDestinationTarget",
    "MediaRouteAction",
    "MeetingDestinationTarget",
    "PlaylistDestinationTarget",
    "PlaylistInsertResult",
    "PlaylistWriteProblem",
    "PrepareMedia",
    "PreparedMediaBatch",
    "PreparedMediaSource",
    "RouteMediaDestination",
]
