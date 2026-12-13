"""Qt presentation for files opened through the desktop shell."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING
from uuid import uuid4

from PySide6.QtCore import QCoreApplication, QObject, QThread, QTimer, Qt, Slot
from PySide6.QtWidgets import QMessageBox, QWidget

from ..core.i18n.strings import (
    tr_jw_playlist_title,
    tr_jw_playlist_unresolved,
)
from ..core.media.open_files import (
    DocumentKind,
    MediaItem,
    MediaItems,
    OpenMediaProblem,
    OpenMediaWarning,
    PublicationSelection,
)

if TYPE_CHECKING:
    from ..controllers.media_operation_coordinator import MediaOperationCoordinator
    from ..core.foundation.qt_threads import OwnedQThreadRegistry
    from ..core.media.open_files import DocumentFailed, DocumentReady
    from ..core.projection.result import ProjectionResult
    from ..core.rendering.document_conversion import DocumentConversionService
    from .qml.jwpub_selection import JwpubSelectionFactory


def _unsupported_file_title() -> str:
    return QCoreApplication.translate("OpenMediaNotifications", "Unsupported file")


def _bulleted(names: tuple[str, ...]) -> str:
    return "\n".join(f"  • {name}" for name in names)


class OpenMediaPresenter:
    def __init__(
        self,
        parent: QWidget,
        *,
        selector: JwpubSelectionFactory,
        operations: MediaOperationCoordinator,
        dest_images_dir: str,
        switch_to_playlist: Callable[[], None],
        project: Callable[[MediaItem], ProjectionResult],
        expand_projection_overlay: Callable[[], None],
        open_temp_playlist: Callable[[MediaItems, str | None], str],
        import_native_playlists: Callable[[list[str]], None],
    ) -> None:
        self._parent = parent
        self._selector = selector
        self._operations = operations
        self._dest_images_dir = dest_images_dir
        self._switch_to_playlist = switch_to_playlist
        self._project = project
        self._expand_projection_overlay = expand_projection_overlay
        self._open_temp_playlist = open_temp_playlist
        self._import_native_playlists = import_native_playlists

    def warn(self, warning: OpenMediaWarning) -> None:
        match warning.problem:
            case OpenMediaProblem.UNSUPPORTED_FILES:
                title = _unsupported_file_title()
                message = QCoreApplication.translate(
                    "OpenMediaNotifications",
                    "File format not supported. Use videos (mp4, mkv, mov…) "
                    "or images (jpg, png, webp…).\n\n{files}",
                ).format(files=_bulleted(warning.names))
            case OpenMediaProblem.INVALID_JWL_PLAYLIST:
                title = _unsupported_file_title()
                message = QCoreApplication.translate(
                    "OpenMediaNotifications", "Invalid or corrupted .jwlplaylist file:\n{name}"
                ).format(name=warning.names[0])
            case OpenMediaProblem.JWL_READ_FAILED:
                title = _unsupported_file_title()
                message = QCoreApplication.translate(
                    "OpenMediaNotifications", "Could not read {name}.\n{error}"
                ).format(name=warning.names[0], error=warning.detail)
            case OpenMediaProblem.UNRESOLVED_JWL_ITEMS:
                title = tr_jw_playlist_title()
                message = tr_jw_playlist_unresolved(_bulleted(warning.names))
            case OpenMediaProblem.CONVERSION_FAILED:
                title = QCoreApplication.translate("OpenMediaNotifications", "Error opening PDF")
                message = QCoreApplication.translate(
                    "OpenMediaNotifications", "Could not convert PDF.\n{error}"
                ).format(error=warning.detail)
        QMessageBox.warning(self._parent, title, message)

    def select_publications(self, selection: PublicationSelection) -> None:
        self._selector.select(
            selection.paths,
            parent=self._parent,
            operations=self._operations,
            language=selection.language,
            dest_images_dir=self._dest_images_dir,
            scope_id=f"open-jwpub:{uuid4().hex}",
            is_current=selection.is_current,
            placement_ref=lambda: None,
            insert=lambda items, _list_id, _index, completed: completed(selection.accept(items)),
        )

    def document_conversion_started(self) -> None:
        self._switch_to_playlist()

    def open_document(self, items: MediaItems, stem: str) -> None:
        self.open_temporary_playlist(items, f"📄  {stem}")

    def open_publication(self, items: MediaItems, stem: str) -> None:
        self.open_temporary_playlist(items, f"📖  {stem}")

    def project_item(self, item: MediaItem, is_current: Callable[[], bool]) -> ProjectionResult:
        result = self._project(item)
        QTimer.singleShot(50, self._parent, partial(self._expand_if_current, is_current))
        return result

    def _expand_if_current(self, is_current: Callable[[], bool]) -> None:
        if is_current():
            self._expand_projection_overlay()

    def open_temporary_playlist(self, items: MediaItems, name: str | None = None) -> None:
        self._switch_to_playlist()
        self._open_temp_playlist(items, name)

    def import_playlists(self, paths: list[str]) -> None:
        self._switch_to_playlist()
        self._import_native_playlists(paths)


class OpenDocumentConversions:
    """Deliver existing conversion worker results on the profile's Qt thread."""

    def __init__(
        self,
        service: DocumentConversionService,
        threads: OwnedQThreadRegistry,
        parent: QObject,
    ) -> None:
        self._service = service
        self._threads = threads
        self._parent = parent

    def office_conversion_available(self) -> bool:
        return self._service.office_conversion_available()

    def cached_pages(self, path: str, kind: DocumentKind) -> list[str] | None:
        if kind is DocumentKind.PDF:
            return self._service.cached_pdf_pages(path)
        return self._service.cached_office_pages(path)

    def convert(
        self, path: str, kind: DocumentKind, ready: DocumentReady, failed: DocumentFailed
    ) -> None:
        if kind is DocumentKind.PDF:
            thread = self._service.create_pdf_thread(path, parent=self._parent)
        else:
            thread = self._service.create_office_thread(path, parent=self._parent)
        delivery = _ConversionDelivery(thread, ready, failed)
        self._threads.track(thread)
        thread.pages_ready.connect(delivery.capture_pages, Qt.ConnectionType.QueuedConnection)
        thread.conversion_failed.connect(delivery.capture_error, Qt.ConnectionType.QueuedConnection)
        thread.finished.connect(delivery.finish, Qt.ConnectionType.QueuedConnection)
        thread.start()


class _ConversionDelivery(QObject):
    def __init__(self, worker: QThread, ready: DocumentReady, failed: DocumentFailed) -> None:
        super().__init__(worker)
        self._worker = worker
        self._ready = ready
        self._failed = failed
        self._deliver: Callable[[], None] | None = None

    @Slot(list, str)
    def capture_pages(self, pages: list[str], stem: str) -> None:
        self._deliver = partial(self._ready, pages, stem)

    @Slot(str)
    def capture_error(self, error: str) -> None:
        self._deliver = partial(self._failed, error)

    @Slot()
    def finish(self) -> None:
        # Delivery may show a modal dialog. Keep the completed worker and receiver
        # alive until the callback unwinds, even if the profile window closes.
        self._worker.setParent(None)
        try:
            if self._deliver is not None:
                self._deliver()
        finally:
            self._worker.deleteLater()
