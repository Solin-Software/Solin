"""Shared messages and notifications for media insertion and playlist imports."""

from __future__ import annotations

from PySide6.QtCore import QCoreApplication, QObject, QT_TRANSLATE_NOOP


class MediaInsertionFeedback(QObject):
    """Qt translation context for media-insertion feedback."""

    @staticmethod
    def already_added_count(count: int) -> str:
        return MediaInsertionFeedback.tr(
            "%n media item(s) were already added",
            "",
            max(0, int(count)),
        )


class PlaylistImportNotifications(QObject):
    """Qt translation context shared by playlist preparation and insertion feedback."""

    @staticmethod
    def files_added(playlist_name: str, count: int) -> str:
        return PlaylistImportNotifications.tr(
            "{playlist}: %n file(s) added", "", max(0, int(count)),
        ).format(playlist=playlist_name)

    @staticmethod
    def playlist_created(name: str) -> str:
        return PlaylistImportNotifications.tr(
            'Playlist "{name}"\ncreated successfully!',
        ).format(name=name)

    @staticmethod
    def playlist_exists(name: str) -> str:
        return PlaylistImportNotifications.tr(
            'A playlist named "{name}" already exists.',
        ).format(name=name)

    @staticmethod
    def location_missing(name: str) -> str:
        return PlaylistImportNotifications.tr(
            'Could not add media to playlist "{name}" because the selected location no longer exists.',
        ).format(name=name)

    @staticmethod
    def already_in_playlist(name: str) -> str:
        return PlaylistImportNotifications.tr(
            'This media is already in\nplaylist "{name}"',
        ).format(name=name)

    @staticmethod
    def file_not_found(name: str) -> str:
        return PlaylistImportNotifications.tr("File not found: {name}").format(name=name)

    @staticmethod
    def unsupported_file(name: str) -> str:
        return PlaylistImportNotifications.tr("Unsupported file: {name}").format(name=name)

    @staticmethod
    def unsupported_file_title() -> str:
        return PlaylistImportNotifications.tr("Unsupported file")

    @staticmethod
    def invalid_jwlplaylist(name: str) -> str:
        return PlaylistImportNotifications.tr(
            "Invalid or corrupted .jwlplaylist file:\n{name}",
        ).format(name=name)

    @staticmethod
    def read_playlist_error(name: str, error: Exception) -> str:
        return PlaylistImportNotifications.tr("Could not read {name}.\n{error}").format(
            name=name, error=error,
        )

    @staticmethod
    def opening(name: str) -> str:
        return PlaylistImportNotifications.tr("Opening {name}...").format(name=name)

    @staticmethod
    def pdf_conversion_error(error: str) -> str:
        return PlaylistImportNotifications.tr("Error converting PDF: {error}").format(error=error)

    @staticmethod
    def pdf_error_title() -> str:
        return PlaylistImportNotifications.tr("Error opening PDF")

    @staticmethod
    def pdf_no_pages() -> str:
        return PlaylistImportNotifications.tr("PDF conversion finished without any pages.")

    @staticmethod
    def jwpub_open_error(error: str) -> str:
        return PlaylistImportNotifications.tr("Could not open .jwpub: {error}").format(error=error)

    @staticmethod
    def jwpub_error_title() -> str:
        return PlaylistImportNotifications.tr("Error opening .jwpub")

    @staticmethod
    def jwpub_no_media() -> str:
        return PlaylistImportNotifications.tr("The .jwpub file contained no usable media.")


_TR_CONTEXT = MediaInsertionFeedback.__name__
_THIS_MEDIA_SOURCE = QT_TRANSLATE_NOOP("MediaInsertionFeedback", "This media")
_MEDIA_SOURCE = QT_TRANSLATE_NOOP("MediaInsertionFeedback", "Media")
_DUPLICATE_SOURCE = QT_TRANSLATE_NOOP(
    "MediaInsertionFeedback",
    "“{title}” is already added.",
)
_ADDED_SOURCE = QT_TRANSLATE_NOOP("MediaInsertionFeedback", "{title} added")
_FAILED_SOURCE = QT_TRANSLATE_NOOP(
    "MediaInsertionFeedback",
    "Could not add “{title}”.",
)


def _tr(source: str) -> str:
    return QCoreApplication.translate(_TR_CONTEXT, source)


def tr_media_already_added_count(count: int) -> str:
    return MediaInsertionFeedback.already_added_count(count)


def notify_media_duplicate(notifications, title: str, identity_token: str) -> None:
    display_title = title or _tr(_THIS_MEDIA_SOURCE)
    notifications.warning(
        _tr(_DUPLICATE_SOURCE).format(title=display_title),
        dedupe_key=f"media-duplicate:{identity_token}",
    )


def notify_media_insertion_failed(notifications, title: str) -> None:
    notifications.error(_tr(_FAILED_SOURCE).format(title=title or _tr(_THIS_MEDIA_SOURCE)))


def notify_meeting_tree_save_failed(notifications, tree_key: str, error: str) -> None:
    if notifications is None:
        return
    detail = (error or "").strip() or QCoreApplication.translate(
        "MeetingTreeStorage", "Unknown storage error.",
    )
    if len(detail) > 500:
        detail = f"{detail[:497]}..."
    message = QCoreApplication.translate(
        "MeetingTreeStorage",
        "Could not save meeting changes.\nFree up disk space or check permissions, then try again.\n%1",
    ).replace("%1", detail)
    notifications.error(
        message,
        title=QCoreApplication.translate("MeetingTreeStorage", "Meeting changes not saved"),
        dedupe_key=f"meeting-tree-save:{tree_key}:{detail}",
    )


def connect_media_duplicate_feedback(source, notifications) -> None:
    """Connect a duplicate-only insertion source to shared user feedback."""

    if notifications is None:
        return

    source.mediaAlreadyAdded.connect(
        lambda title, identity_token: notify_media_duplicate(
            notifications,
            title,
            identity_token,
        )
    )


def connect_media_picker_feedback(bridge, notifications) -> None:
    if notifications is None:
        return

    def added(title: str) -> None:
        display_title = title or _tr(_MEDIA_SOURCE)
        notifications.success(
            _tr(_ADDED_SOURCE).format(title=f"“{display_title}”")
        )

    bridge.mediaAdded.connect(added)
    connect_media_duplicate_feedback(bridge, notifications)
    bridge.mediaInsertionFailed.connect(
        lambda title: notify_media_insertion_failed(notifications, title)
    )


__all__ = [
    "PlaylistImportNotifications",
    "connect_media_duplicate_feedback",
    "connect_media_picker_feedback",
    "notify_media_duplicate",
    "notify_media_insertion_failed",
    "notify_meeting_tree_save_failed",
    "tr_media_already_added_count",
]
