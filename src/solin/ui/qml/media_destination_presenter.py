"""Connect the media destination flow to the modal Qt/QML wizard."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Protocol, TYPE_CHECKING

from PySide6.QtCore import (
    QCoreApplication,
    QObject,
    QT_TRANSLATE_NOOP,
    QTimer,
    Signal,
    SignalInstance,
    Slot,
)
from PySide6.QtWidgets import QDialog, QWidget
from shiboken6 import isValid

from solin.core.i18n.date import week_label
from solin.core.i18n.media_placement import translate_media_placement
from solin.core.media.destination_flow import (
    AssetOperations,
    DestinationError,
    DestinationOperations,
    DestinationPlacement,
    DestinationProblem,
    DestinationUpdate,
    MediaDestinationFlow,
    MeetingDestinationAvailability,
    MeetingDestinations,
    PlaylistDestinations,
    PreparationStatus,
    WeekTargets,
)
from solin.core.media.destinations import (
    CompletionCallback,
    HoldMediaSources,
    MediaDestinationRequest,
    MediaDestinationSelection,
    PlaylistDestinationTarget,
    PlaylistInsertResult,
    PlaylistWriteProblem,
    PrepareMedia,
)
from solin.core.media.identity import media_identity
from solin.core.media.insertion import MediaInsertResult
from solin.styles.theme import MEETING_PURPLE, PALETTE
from solin.ui.media_insertion_feedback import (
    PlaylistImportNotifications,
    notify_media_duplicate,
    notify_media_insertion_failed,
    tr_media_already_added_count,
)

from .media_destination import MediaDestinationBridge, MediaDestinationDialog

if TYPE_CHECKING:
    from solin.ui.notifications import NotificationCenter


class MediaDestinationNotifications(QObject):
    """Render destination feedback using the existing translation context."""

    def __init__(
        self, notifications: NotificationCenter, parent: QObject, *,
        is_closed: Callable[[], bool],
    ) -> None:
        super().__init__(parent)
        self._notifications = notifications
        self._is_closed = is_closed

    def error(self, error: DestinationError | str) -> None:
        if not self._is_closed():
            self._notifications.error(_message(error) if isinstance(error, DestinationError) else error)

    def meeting_insertion(self, result: MediaInsertResult) -> None:
        if self._is_closed():
            return
        if result.added_count:
            self._notifications.success(
                self.tr("%n item(s) added to the meeting", "", result.added_count)
            )
        if result.duplicate_count == 1:
            duplicate = result.duplicate_items[0]
            identity = media_identity(duplicate)
            notify_media_duplicate(
                self._notifications,
                str(duplicate.get("title") or ""),
                identity.dedupe_token if identity is not None else "unknown",
            )
        elif result.duplicate_count > 1:
            self._notifications.warning(tr_media_already_added_count(result.duplicate_count))

    def playlist_insertion(
        self, target: PlaylistDestinationTarget, result: PlaylistInsertResult, source_name: str,
    ) -> None:
        if self._is_closed():
            return
        name = target.playlist_name
        if result.problem is PlaylistWriteProblem.NAME_CONFLICT:
            self._notifications.warning(PlaylistImportNotifications.playlist_exists(name.strip()))
        elif result.problem is not None:
            notify_media_insertion_failed(self._notifications, source_name)
        elif not result.target_valid:
            self._notifications.error(PlaylistImportNotifications.location_missing(name))
        elif result.added_count:
            if target.create_new:
                self._notifications.success(PlaylistImportNotifications.playlist_created(name))
            else:
                self._notifications.success(
                    PlaylistImportNotifications.files_added(name, result.added_count),
                )
                if result.duplicate_count:
                    self._notifications.warning(tr_media_already_added_count(result.duplicate_count))
        elif result.duplicate_count:
            self._notifications.warning(PlaylistImportNotifications.already_in_playlist(name))


_TR_CONTEXT = MediaDestinationNotifications.__name__
_MESSAGES = {
    DestinationProblem.PREPARATION_FAILED: QT_TRANSLATE_NOOP(
        "MediaDestinationNotifications", "Could not prepare this media."
    ),
    DestinationProblem.PLAYLIST_UNAVAILABLE: QT_TRANSLATE_NOOP(
        "MediaDestinationNotifications", "This playlist is no longer available. Choose another one."
    ),
    DestinationProblem.INVALID_WEEK: QT_TRANSLATE_NOOP(
        "MediaDestinationNotifications", "Invalid meeting week."
    ),
    DestinationProblem.MEETING_NOT_READY: QT_TRANSLATE_NOOP(
        "MediaDestinationNotifications",
        "This meeting is not available yet. Try loading the week again.",
    ),
    DestinationProblem.MEETING_UNAVAILABLE: QT_TRANSLATE_NOOP(
        "MediaDestinationNotifications", "The selected meeting is no longer available."
    ),
    DestinationProblem.NO_MEDIA: QT_TRANSLATE_NOOP(
        "MediaDestinationNotifications", "No media was available to add."
    ),
}

_MEETING_PROBLEMS = {
    DestinationProblem.INVALID_WEEK,
    DestinationProblem.MEETING_NOT_READY,
    DestinationProblem.MEETING_UNAVAILABLE,
}


def _message(error: DestinationError) -> str:
    if error.problem is DestinationProblem.MEETING_INSERT_FAILED:
        return QCoreApplication.translate("MeetingDestinationSession", "No media could be added.")
    return error.detail or QCoreApplication.translate(_TR_CONTEXT, str(_MESSAGES[error.problem]))


class DestinationMeetingSource(MeetingDestinations, Protocol):
    @property
    def targets_changed(self) -> SignalInstance: ...


class DestinationDialog(Protocol):
    @property
    def selection(self) -> MediaDestinationSelection | None: ...
    def exec(self) -> int: ...
    def deleteLater(self) -> None: ...


class MediaDestinationPresenter(QObject):
    """Own one modal wizard and bind its interactions to a route."""

    _dispatch_requested = Signal(object)

    def __init__(
        self,
        *,
        playlists: PlaylistDestinations,
        meetings: DestinationMeetingSource,
        assets: AssetOperations,
        notifications: NotificationCenter,
        parent: QWidget | None = None,
        dialog_factory: Callable[
            [MediaDestinationBridge, QWidget | None], DestinationDialog
        ] = MediaDestinationDialog,
    ) -> None:
        super().__init__(parent)
        self._operations = DestinationOperations(
            playlists=playlists, assets=assets, meetings=meetings
        )
        self._playlist_names = playlists.get_playlist_names
        self._week_updates = meetings.targets_changed
        self._closed = False
        self._feedback = MediaDestinationNotifications(
            notifications, self, is_closed=lambda: self._closed,
        )
        self._dialog_parent = parent
        self._dialog_factory = dialog_factory
        self._routing = False
        self._dispatch_requested.connect(self._run_dispatched)

    def route(
        self,
        request: MediaDestinationRequest,
        *,
        play: Callable[[], None] | None = None,
        prepare: PrepareMedia | None = None,
        completed: CompletionCallback | None = None,
        hold_playlist_sources: HoldMediaSources | None = None,
    ) -> None:
        if self._closed or self._routing:
            return
        self._routing = True
        flow: MediaDestinationFlow | None = None
        bridge: MediaDestinationBridge | None = None
        dialog: DestinationDialog | None = None
        week_connection = None
        selection = None
        try:
            bridge = MediaDestinationBridge(
                media_title=request.title,
                item_count=request.item_count,
                can_play=request.can_play,
                playlists=self._playlist_names(),
                parent=self,
            )
            flow = MediaDestinationFlow(
                request,
                self._operations,
                publish=lambda update: _apply_update(bridge, update),
                dispatch=self._dispatch,
                feedback=self._feedback,
                translate_placement=translate_media_placement,
                play=play,
                prepare=prepare,
                completed=completed,
                hold_playlist_sources=hold_playlist_sources,
            )
            bridge.addRequested.connect(flow.request_add)
            bridge.retryRequested.connect(flow.request_add)
            bridge.playlistTargetRequested.connect(flow.choose_playlist)
            bridge.weekRequested.connect(flow.request_week)
            bridge.meetingTargetRequested.connect(flow.choose_meeting)
            bridge.meetingDownloadRequested.connect(flow.download_meeting)
            bridge.placementAbandoned.connect(flow.abandon_placement)

            def refresh_week(monday: str) -> None:
                if monday == bridge.weekMonday:
                    flow.refresh_week(monday)

            week_connection = self._week_updates.connect(refresh_week)
            dialog = self._dialog_factory(bridge, self._dialog_parent)
            flow.start(lambda callback: QTimer.singleShot(0, bridge, callback))
            if dialog.exec() == QDialog.DialogCode.Accepted:
                selection = dialog.selection
        finally:
            try:
                if week_connection is not None:
                    QObject.disconnect(week_connection)
                if dialog is not None and isValid(dialog):
                    dialog.deleteLater()
                if bridge is not None and isValid(bridge):
                    bridge.deleteLater()
            finally:
                self._routing = False
                if flow is not None:
                    flow.finish(selection)

    def close(self) -> None:
        """Stop presenting feedback while in-flight writes deliver their receipts."""
        self._closed = True

    def _dispatch(self, callback: Callable[[], None]) -> None:
        if isValid(self):
            self._dispatch_requested.emit(callback)

    @Slot(object)
    def _run_dispatched(self, callback: Callable[[], None]) -> None:
        callback()


def _apply_update(bridge: MediaDestinationBridge, update: DestinationUpdate) -> None:
    if bridge.is_finished:
        return
    if update is PreparationStatus.PREPARING:
        bridge.showPreparing()
    elif update is PreparationStatus.READY:
        bridge.showDestinations()
    elif isinstance(update, DestinationError):
        message = _message(update)
        if update.problem in _MEETING_PROBLEMS:
            bridge.show_meeting_error(message)
        else:
            bridge.showError(message)
    elif isinstance(update, WeekTargets):
        bridge.update_meeting_targets(
            update.monday, [_meeting_card(target, update.monday) for target in update.targets],
        )
    elif isinstance(update, DestinationPlacement):
        bridge.prepare_selection(update.target, update.options)


def _meeting_card(target: MeetingDestinationAvailability, monday: str) -> dict[str, object]:
    midweek = target.pub_type == "mwb"
    title = (
        QCoreApplication.translate("_PubCard", "LIFE & MINISTRY")
        if midweek else QCoreApplication.translate("_PubCard", "WATCHTOWER STUDY")
    )
    if target.status == "unavailable":
        subtitle = QCoreApplication.translate("_PubCard", "No meeting this week")
    elif target.status == "error":
        subtitle = QCoreApplication.translate("MediaDestinationDialog", "Unavailable — try again")
    else:
        subtitle = target.subtitle or week_label(date.fromisoformat(monday))
    return {
        "pub_type": target.pub_type,
        "title": title,
        "subtitle": subtitle,
        "status": target.status,
        "available": target.available,
        "color": str(PALETTE.accent if midweek else MEETING_PURPLE),
    }


__all__ = ["MediaDestinationPresenter"]
