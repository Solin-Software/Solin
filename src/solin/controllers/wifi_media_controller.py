"""Playback and destination routing for media received over Wi-Fi."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from PySide6.QtCore import QCoreApplication, QObject, QT_TRANSLATE_NOOP

from solin.core.foundation.constants import JWPUB_EXTS, PDF_EXTS, PLAYLIST_EXTS
from solin.core.media.destinations import (
    MediaDestinationAsset,
    MediaDestinationOutcome,
    MediaDestinationRequest,
    RouteMediaDestination,
)
from solin.core.media.formats import media_type_from_path
from solin.core.playlists.items import PlaylistMediaItem, create_playlist_item

if TYPE_CHECKING:
    from solin.controllers.wifi_receive_session import WifiReceiveSession


class WifiMedia(QObject):
    """Qt translation context for received Wi-Fi media."""

    def received_items(self, count: int) -> str:
        return self.tr("%n received item(s)", None, max(0, int(count)))


_TR_CONTEXT = WifiMedia.__name__
_MEDIA_SOURCE = cast(str, QT_TRANSLATE_NOOP("WifiMedia", "Media"))


def _tr_media() -> str:
    return QCoreApplication.translate(_TR_CONTEXT, _MEDIA_SOURCE)


@dataclass(frozen=True, slots=True)
class WifiMediaContext:
    route_destination: RouteMediaDestination
    receive_session: Callable[[], WifiReceiveSession | None]


@dataclass(frozen=True, slots=True)
class WifiMediaHandlers:
    play_cached_media: Callable[..., None]
    project_video: Callable[..., None]


class WifiMediaController:
    """Keep Wi-Fi source ownership separate from destination persistence."""

    _PLAYLIST_METADATA_KEYS = (
        "key_symbol",
        "track",
        "issue_tag",
        "doc_id",
        "meps_language",
        "start_trim_ticks",
        "end_trim_ticks",
        "base_duration_ticks",
        "accuracy",
        "end_action",
    )

    def __init__(
        self,
        context: WifiMediaContext,
        handlers: WifiMediaHandlers,
    ) -> None:
        self._context = context
        self._handlers = handlers
        self._strings = WifiMedia()

    def on_wifi_request_play(self, entry: dict[str, Any]) -> None:
        path, title, media_type = entry["path"], entry["title"], entry["type"]
        if media_type == "image":
            self._handlers.play_cached_media(path, "image", "", title)
            return

        session = self._context.receive_session()
        source_lease = (
            (lambda: session.acquire_preview_source(path)) if session is not None else None
        )
        self._handlers.project_video(
            path,
            title,
            [self.item_from_wifi_entry(entry)],
            None,
            from_saved_playlist=False,
            announce_song=False,
            source_lease=source_lease,
        )

    def on_wifi_request_add_single(self, entry: dict[str, Any]) -> None:
        self._add_to_destination([entry])

    def on_wifi_add_all(self, entries: list[dict[str, Any]]) -> None:
        if entries:
            self._add_to_destination(entries)

    def _add_to_destination(self, entries: list[dict[str, Any]]) -> None:
        session = self._context.receive_session()
        if session is None:
            return
        request = MediaDestinationRequest(
            title=self._batch_title(entries),
            assets=tuple(self._asset_from_entry(entry) for entry in entries),
        )
        paths = tuple(entry["path"] for entry in entries)
        self._context.route_destination(
            request,
            completed=lambda outcome: self._complete(session, outcome),
            hold_playlist_sources=lambda: session.hold_temp_files(paths),
        )

    def item_from_wifi_entry(self, entry: dict[str, Any]) -> PlaylistMediaItem:
        path = entry["path"]
        return create_playlist_item(
            title=entry["title"],
            url=path,
            type=entry.get("type") or media_type_from_path(path, default="video"),
            **self._metadata_kwargs(entry),
        )

    def _asset_from_entry(self, entry: dict[str, Any]) -> MediaDestinationAsset:
        path, title, media_id = entry["path"], entry["title"], entry["media_id"]
        ext = os.path.splitext(path)[1].lower()
        if ext in PDF_EXTS:
            import_kind = "pdf"
        elif ext in JWPUB_EXTS:
            import_kind = "jwpub"
        elif ext in PLAYLIST_EXTS:
            import_kind = "jwlplaylist"
        else:
            return MediaDestinationAsset(
                title=title,
                source_id=media_id,
                item=self.item_from_wifi_entry(entry),
            )
        return MediaDestinationAsset(
            title=title,
            source_id=media_id,
            import_path=path,
            import_kind=import_kind,
        )

    def _metadata_kwargs(
        self,
        entry: dict[str, Any],
    ) -> dict[str, Any]:
        kwargs = {
            key: entry[key]
            for key in self._PLAYLIST_METADATA_KEYS
            if key in entry and entry[key] is not None
        }
        original_filename = entry.get("orig_name")
        if original_filename:
            kwargs["original_filename"] = original_filename
        return kwargs

    @staticmethod
    def _complete(
        session: WifiReceiveSession,
        outcome: MediaDestinationOutcome,
    ) -> None:
        for media_id in outcome.handled_sources:
            session.remove_received_entry(media_id)

    def _batch_title(self, entries: list[dict[str, Any]]) -> str:
        if len(entries) == 1:
            return str(entries[0].get("title") or _tr_media())
        return self._strings.received_items(len(entries))


__all__ = ["WifiMediaContext", "WifiMediaController", "WifiMediaHandlers"]
