"""Destination sessions for inserting external media into a meeting tree."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, Signal
from shiboken6 import isValid

from solin.core.media.destinations import MediaDestinationOutcome, MeetingDestinationTarget
from solin.core.media.insertion import MediaInsertResult
from solin.core.meetings.catalog_placement import MeetingCatalogPlaylistRef
from solin.core.meetings.tree_store import parse_meeting_tree_key


class MeetingDestinationSession(QObject):
    """Keep a live or headless meeting controller stable through one insertion."""

    closed = Signal(object)

    def __init__(self, controller, *, owned_controller: bool, parent=None) -> None:
        super().__init__(parent)
        self.controller = controller
        self._owned_controller = owned_controller
        self._closed = False

    def placement_ref(self) -> MeetingCatalogPlaylistRef:
        return self.controller.placement_playlist_ref()

    @property
    def is_closed(self) -> bool:
        return self._closed

    @property
    def tree_key(self) -> str:
        return str(getattr(self.controller, "_tree_key", "") or "")

    def update_snapshot(self, snapshot) -> None:
        current = parse_meeting_tree_key(self.tree_key)
        incoming = parse_meeting_tree_key(snapshot.tree_key)
        if (
            self._closed
            or current is None
            or incoming is None
            or (
                current.pub_type,
                current.monday,
                current.language,
                current.is_sign_language,
            )
            != (
                incoming.pub_type,
                incoming.monday,
                incoming.language,
                incoming.is_sign_language,
            )
        ):
            return
        self.controller.load_saved_tree(snapshot)

    def add_items(
        self, items: list[dict[str, Any]], target: MeetingDestinationTarget, /
    ) -> MediaInsertResult | str | None:
        if self._closed:
            return None
        result = self.controller.add_external_media_items(
            items,
            list_id=target.list_id,
            insert_index=target.insert_index,
        )
        if result.added_count or result.duplicate_count:
            return result
        return self.tr("No media could be added.")

    def watch_closed(self, callback: Callable[[], None], /) -> Callable[[], None]:
        connection = self.closed.connect(lambda _session: callback())

        def unwatch() -> None:
            QObject.disconnect(connection)

        return unwatch

    def import_publications(self, paths: list[str]) -> MediaDestinationOutcome | None:
        """Select publication contents and placement within this meeting session."""

        def is_current() -> bool:
            return not self._closed and isValid(self) and isValid(self.controller)

        if not paths or not is_current():
            return None
        outcome = self.controller.import_publications(paths, is_current=is_current)
        return outcome if is_current() else None

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._owned_controller:
            self.controller.cleanup()
            self.controller.deleteLater()
        self.closed.emit(self)
        self.deleteLater()


__all__ = ["MeetingDestinationSession"]
