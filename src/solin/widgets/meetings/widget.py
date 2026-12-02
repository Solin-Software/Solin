"""
meetings_widget.py  ─  Solin
=============================
Weekly meeting media browser.

Changes in this version:
  1. All user-visible strings wrapped with tr()
  2. PubCard redesigned – cover pinned top, text flows naturally (no floating gaps)
  3. _MediaRow uses MediaInfoQueue for async video/audio thumbnails
  4. Section header: single left accent strip only (no double-bar artefact)
  5. CBS shown as a subsection inside "Our Christian Life", not a separate top-level block
  6. CBS multi-story: each MepsDocumentId gets its own article-title sub-group
  7. SVG icons in section headers (diamond=treasures, wheat=ministry, sheep=christian life)
  8. Memorial card shown in the week the Memorial falls (MemorialService integration)
  9. playlist/widget.py drag-drop jwpub now uses media_api_code (bug fix)
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import (
    QObject,
    Signal,
    Slot,
    QTimer,
    QCoreApplication,
    QEvent,
)
from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QStackedWidget,
)

from ...core.meetings.meeting_weeks import (
    current_monday,
    selectable_meeting_weeks,
)
from ...core.meetings.destinations import MeetingDestinationService
from ...core.meetings.models import MemorialData, WeekData
from ...core.meetings.preparation import (
    MeetingPreparationKey,
    MeetingPreparationPhase,
    MeetingPreparationPriority,
    MeetingPreparationRequest,
    MeetingPreparationState,
)
from ...core.meetings.content_policy import MeetingRequestOrigin
from ...core.i18n.date import week_label, format_single_date
from ...core.foundation.exception_logging import log_ignored_exception
from ...core.foundation.constants import (
    DOCX_EXTS,
    JWPUB_EXTS,
    PDF_EXTS,
    PLAYLIST_EXTS,
    PPTX_EXTS,
)
from ...core.media.formats import MEDIA_EXTS
from ...core.jw.language_context import JWMediaLanguageContext
from ...core.jw.songs import JWSongsStore
from ...ui.helpers import (
    QmlPointerCursorState,
)
from ...ui.media_insertion_feedback import (
    connect_media_duplicate_feedback,
    connect_media_picker_feedback,
    notify_meeting_tree_save_failed,
)
from ...core.meetings.tree_store import MeetingTreeSnapshot
from ...core.media.cache import MediaCacheManager
from ...core.media.settings import MediaSettingsStore
from solin.ui.qml.jw_media_catalog import JWMediaCatalogBridge
from solin.ui.qml.jw_songs import JWSongsBridge
from solin.ui.qml.meeting_detail import MeetingDetailQmlHost
from ...styles.theme import MEETING_PURPLE, PALETTE
from .controller_factory import MeetingTreeControllerFactory
from .overview import Overview
from .week_nav import WeekNavBar, WeekPicker
from ...ui.async_load import AsyncLoadHandle
from ...ui.incremental_load import IncrementalLoadHandle
from ...ui.loading_placeholder import DeferredLoadingPlaceholder


_POST_FRAME_TASK_FALLBACK_MS = 500

if TYPE_CHECKING:
    from ...core.jw.catalog_service import JWMediaCatalogService
    from ...core.jw.thumbnail_fetch import JWCatalogThumbnailSessionFactory
    from ...core.meetings.memorial import MemorialService
    from ...core.rendering.document_conversion import DocumentConversionService
    from .tree_controller import MeetingTreeController


def _meeting_drop_exts(
    document_conversion_service: DocumentConversionService,
) -> frozenset[str]:
    exts = MEDIA_EXTS | PDF_EXTS | JWPUB_EXTS | PLAYLIST_EXTS
    if document_conversion_service.office_conversion_available():
        exts = exts | PPTX_EXTS | DOCX_EXTS
    return frozenset(exts)


def _tr_ctx(context: str, source: str) -> str:
    return QCoreApplication.translate(context, source)


def _configure_songs_bridge_language(
    bridge: JWSongsBridge,
    context: JWMediaLanguageContext,
) -> None:
    bridge.set_language_context(
        api_code=context.api_code,
        fallback_code=context.fallback_code,
        is_sign_language=context.is_sign_language,
    )


# ── Study detail view (QML-based) ─────────────────────────────────────────────


class StudyDetailView(QWidget):
    back_requested = Signal()
    play_requested = Signal(object)
    media_destination_requested = Signal(object)
    set_as_idle_requested = Signal(object)

    def __init__(
        self,
        pub_type: str,
        wd: "WeekData",
        *,
        notifications=None,
        playback_protection,
        language_context: JWMediaLanguageContext,
        destinations: MeetingDestinationService[MeetingTreeController],
        document_conversion_service: DocumentConversionService,
        jw_catalog_service_factory: Callable[[QObject], JWMediaCatalogService],
        jw_catalog_thumbnail_session_factory: JWCatalogThumbnailSessionFactory,
        jw_songs_store: JWSongsStore,
        saved_snapshot: MeetingTreeSnapshot,
        parent=None,
    ):
        super().__init__(parent)
        self._pub = pub_type
        self._wd = wd
        self._notifications = notifications
        self._playback_protection = playback_protection
        self._language_context = language_context
        self._destinations = destinations
        self._document_conversion_service = document_conversion_service
        self._jw_catalog_service_factory = jw_catalog_service_factory
        self._jw_catalog_thumbnail_session_factory = jw_catalog_thumbnail_session_factory
        self._jw_songs_store = jw_songs_store
        self._saved_snapshot = saved_snapshot
        self._disposed = False
        self._controller_connections = []
        self._post_frame_tasks_pending = False
        self._post_frame_window = None
        self.setAcceptDrops(True)
        binding = destinations.attach_detail(saved_snapshot, self)
        if binding is not None:
            self.controller, self._saved_snapshot = binding
            try:
                self._build()
            except BaseException:  # noqa: BLE001 - release the attached tree on construction failure
                self.dispose()
                raise

    @property
    def is_bound(self) -> bool:
        return hasattr(self, "controller")

    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        is_mwb = self._pub == "mwb"
        self.pill_color = PALETTE.accent if is_mwb else MEETING_PURPLE
        self._refresh_shell_texts(update_context=False)

        lang_code = self._language_context.api_code
        for signal, handler in (
            (self.controller.backRequested, self.back_requested.emit),
            (self.controller.projectRequested, self.play_requested.emit),
            (self.controller.addToDestinationRequested, self.media_destination_requested.emit),
            (self.controller.setAsIdleRequested, self.set_as_idle_requested.emit),
            (self.controller.pointerEntered, self.begin_qml_pointer_cursor),
            (self.controller.pointerCursorEntered, self.begin_qml_shaped_pointer_cursor),
            (self.controller.pointerCursorChanged, self.update_qml_pointer_cursor),
            (self.controller.pointerCursorExited, self.end_qml_shaped_pointer_cursor),
            (self.controller.pointerExited, self.end_qml_pointer_cursor),
        ):
            self._controller_connections.append(signal.connect(handler))

        self.catalog_bridge = JWMediaCatalogBridge(
            self._jw_catalog_service_factory,
            self._jw_catalog_thumbnail_session_factory,
            insertion_handler=self.controller.add_from_jw_catalog,
            parent=self,
        )
        self.catalog_bridge.set_language_code(lang_code)
        self.songs_bridge = JWSongsBridge(
            self._jw_songs_store,
            insertion_handler=self.controller.add_from_jw_catalog,
            thumbnail_session_factory=self._jw_catalog_thumbnail_session_factory,
            parent=self,
        )
        self._sync_songs_bridge_language()
        connect_media_picker_feedback(self.catalog_bridge, self._notifications)
        connect_media_picker_feedback(self.songs_bridge, self._notifications)
        self._controller_connections.extend((
            self.controller.chromeChanged.connect(self._sync_catalog_placement),
            self.controller.stateChanged.connect(self._sync_catalog_placement),
        ))

        self.qml_widget = MeetingDetailQmlHost(
            controller=self.controller,
            catalog_bridge=self.catalog_bridge,
            songs_bridge=self.songs_bridge,
            meeting_pill=self.pill_text,
            meeting_date=self.date_text,
            pill_color=self.pill_color,
            no_items_text=self.no_items_text,
            playback_protection=self._playback_protection,
            parent=self,
        )
        self._qml_pointer_cursor = QmlPointerCursorState(self.qml_widget)
        self.qml_widget.installEventFilter(self)
        root.addWidget(self.qml_widget, stretch=1)
        self._schedule_post_frame_tasks()
        self._sync_catalog_placement()

    def _schedule_post_frame_tasks(self) -> None:
        if self._disposed or self._post_frame_tasks_pending:
            return
        self._post_frame_tasks_pending = True
        self._post_frame_window = self.qml_widget.quickWindow()
        if self._post_frame_window is not None:
            self._post_frame_window.frameSwapped.connect(self._on_first_detail_frame)
            self.qml_widget.update()
        QTimer.singleShot(
            _POST_FRAME_TASK_FALLBACK_MS,
            self._run_post_frame_tasks,
        )

    def _on_first_detail_frame(self) -> None:
        self._disconnect_post_frame_signal()
        QTimer.singleShot(0, self._run_post_frame_tasks)

    def _disconnect_post_frame_signal(self) -> None:
        window = self._post_frame_window
        self._post_frame_window = None
        if window is None:
            return
        try:
            window.frameSwapped.disconnect(self._on_first_detail_frame)
        except (RuntimeError, TypeError):
            log_ignored_exception(
                __name__,
                "Could not disconnect meeting detail frame callback",
            )

    def _run_post_frame_tasks(self) -> None:
        if self._disposed or not self._post_frame_tasks_pending:
            return
        self._post_frame_tasks_pending = False
        self._disconnect_post_frame_signal()
        self.controller.start_media_enrichment()

    def update_snapshot(self, snapshot: MeetingTreeSnapshot) -> None:
        if self._disposed or snapshot.pub_type != self._pub:
            return
        self._saved_snapshot = snapshot
        self._schedule_post_frame_tasks()
        self._sync_catalog_placement()

    def _sync_catalog_placement(self):
        if not hasattr(self, "controller"):
            return
        playlist_ref = self.controller.placement_playlist_ref()
        if hasattr(self, "catalog_bridge"):
            self.catalog_bridge.set_playlist_ref(playlist_ref)
        if hasattr(self, "songs_bridge"):
            self.songs_bridge.set_playlist_ref(playlist_ref)

    def _sync_songs_bridge_language(self):
        if not hasattr(self, "songs_bridge"):
            return
        _configure_songs_bridge_language(self.songs_bridge, self._language_context)

    def _refresh_shell_texts(self, *, update_context: bool = True):
        is_mwb = self._pub == "mwb"
        self.pill_text = (
            _tr_ctx("_PubCard", "LIFE & MINISTRY")
            if is_mwb
            else _tr_ctx("_PubCard", "WATCHTOWER STUDY")
        )
        date_lbl = week_label(self._wd.monday)
        if self._wd.mwb_date_label:
            date_lbl = self._wd.mwb_date_label
        self.date_text = date_lbl
        self.no_items_text = _tr_ctx("StudyDetailView", "No media items found for this week.")
        if update_context and hasattr(self, "qml_widget"):
            self.qml_widget.update_shell_texts(
                meeting_pill=self.pill_text,
                meeting_date=self.date_text,
                no_items_text=self.no_items_text,
            )

    def apply_theme(self) -> None:
        self.pill_color = PALETTE.accent if self._pub == "mwb" else MEETING_PURPLE
        if hasattr(self, "qml_widget"):
            self.qml_widget.set_pill_color(self.pill_color)
            self.qml_widget.apply_theme()
        if hasattr(self, "controller"):
            self.controller.refresh_theme()

    def changeEvent(self, event):
        if event.type() == QEvent.Type.LanguageChange:
            self._refresh_shell_texts()
            if hasattr(self, "controller"):
                self.controller.refresh_language()
        super().changeEvent(event)

    def begin_qml_pointer_cursor(self):
        self._qml_pointer_cursor.enter()

    def begin_qml_shaped_pointer_cursor(
        self,
        cursor_source: str,
        cursor_shape: int,
    ):
        self._qml_pointer_cursor.enter_shaped(cursor_source, cursor_shape)

    def update_qml_pointer_cursor(
        self,
        cursor_source: str,
        cursor_shape: int,
    ):
        self._qml_pointer_cursor.update_shaped(cursor_source, cursor_shape)

    def end_qml_shaped_pointer_cursor(self, cursor_source: str):
        self._qml_pointer_cursor.exit_shaped(cursor_source)

    def end_qml_pointer_cursor(self):
        self._qml_pointer_cursor.exit()

    def _reset_qml_pointer_cursor(self):
        self._qml_pointer_cursor.reset()

    def eventFilter(self, obj, event):
        if obj is getattr(self, "qml_widget", None) and event.type() == QEvent.Type.Leave:
            self._reset_qml_pointer_cursor()
        return super().eventFilter(obj, event)

    def _has_valid_urls(self, mime_data) -> bool:
        accepted = _meeting_drop_exts(self._document_conversion_service)
        return bool(
            mime_data
            and mime_data.hasUrls()
            and any(
                Path(url.toLocalFile()).suffix.lower() in accepted
                for url in mime_data.urls()
                if url.isLocalFile()
            )
        )

    def dragEnterEvent(self, event):
        if self._has_valid_urls(event.mimeData()):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if not self._has_valid_urls(event.mimeData()):
            super().dragMoveEvent(event)
            return
        event.acceptProposedAction()
        self.qml_widget.preview_external_drop(
            self,
            event.position().toPoint(),
        )

    def dragLeaveEvent(self, event):
        self.qml_widget.clear_external_drop_preview()
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        if not self._has_valid_urls(event.mimeData()):
            super().dropEvent(event)
            return
        accepted = _meeting_drop_exts(self._document_conversion_service)
        paths = [
            url.toLocalFile()
            for url in event.mimeData().urls()
            if url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() in accepted
        ]
        list_id, insert_idx, tree_id, structure_revision = self.qml_widget.external_drop_target(
            self,
            event.position().toPoint(),
        )
        if (
            tree_id != self.controller.treeIdentity()
            or structure_revision != self.controller.treeStructureRevision()
        ):
            event.ignore()
            return
        self.controller.add_files(paths, list_id, insert_idx)
        event.acceptProposedAction()

    def dispose(self):
        if self._disposed:
            return
        self._disposed = True
        self._post_frame_tasks_pending = False
        self._disconnect_post_frame_signal()
        try:
            for connection in self._controller_connections:
                QObject.disconnect(connection)
            self._controller_connections.clear()
            if hasattr(self, "catalog_bridge"):
                self.catalog_bridge.cleanup()
            if hasattr(self, "songs_bridge"):
                self.songs_bridge.cleanup()
            if hasattr(self, "qml_widget"):
                self.qml_widget.removeEventFilter(self)
                self.qml_widget.clear_scene()
        finally:
            if self.is_bound:
                self._destinations.detach_detail(self._saved_snapshot)

    def deleteLater(self):
        self.dispose()
        super().deleteLater()


# ── Memorial detail view (QML-based) ──────────────────────────────────────────


class _MemorialDetailView(QWidget):
    back_requested = Signal()
    play_requested = Signal(object)
    media_destination_requested = Signal(object)
    set_as_idle_requested = Signal(object)

    def __init__(
        self,
        md: "MemorialData",
        *,
        notifications=None,
        playback_protection,
        language_context: JWMediaLanguageContext,
        controller_factory: MeetingTreeControllerFactory,
        document_conversion_service: DocumentConversionService,
        jw_catalog_service_factory: Callable[[QObject], JWMediaCatalogService],
        jw_catalog_thumbnail_session_factory: JWCatalogThumbnailSessionFactory,
        jw_songs_store: JWSongsStore,
        parent=None,
    ):
        super().__init__(parent)
        self._md = md
        self._notifications = notifications
        self._playback_protection = playback_protection
        self._language_context = language_context
        self._controller_factory = controller_factory
        self._document_conversion_service = document_conversion_service
        self._jw_catalog_service_factory = jw_catalog_service_factory
        self._jw_catalog_thumbnail_session_factory = jw_catalog_thumbnail_session_factory
        self._jw_songs_store = jw_songs_store
        self._disposed = False
        self.setAcceptDrops(True)
        self._build()

    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.pill_color = PALETTE.warning
        self._refresh_shell_texts(update_context=False)

        lang_code = self._language_context.api_code
        self.controller = self._controller_factory.create(
            "memorial",
            self._language_context,
            parent=self,
        )
        self.controller.backRequested.connect(self.back_requested.emit)
        self.controller.projectRequested.connect(self.play_requested.emit)
        self.controller.addToDestinationRequested.connect(
            self.media_destination_requested.emit
        )
        self.controller.setAsIdleRequested.connect(self.set_as_idle_requested.emit)
        self.controller.pointerEntered.connect(self.begin_qml_pointer_cursor)
        self.controller.pointerCursorEntered.connect(self.begin_qml_shaped_pointer_cursor)
        self.controller.pointerCursorChanged.connect(self.update_qml_pointer_cursor)
        self.controller.pointerCursorExited.connect(self.end_qml_shaped_pointer_cursor)
        self.controller.pointerExited.connect(self.end_qml_pointer_cursor)
        self.controller.storageSaveFailed.connect(self._on_storage_save_failed)
        connect_media_duplicate_feedback(self.controller, self._notifications)

        self.catalog_bridge = JWMediaCatalogBridge(
            self._jw_catalog_service_factory,
            self._jw_catalog_thumbnail_session_factory,
            insertion_handler=self.controller.add_from_jw_catalog,
            parent=self,
        )
        self.catalog_bridge.set_language_code(lang_code)
        self.songs_bridge = JWSongsBridge(
            self._jw_songs_store,
            insertion_handler=self.controller.add_from_jw_catalog,
            thumbnail_session_factory=self._jw_catalog_thumbnail_session_factory,
            parent=self,
        )
        self._sync_songs_bridge_language()
        connect_media_picker_feedback(self.catalog_bridge, self._notifications)
        connect_media_picker_feedback(self.songs_bridge, self._notifications)
        self.controller.chromeChanged.connect(self._sync_catalog_placement)
        self.controller.stateChanged.connect(self._sync_catalog_placement)

        self.qml_widget = MeetingDetailQmlHost(
            controller=self.controller,
            catalog_bridge=self.catalog_bridge,
            songs_bridge=self.songs_bridge,
            meeting_pill=self.pill_text,
            meeting_date=self.date_text,
            pill_color=self.pill_color,
            no_items_text=self.no_items_text,
            playback_protection=self._playback_protection,
            parent=self,
        )
        self._qml_pointer_cursor = QmlPointerCursorState(self.qml_widget)
        self.qml_widget.installEventFilter(self)
        root.addWidget(self.qml_widget, stretch=1)
        self.controller.load_memorial(self._md)
        self._sync_catalog_placement()

    def _populate(self):
        if hasattr(self, "controller"):
            self.controller.load_memorial(self._md)

    def update_data(self, data: MemorialData) -> None:
        if self._disposed or data == self._md:
            return
        self._md = data
        self.controller.load_memorial(data)
        self._sync_catalog_placement()

    def _sync_catalog_placement(self):
        if not hasattr(self, "controller"):
            return
        playlist_ref = self.controller.placement_playlist_ref()
        if hasattr(self, "catalog_bridge"):
            self.catalog_bridge.set_playlist_ref(playlist_ref)
        if hasattr(self, "songs_bridge"):
            self.songs_bridge.set_playlist_ref(playlist_ref)

    def _on_storage_save_failed(self, tree_key: str, error: str) -> None:
        notify_meeting_tree_save_failed(self._notifications, tree_key, error)

    def _sync_songs_bridge_language(self):
        if not hasattr(self, "songs_bridge"):
            return
        _configure_songs_bridge_language(self.songs_bridge, self._language_context)

    def _refresh_shell_texts(self, *, update_context: bool = True):
        self.pill_text = _tr_ctx("_MemorialCard", "MEMORIAL")
        self.date_text = (
            format_single_date(self._md.memorial_date) if self._md.memorial_date else ""
        )
        self.no_items_text = _tr_ctx("_MemorialDetailView", "No media items found.")
        if update_context and hasattr(self, "qml_widget"):
            self.qml_widget.update_shell_texts(
                meeting_pill=self.pill_text,
                meeting_date=self.date_text,
                no_items_text=self.no_items_text,
            )

    def apply_theme(self) -> None:
        self.pill_color = PALETTE.warning
        if hasattr(self, "qml_widget"):
            self.qml_widget.set_pill_color(self.pill_color)
            self.qml_widget.apply_theme()
        if hasattr(self, "controller"):
            self.controller.refresh_theme()

    def changeEvent(self, event):
        if event.type() == QEvent.Type.LanguageChange:
            self._refresh_shell_texts()
            if hasattr(self, "controller"):
                self.controller.refresh_language()
        super().changeEvent(event)

    def begin_qml_pointer_cursor(self):
        self._qml_pointer_cursor.enter()

    def begin_qml_shaped_pointer_cursor(
        self,
        cursor_source: str,
        cursor_shape: int,
    ):
        self._qml_pointer_cursor.enter_shaped(cursor_source, cursor_shape)

    def update_qml_pointer_cursor(
        self,
        cursor_source: str,
        cursor_shape: int,
    ):
        self._qml_pointer_cursor.update_shaped(cursor_source, cursor_shape)

    def end_qml_shaped_pointer_cursor(self, cursor_source: str):
        self._qml_pointer_cursor.exit_shaped(cursor_source)

    def end_qml_pointer_cursor(self):
        self._qml_pointer_cursor.exit()

    def _reset_qml_pointer_cursor(self):
        self._qml_pointer_cursor.reset()

    def eventFilter(self, obj, event):
        if obj is getattr(self, "qml_widget", None) and event.type() == QEvent.Type.Leave:
            self._reset_qml_pointer_cursor()
        return super().eventFilter(obj, event)

    def _has_valid_urls(self, mime_data) -> bool:
        accepted = _meeting_drop_exts(self._document_conversion_service)
        return bool(
            mime_data
            and mime_data.hasUrls()
            and any(
                Path(url.toLocalFile()).suffix.lower() in accepted
                for url in mime_data.urls()
                if url.isLocalFile()
            )
        )

    def dragEnterEvent(self, event):
        if self._has_valid_urls(event.mimeData()):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if not self._has_valid_urls(event.mimeData()):
            super().dragMoveEvent(event)
            return
        event.acceptProposedAction()
        self.qml_widget.preview_external_drop(
            self,
            event.position().toPoint(),
        )

    def dragLeaveEvent(self, event):
        self.qml_widget.clear_external_drop_preview()
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        if not self._has_valid_urls(event.mimeData()):
            super().dropEvent(event)
            return
        accepted = _meeting_drop_exts(self._document_conversion_service)
        paths = [
            url.toLocalFile()
            for url in event.mimeData().urls()
            if url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() in accepted
        ]
        list_id, insert_idx, tree_id, structure_revision = self.qml_widget.external_drop_target(
            self,
            event.position().toPoint(),
        )
        if (
            tree_id != self.controller.treeIdentity()
            or structure_revision != self.controller.treeStructureRevision()
        ):
            event.ignore()
            return
        self.controller.add_files(paths, list_id, insert_idx)
        event.acceptProposedAction()

    def dispose(self):
        if self._disposed:
            return
        self._disposed = True
        if hasattr(self, "controller"):
            self.controller.cleanup()
        if hasattr(self, "catalog_bridge"):
            self.catalog_bridge.cleanup()
        if hasattr(self, "songs_bridge"):
            self.songs_bridge.cleanup()
        if hasattr(self, "qml_widget"):
            try:
                self.qml_widget.removeEventFilter(self)
            except Exception:  # noqa: BLE001 - Qt event-filter cleanup boundary
                log_ignored_exception(__name__, "Could not remove meeting detail event filter")
            self.qml_widget.clear_scene()

    def deleteLater(self):
        self.dispose()
        super().deleteLater()


# ── Main widget ───────────────────────────────────────────────────────────────


class MeetingsWidget(QWidget):
    """
    Main meetings page.
    Stack index 0 = overview  (navbar visible)
    Stack index 1+ = detail views (navbar hidden)
    """

    project_media = Signal(object)  # MeetingMedia
    media_destination_requested = Signal(object)
    set_as_idle_requested = Signal(object)

    def __init__(
        self,
        *,
        notifications=None,
        playback_protection,
        document_conversion_service: DocumentConversionService,
        cache_manager: MediaCacheManager,
        jw_catalog_service_factory: Callable[[QObject], JWMediaCatalogService],
        jw_catalog_thumbnail_session_factory: JWCatalogThumbnailSessionFactory,
        jw_songs_store: JWSongsStore,
        media_settings: MediaSettingsStore,
        destinations: MeetingDestinationService[MeetingTreeController],
        controller_factory: MeetingTreeControllerFactory,
        memorial_service_factory: Callable[[QObject], MemorialService],
        parent=None,
    ):
        super().__init__(parent)
        from ...bootstrap.startup_timeline import startup_timeline

        startup = startup_timeline()
        startup.mark("meetings_constructor_started")
        self._loading_placeholder = DeferredLoadingPlaceholder(
            self.tr("Loading…"),
            self,
        )
        self._notifications = notifications
        self._playback_protection = playback_protection
        self._monday = current_monday()
        self._details: dict[str, StudyDetailView | _MemorialDetailView] = {}
        self._clear_details_pending = False
        self._shell_ready = False
        self._snapshot_preparation: AsyncLoadHandle | None = None
        self._document_conversion_service = document_conversion_service
        self._cache_manager = cache_manager
        self._jw_catalog_service_factory = jw_catalog_service_factory
        self._jw_catalog_thumbnail_session_factory = jw_catalog_thumbnail_session_factory
        self._jw_songs_store = jw_songs_store
        self._media_settings = media_settings
        self._destinations = destinations
        self._preparation = destinations.preparation
        self._tree_controller_factory = controller_factory

        destinations.snapshots_changed.connect(self._on_snapshots_changed)
        destinations.snapshot_applied.connect(self._on_snapshot_applied)
        destinations.context_changed.connect(self._reload_language)
        destinations.linked_folder_root_changed.connect(self._set_memorial_sync_root)
        destinations.linked_folder_changed.connect(self._refresh_memorial_sync)
        self._preparation.state_changed.connect(self._on_preparation_state_changed)
        self._preparation.progress.connect(self._on_preparation_progress)
        self._preparation.error.connect(self._on_preparation_error)

        # ── Memorial service ───────────────────────────────────────────────────
        self._memorial_svc = memorial_service_factory(self)
        self._memorial_svc.asset_changed.connect(self._cache_manager.notify_cached_threadsafe)
        self._set_memorial_lang_from_mgr()
        self._memorial_svc.memorial_ready.connect(self._on_memorial_ready)
        self._memorial_svc.memorial_status.connect(self._on_memorial_status)
        self._memorial_svc.state_changed.connect(self._refresh_memorial_card)
        self._memorial_svc.memorial_progress.connect(self._on_memorial_progress)
        startup.mark("meetings_memorial_service_ready")

        self._auto_download_timer = QTimer(self)
        self._auto_download_timer.setSingleShot(True)
        self._auto_download_timer.timeout.connect(self.sync_automatic_downloads)
        self._maintenance_timer = QTimer(self)
        self._maintenance_timer.setInterval(6 * 60 * 60 * 1000)
        self._maintenance_timer.timeout.connect(self._maintain_prepared_meetings)
        self._maintenance_timer.start()

        self.preparation_handle = IncrementalLoadHandle(
            (
                self._build_root,
                self._build_navbar,
                self._build_overview,
                self._install_overview,
                lambda: self._overview.install_content(),
                lambda: self._overview.build_mwb_card(),
                lambda: self._overview.populate_mwb_card(),
                lambda: self._overview.build_wt_card(),
                lambda: self._overview.populate_wt_card(),
                lambda: self._overview.build_memorial_card(),
                lambda: self._overview.populate_memorial_card(),
                self._finish_initial_shell,
            ),
            self,
        )
        startup.mark("meetings_preparation_ready")

    def _finish_initial_shell(self) -> None:
        self._overview.finish_build()
        self._navbar.update_week(self._monday)
        self._loading_placeholder.finish()
        self._shell_ready = True
        from ...bootstrap.startup_timeline import startup_timeline

        startup_timeline().mark("meetings_shell_built")
        self._auto_download_timer.start(3000)
        key = self._preparation_key(self._monday)
        generation = self._destinations.snapshot_generation
        self._snapshot_preparation = AsyncLoadHandle(
            lambda: (key, generation, self._destinations.read_snapshots(key)),
            self._apply_initial_snapshots,
            self,
            thread_name_prefix="meeting-startup",
        )
        self._snapshot_preparation.start()
        self.update()

    def _apply_initial_snapshots(
        self,
        result: tuple[MeetingPreparationKey, int, dict[str, MeetingTreeSnapshot]],
    ) -> None:
        key, generation, snapshots = result
        if key != self._preparation_key(self._monday):
            return
        self._destinations.accept_initial_snapshots(key, generation, snapshots)
        self._on_snapshots_changed(key)
        monday = key.monday
        self._destinations.refresh_week_content(monday)
        if self._memorial_svc.is_memorial_week(monday) and (
            self._media_settings.meetings_auto_download()
            or self._memorial_svc.has_prepared_content()
        ):
            self._memorial_svc.load()

    def _current_media_context(self) -> JWMediaLanguageContext:
        return self._destinations.media_context

    def _preparation_key(self, monday: date) -> MeetingPreparationKey:
        return self._destinations.week_key(monday)

    def _ensure_week(
        self,
        monday: date,
        *,
        force: bool = False,
        download_media: bool = False,
        priority: MeetingPreparationPriority = MeetingPreparationPriority.INTERACTIVE,
        origin: MeetingRequestOrigin = MeetingRequestOrigin.AUTOMATIC,
    ) -> MeetingPreparationState:
        return self._preparation.ensure_week(
            MeetingPreparationRequest(
                key=self._preparation_key(monday),
                force_refresh=force,
                download_media=download_media,
                priority=priority,
                origin=origin,
            )
        )

    def _maintain_prepared_meetings(self) -> None:
        oldest = selectable_meeting_weeks()[0]
        self._destinations.retire_expired_sessions()
        try:
            self._preparation.prune_expired()
        except (OSError, UnicodeError, ValueError):
            log_ignored_exception(__name__, "Meeting expiry deferred")
            return
        for detail_key in list(self._details):
            try:
                detail_day = date.fromisoformat(detail_key.split(":", 1)[1])
            except (IndexError, ValueError):
                continue
            if detail_day < oldest:
                self._discard_detail(detail_key)
        if self._monday < oldest:
            self._navigate_to(current_monday())
        self._destinations.request_assets_collection()
        if self._memorial_svc.has_prepared_content():
            self._memorial_svc.load()
        for monday in selectable_meeting_weeks():
            self._preparation.maintain_prepared(self._preparation_key(monday))

    def sync_automatic_downloads(self) -> None:
        self._maintain_prepared_meetings()
        if not self._media_settings.meetings_auto_download():
            self._preparation.cancel_automatic_downloads()
            return
        monday = current_monday()
        for target in (monday, monday + timedelta(weeks=1)):
            self._ensure_week(
                target,
                download_media=True,
                priority=MeetingPreparationPriority.BACKGROUND,
            )

    @Slot(bool)
    def set_automatic_download_enabled(self, enabled: bool) -> None:
        if enabled:
            self.sync_automatic_downloads()
        else:
            self._preparation.cancel_automatic_downloads()

    def _set_memorial_lang_from_mgr(self):
        """
        Apply the JW media language to the Memorial service.
        Always use the effective media language, not the interface fallback.
        """
        context = self._current_media_context()
        self._memorial_svc.set_lang(context.api_code)

    def _build(self):
        self._build_root()
        self._build_navbar()
        self._build_overview()
        self._install_overview()

    def _build_root(self) -> None:
        self._root_layout = QVBoxLayout(self)
        self._root_layout.setContentsMargins(0, 0, 0, 0)
        self._root_layout.setSpacing(0)

    def _build_navbar(self) -> None:
        self._navbar = WeekNavBar()
        self._navbar.prev_week.connect(self._go_prev)
        self._navbar.next_week.connect(self._go_next)
        self._navbar.home_requested.connect(self._go_home)
        self._navbar.pick_requested.connect(self._show_picker)
        self._root_layout.addWidget(self._navbar)

    def _build_overview(self) -> None:
        self._stack = QStackedWidget()
        self._stack.setStyleSheet(f"background:{PALETTE.bg0};")
        self._overview = Overview(defer_cards=True)
        self._overview.open_mwb.connect(lambda: self._open_detail("mwb"))
        self._overview.open_wt.connect(lambda: self._open_detail("wt"))
        self._overview.open_memorial.connect(self._open_memorial_detail)
        self._overview.update_mwb.connect(lambda: self._update_meeting("mwb"))
        self._overview.update_wt.connect(lambda: self._update_meeting("wt"))
        self._overview.repair_mwb.connect(lambda: self._repair_meeting("mwb"))
        self._overview.repair_wt.connect(lambda: self._repair_meeting("wt"))
        self._overview.update_memorial.connect(lambda: self._memorial_svc.load(force=True))
        self._overview.repair_memorial.connect(self._memorial_svc.repair_saved)

    def _install_overview(self) -> None:
        self._stack.addWidget(self._overview)
        self._root_layout.addWidget(self._stack, stretch=1)

    def apply_theme(self) -> None:
        self.setStyleSheet(f"background:{PALETTE.bg0};")
        if not hasattr(self, "_stack"):
            self._loading_placeholder.refresh_theme()
        if hasattr(self, "_stack"):
            self._stack.setStyleSheet(f"background:{PALETTE.bg0};")
        if hasattr(self, "_navbar"):
            self._navbar.apply_theme()
        if hasattr(self, "_overview"):
            self._overview.apply_theme()
            self._refresh_overview_cards(self._monday)
        for detail in getattr(self, "_details", {}).values():
            if hasattr(detail, "apply_theme"):
                detail.apply_theme()

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.LanguageChange and not hasattr(self, "_stack"):
            self._loading_placeholder.set_text(self.tr("Loading…"))
        super().changeEvent(event)

    # ── Navigation ────────────────────────────────────────────────────────────

    def _go_prev(self):
        self._go_overview()
        self._navigate_to(self._monday - timedelta(weeks=1))

    def _go_next(self):
        self._go_overview()
        self._navigate_to(self._monday + timedelta(weeks=1))

    def _go_home(self):
        self._go_overview()
        self._navigate_to(current_monday())

    def _go_overview(self):
        self._stack.setCurrentIndex(0)
        self._navbar.setVisible(True)
        self._schedule_clear_details()

    def _schedule_clear_details(self):
        if self._clear_details_pending:
            return
        self._clear_details_pending = True
        QTimer.singleShot(0, self._clear_details)

    def _discard_detail(self, detail_key: str):
        detail = self._details.pop(detail_key, None)
        if detail is None:
            return
        if self._stack.currentWidget() is detail:
            self._stack.setCurrentIndex(0)
            self._navbar.setVisible(True)
        self._stack.removeWidget(detail)
        if hasattr(detail, "dispose"):
            detail.dispose()
        detail.deleteLater()

    def _clear_details(self):
        self._clear_details_pending = False
        for detail_key in list(self._details.keys()):
            self._discard_detail(detail_key)

    def _show_picker(self):
        popup = WeekPicker(
            self._monday,
            cache=self._preparation.loaded_week_data(self._current_media_context()),
        )
        popup.week_selected.connect(self._on_week_picked)
        popup.show_near(self._navbar)

    @Slot(object)
    def _on_week_picked(self, monday: date):
        self._go_overview()
        self._navigate_to(monday)

    def _navigate_to(self, monday: date, reload: bool = False):
        self._monday = monday
        snapshots = self._destinations.saved_snapshots(monday, refresh=True)
        db_label = snapshots.get("mwb").overview.title if snapshots.get("mwb") else ""
        self._navbar.update_week(monday, db_label)
        self._refresh_overview_cards(monday)
        self._destinations.refresh_week_content(monday)
        # Load Memorial media if this is the correct week.
        # MemorialService checks the seven-day window internally.
        if self._memorial_svc.is_memorial_week(monday) and (
            self._media_settings.meetings_auto_download()
            or self._memorial_svc.has_prepared_content()
        ):
            self._memorial_svc.load(force=reload)

    def _refresh_overview_cards(self, monday: date):
        snapshots = self._destinations.saved_snapshots(monday)
        mwb_snapshot = snapshots.get("mwb")
        wt_snapshot = snapshots.get("wt")
        if mwb_snapshot is not None:
            self._overview.mwb_card.set_saved(mwb_snapshot)
        else:
            self._apply_unavailable_card_state(self._overview.mwb_card, monday, "mwb")
        if wt_snapshot is not None:
            self._overview.wt_card.set_saved(wt_snapshot)
        else:
            self._apply_unavailable_card_state(self._overview.wt_card, monday, "wt")

        for pub_type, snapshot, card in (
            ("mwb", mwb_snapshot, self._overview.mwb_card),
            ("wt", wt_snapshot, self._overview.wt_card),
        ):
            if snapshot is not None:
                state = self._preparation.state(self._preparation_key(monday), pub_type)
                card.set_maintenance(
                    update_available=(
                        (
                            state.repair_requires_update
                            or state.update_available
                            or not snapshot.canonical_hash
                        )
                        and not self._preparation.policy.auto_update
                        and not state.refreshing
                    ),
                    repair_required=(
                        state.repair_required
                        and not self._preparation.policy.auto_recover_images
                        and not state.refreshing
                    ),
                )

        # ── Memorial card ──────────────────────────────────────────────────────
        is_memorial_week = self._memorial_svc.is_memorial_week(monday)
        mc = self._overview.memorial_card
        if not is_memorial_week:
            mc.setVisible(False)
        else:
            mc.setVisible(True)
            md = self._memorial_svc.get_data()
            if md is None:
                if self._media_settings.meetings_auto_download():
                    mc.set_loading()
                else:
                    mc.set_downloadable()
            elif md.status == "ready":
                mc.set_ready(md)
                self._apply_memorial_maintenance()
            elif md.status in ("not_yet", "past"):
                mc.setVisible(False)
            elif md.status == "not_found":
                mc.set_not_found()
            elif md.status == "deleted":
                mc.set_deleted()
            elif md.status == "empty":
                mc.set_empty()
            elif md.status == "error":
                mc.set_error()
            else:
                mc.set_loading()

    def _apply_unavailable_card_state(self, card, monday: date, pub_type: str) -> None:
        state = self._preparation.state(self._preparation_key(monday), pub_type)
        if state.source_status == "empty":
            card.set_empty()
        elif state.source_status == "not_found" or state.error == "NOT_FOUND":
            card.set_not_found()
        elif state.error:
            card.set_error()
        elif state.phase == MeetingPreparationPhase.IDLE:
            card.set_downloadable()
        else:
            card.set_loading()

    # ── Detail ────────────────────────────────────────────────────────────────

    def _open_detail(self, pub_type: str):
        key = self._monday.isoformat()
        snapshot = self._saved_snapshot_for(pub_type, self._monday)
        if snapshot is None:
            state = self._preparation.state(
                self._preparation_key(self._monday),
                pub_type,
            )
            if state.refreshing:
                return
            card = self._overview.mwb_card if pub_type == "mwb" else self._overview.wt_card
            card.set_loading()
            self._preparation.prepare_meeting(
                self._preparation_key(self._monday),
                pub_type,
                force=bool(state.error or state.source_status == "not_found"),
            )
            return
        wd = self._preparation.week_data(self._preparation_key(self._monday))
        if wd is None:
            wd = WeekData(monday=self._monday)
        detail_key = f"{pub_type}:{key}"
        if detail_key not in self._details:
            self._show_study_detail(pub_type, wd, snapshot)

        detail = self._details.get(detail_key)
        if detail is None:
            return
        self._navbar.setVisible(False)
        self._stack.setCurrentWidget(detail)

    def _update_meeting(self, pub_type: str) -> None:
        self._preparation.prepare_meeting(
            self._preparation_key(self._monday),
            pub_type,
            force=True,
        )

    def _repair_meeting(self, pub_type: str) -> None:
        self._preparation.repair_meeting(self._preparation_key(self._monday), pub_type)

    def _show_study_detail(
        self,
        pub_type: str,
        wd: WeekData,
        saved_snapshot: MeetingTreeSnapshot,
    ) -> None:
        detail_key = f"{pub_type}:{wd.monday.isoformat()}"
        d = StudyDetailView(
            pub_type,
            wd,
            notifications=self._notifications,
            playback_protection=self._playback_protection,
            language_context=self._current_media_context(),
            destinations=self._destinations,
            document_conversion_service=self._document_conversion_service,
            jw_catalog_service_factory=self._jw_catalog_service_factory,
            jw_catalog_thumbnail_session_factory=(self._jw_catalog_thumbnail_session_factory),
            jw_songs_store=self._jw_songs_store,
            saved_snapshot=saved_snapshot,
        )
        if not d.is_bound:
            d.deleteLater()
            return
        d.back_requested.connect(self._on_detail_back)
        d.play_requested.connect(self.project_media)
        d.media_destination_requested.connect(self.media_destination_requested)
        d.set_as_idle_requested.connect(self.set_as_idle_requested)
        self._stack.addWidget(d)
        self._details[detail_key] = d

    def _on_detail_back(self):
        self._go_overview()

    def _open_memorial_detail(self):
        md = self._memorial_svc.get_data()

        # Error / not-found: retry the load instead of silently ignoring the click.
        if md is None or md.status in ("error", "not_found"):
            self._overview.memorial_card.set_loading()
            self._memorial_svc.load(force=True)
            return

        if not md or md.status != "ready":
            return

        detail_key = f"memorial:{self._monday.isoformat()}"
        if detail_key not in self._details:
            d = _MemorialDetailView(
                md,
                notifications=self._notifications,
                playback_protection=self._playback_protection,
                language_context=self._current_media_context(),
                controller_factory=self._tree_controller_factory,
                document_conversion_service=self._document_conversion_service,
                jw_catalog_service_factory=self._jw_catalog_service_factory,
                jw_catalog_thumbnail_session_factory=(self._jw_catalog_thumbnail_session_factory),
                jw_songs_store=self._jw_songs_store,
            )
            d.controller.set_sync_root(self._destinations.watched_folder)
            d.back_requested.connect(self._on_detail_back)
            d.play_requested.connect(self.project_media)
            d.media_destination_requested.connect(self.media_destination_requested)
            d.set_as_idle_requested.connect(self.set_as_idle_requested)
            self._stack.addWidget(d)
            self._details[detail_key] = d

        self._navbar.setVisible(False)
        self._stack.setCurrentWidget(self._details[detail_key])

    # ── Preparation callbacks ─────────────────────────────────────────────────

    @Slot(object)
    def _on_snapshot_applied(self, snapshot: MeetingTreeSnapshot) -> None:
        detail = self._details.get(f"{snapshot.pub_type}:{snapshot.monday.isoformat()}")
        if isinstance(detail, StudyDetailView):
            detail.update_snapshot(snapshot)

    @Slot(object)
    def _on_snapshots_changed(self, key: MeetingPreparationKey) -> None:
        if self._shell_ready and key == self._preparation_key(self._monday):
            snapshot = self._saved_snapshot_for("mwb", self._monday)
            self._navbar.update_week(self._monday, snapshot.overview.title if snapshot else "")
            self._refresh_overview_cards(self._monday)

    @Slot(object, str, object)
    def _on_preparation_state_changed(
        self,
        key: MeetingPreparationKey,
        _pub_type: str,
        _state: MeetingPreparationState,
    ) -> None:
        if self._shell_ready and key == self._preparation_key(self._monday):
            self._refresh_overview_cards(self._monday)

    @Slot(object, str, int)
    def _on_preparation_progress(
        self,
        key: MeetingPreparationKey,
        pub_type: str,
        percent: int,
    ) -> None:
        if not self._shell_ready or key != self._preparation_key(self._monday):
            return
        if self._saved_snapshot_for(pub_type, key.monday) is not None:
            return
        card = self._overview.mwb_card if pub_type == "mwb" else self._overview.wt_card
        card.set_progress(percent)

    @Slot(object, str, str)
    def _on_preparation_error(
        self,
        key: MeetingPreparationKey,
        pub_type: str,
        _message: str,
    ) -> None:
        if self._shell_ready and key == self._preparation_key(self._monday):
            self._refresh_overview_cards(self._monday)

    # ── Memorial callbacks ────────────────────────────────────────────────────

    @Slot()
    def _refresh_memorial_card(self) -> None:
        if self._memorial_svc.is_memorial_week(self._monday):
            self._refresh_overview_cards(self._monday)

    def _apply_memorial_maintenance(self) -> None:
        service = self._memorial_svc
        self._overview.memorial_card.set_maintenance(
            update_available=(
                (service.repair_requires_update or service.update_available)
                and not service.content_policy.auto_update
            ),
            repair_required=(
                service.repair_required and not service.content_policy.auto_recover_images
            ),
        )

    @Slot(object)
    def _on_memorial_ready(self, md: "MemorialData"):
        """Memorial data loaded; update the card if this is the correct week."""
        if self._memorial_svc.is_memorial_week(self._monday):
            mc = self._overview.memorial_card
            mc.setVisible(True)
            mc.set_ready(md)
            self._apply_memorial_maintenance()
            detail = self._details.get(f"memorial:{self._monday.isoformat()}")
            if isinstance(detail, _MemorialDetailView):
                detail.update_data(md)

    @Slot(str)
    def _on_memorial_status(self, status: str):
        if not self._memorial_svc.is_memorial_week(self._monday):
            return
        mc = self._overview.memorial_card
        if status in ("not_yet", "past"):
            mc.setVisible(False)
        elif status == "empty":
            mc.setVisible(True)
            mc.set_empty()
        elif status == "not_found":
            mc.setVisible(True)
            mc.set_not_found()
        elif status == "deleted":
            mc.setVisible(True)
            mc.set_deleted()
        elif status == "error":
            mc.setVisible(True)
            mc.set_error()
        elif status == "loading":
            mc.setVisible(True)
            mc.set_loading()

    @Slot(int)
    def _on_memorial_progress(self, pct: int):
        if self._memorial_svc.is_memorial_week(self._monday):
            self._overview.memorial_card.set_progress(pct)

    # ── Language ──────────────────────────────────────────────────────────────

    @Slot()
    def _reload_language(self):
        self._set_memorial_lang_from_mgr()
        if not self._shell_ready:
            return
        self._clear_details()
        self._overview.mwb_card.set_loading()
        self._overview.wt_card.set_loading()
        self._overview.memorial_card.set_loading()
        self._navigate_to(self._monday, reload=True)
        self.sync_automatic_downloads()

    # ── Public ────────────────────────────────────────────────────────────────

    @Slot(str)
    def _set_memorial_sync_root(self, path: str) -> None:
        for detail in self._details.values():
            if isinstance(detail, _MemorialDetailView):
                detail.controller.set_sync_root(path)

    @Slot()
    def _refresh_memorial_sync(self) -> None:
        self._set_memorial_sync_root(self._destinations.watched_folder)

    def _saved_snapshot_for(self, pub_type: str, monday: date) -> MeetingTreeSnapshot | None:
        return self._destinations.saved_snapshots(monday).get(pub_type)

    def cleanup(self) -> None:
        """Release the page's views and their visual observers."""
        self._shell_ready = False
        self.preparation_handle.cancel()
        if self._snapshot_preparation is not None:
            self._snapshot_preparation.cancel()
        timer = getattr(self, "_auto_download_timer", None)
        if timer:
            timer.stop()
        self._maintenance_timer.stop()
        self._clear_details()
        try:
            self._memorial_svc.shutdown(delete_when_stopped=True)
        except Exception:  # noqa: BLE001 - background service shutdown boundary
            log_ignored_exception(__name__, "Could not shut down memorial service")
