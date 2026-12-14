"""
meeting_tree_controller.py - Solin
==================================
QML controller for meeting trees.

Meetings keep their own persistence and merge rules while publishing the same
immutable media-tree snapshots used by playlists.
"""

from __future__ import annotations

import copy
import logging
import os
import random
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TYPE_CHECKING

from PySide6.QtCore import (
    QObject,
    Property,
    QCoreApplication,
    QT_TRANSLATE_NOOP,
    QTimer,
    QUrl,
    Qt,
    Signal,
    Slot,
)
from PySide6.QtGui import QDesktopServices, QImage, QPixmap
from PySide6.QtWidgets import QFileDialog, QMessageBox, QDialog, QWidget

from solin.core.media.virtual_sources import NON_FILE_URL_PREFIXES
from ...core.media.cache import MediaCacheManager
from ...core.media.destinations import MediaDestinationOutcome, create_media_destination_request
from ...core.i18n.strings import tr_document_page_title, tr_item_count
from ...core.media.profile_store import ProfileMediaStore
from ...core.media.thumbnail_store import ThumbnailStore
from ...core.media.thumbnail_identity import (
    thumbnail_source_fingerprint,
    thumbnail_storage_id,
)
from ...core.ingest.watched_folder_files import WatchedFolderFileStore
from ...core.foundation.constants import (
    DOCX_EXTS,
    JWPUB_EXTS,
    PDF_EXTS,
    PLAYLIST_EXTS,
    PPTX_EXTS,
)
from ...core.media.formats import MEDIA_EXTS
from ...core.media.identity import media_identity, partition_media_items
from ...core.media.insertion import MediaInsertPayload, MediaInsertResult
from ...core.media.operations import (
    MediaOperationCancelled,
    MediaOperationPresentation,
    MediaOperationProgress,
    MediaOperationSpec,
    MediaOperationState,
)
from ...core.media.removal import (
    MediaRemovalResult, select_media_ids, without_media,
)
from ...ui.dialogs.media_removal import (
    ContainerRemovalChoice, confirm_additional_media_removal, confirm_container_removal,
    warn_playing_media_removal,
)
from ...core.media.playback_request import MediaTrim
from ...core.foundation.exception_logging import log_ignored_exception
from ...core.foundation.resource_keys import (
    child_folder_resource_claim,
    file_resource_key,
    folder_read_resource_claim,
    folder_resource_key,
)
from ...core.foundation.qt_threads import stop_owned_qthread
from ...core.foundation.runtime_paths import ProfilePaths, RuntimePaths
from ...core.foundation.thread_workers import CancellationFlag
from ...core.i18n.meeting_sections import (
    display_meeting_section_title,
)
from ...core.ingest.manifest import (
    CACHE_DIR_NAME,
    ManifestWriteError,
    cache_dir,
    retry_manifest_write,
)
from ...core.meetings.models import MemorialData
from ...core.meetings.folder_lifecycle import MeetingFolderDeletion, MeetingFolderDeletionResult
from ...core.meetings.tree_migrations import migrate_publication_subsections
from ...core.ingest.sync.journal import ReplicaSnapshot
from ...core.ingest.watched_folder_files import WatchedFolderCopyResult
from ...core.ingest.sync.discovery import CONTENT, DISCOVERED, RESOURCE, ResourceSuppressions
from ...core.ingest.sync.resources import automatic_occurrence_id, content_identity, portable_resource_key
from ...core.meetings.linked_folder_sync import (
    MeetingLinkedFolderSync,
    MeetingSyncCleanupPending,
    MeetingSyncInactive,
    MeetingSyncPending,
    MeetingSyncRecord,
    MeetingSyncError,
    MeetingSyncIdentity,
)
from ...core.meetings.catalog_placement import (
    MeetingCatalogPlaylistRef,
    build_meeting_catalog_playlist_ref,
)
from ...core.meetings.canonical_restore import (
    CanonicalTreeDiff,
    canonical_source_keys,
    canonical_tree_diff,
    restore_canonical_tree,
)
from ...core.meetings.media_nodes import (
    additional_meeting_media,
    create_jw_media_node,
    create_manual_media_node,
    create_part_media_node,
    create_playlist_media_node,
    meeting_media_from_ref,
    media_ref_title,
    playlist_item_from_meeting_node,
    playlist_item_media_url,
    should_accept_resolved_media_title,
)
from ...core.meetings.meeting_folder_imports import (
    find_meeting_folder_import_record,
    is_meeting_folder_source_supported,
    make_meeting_folder_import_record,
    meeting_folder_matches_tree,
    same_local_source,
    target_section_code_for_pub_type,
    upsert_meeting_folder_import_record,
)
from ...core.meetings.tree_builder import MeetingTreeBuilder
from ...core.meetings.tree_editing import (
    can_drop_tree_node,
    children_for_tree_target,
    find_tree_node,
    media_descendants,
    move_tree_node,
    parse_tree_list_id,
    replace_tree_node,
)
from ...core.meetings.tree_merger import (
    MeetingTreeMerger,
    media_identity_signature,
)
from ...core.meetings.tree_store import (
    MeetingTreeOverview,
    MeetingTreeSnapshot,
    MeetingTreeStore,
    meeting_snapshot_write_key,
)
from ...core.meetings.thumbnails import meeting_thumb_storage_id
from ...core.meetings.tree_types import Node, clone_nodes, count_media, iter_nodes, new_node_id
from ...core.projection.aspect_ratio import (
    DEFAULT_PROJECTION_ASPECT_RATIO,
    ProjectionAspectRatio,
)
from ...core.projection.idle_media import (
    create_idle_media_request,
    existing_idle_media_path,
)
from ...core.projection.image_framing import (
    ImageTransform,
    image_transform_from_record,
    image_transform_to_record,
    prepare_image_transform_for_aspect,
)
from ...core.playlists.jwl_import import playlist_items_from_jwl_document_items
from ...core.playlists.jwl_files import read_jwlplaylist_document
from ...core.meetings.colors import generate_section_hue
from ..playlist.dialogs import HuePickerDialog, NameDialog
from ...ui.media_info import MediaInfoQueue
from ...ui.qml.media_tree.meeting_session import MeetingTreeSession
from ...ui.qml.media_tree.placement import MediaPlacementBridge
from ...ui.qml.media_tree.state import MediaAvailability

if TYPE_CHECKING:
    from ...ui.qml.jwpub_selection import JwpubSelectionFactory
    from ...core.jw.jwpub_import_thread import JwpubImportThreadFactory
    from ...core.rendering.document_conversion import DocumentConversionService

_BIG_INDEX = 2**31 - 1
_DERIVED_MEDIA_SAVE_DEBOUNCE_MS = 200
_SYNC_SAVE_DEBOUNCE_MS = 180
_SYNC_SAVE_RETRY_DELAYS_MS = (100, 250, 500, 1_000, 2_000, 5_000, 10_000, 15_000)
_SYNC_SAVE_RETRY_BUDGET_SECONDS = 60.0

log = logging.getLogger(__name__)


def _media_identity_records_for_nodes(
    nodes: Sequence[Node],
) -> list[dict[str, Any]]:
    return [
        ref
        for node in iter_nodes(list(nodes))
        if node.get("type") == "media"
        and isinstance((ref := node.get("media_ref")), dict)
    ]


def _partition_meeting_media_nodes(
    existing_records: Sequence[Mapping[str, Any]],
    nodes: Sequence[Node],
) -> tuple[list[Node], list[Node]]:
    media_entries = [
        (node, ref)
        for node in nodes
        if node.get("type") == "media"
        and isinstance((ref := node.get("media_ref")), dict)
    ]
    partition = partition_media_items(
        existing_records,
        [ref for _node, ref in media_entries],
    )
    accepted_refs = {id(ref) for ref in partition.unique_items}
    duplicate_refs = {id(ref) for ref in partition.duplicate_items}
    accepted_nodes = [
        node
        for node in nodes
        if node.get("type") != "media"
        or not isinstance((ref := node.get("media_ref")), dict)
        or id(ref) in accepted_refs
    ]
    duplicate_nodes = [
        node
        for node, ref in media_entries
        if id(ref) in duplicate_refs
    ]
    return accepted_nodes, duplicate_nodes


@dataclass(slots=True)
class _PendingSyncSave:
    folder: Path
    identity: MeetingSyncIdentity
    nodes: list[Node]
    deleted_source_keys: set[str]
    linked_folder_files: dict[str, str]
    meeting_folder_imports: dict[str, dict[str, Any]]
    canonical_reset_generation: int
    hidden_canonical_media: dict[str, Node]
    expected_revision: int
    next_attempt_at: float
    snapshot: ReplicaSnapshot | None = None
    generation: int = 1
    first_attempt_at: float | None = None
    retry_index: int = 0


@dataclass(frozen=True, slots=True)
class _DisabledSyncState:
    nodes: list[Node]
    hidden_canonical_media: dict[str, Node]
    linked_folder_files: dict[str, str]
    folder: Path
    cleanup_errors: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _CanonicalRestoreState:
    nodes: list[Node]
    linked_folder_files: dict[str, str]
    generation: int


@dataclass(frozen=True, slots=True)
class _MeetingSyncDiscovery:
    available: bool
    folder: Path | None = None
    record: MeetingSyncRecord | None = None
    active: bool = False
    cleanup_errors: tuple[str, ...] = ()
    detached_state: _DisabledSyncState | None = None
    cleanup_deferred: bool = False


@dataclass(frozen=True, slots=True)
class _MeetingFolderRecovery:
    deletion: MeetingFolderDeletion
    result: MeetingFolderDeletionResult


@dataclass(frozen=True, slots=True)
class _PreparedMeetingNodes:
    nodes: list[Node]
    linked_files: dict[str, str]
    created_files: tuple[WatchedFolderCopyResult, ...]


@dataclass(frozen=True, slots=True)
class _PendingExternalWrite:
    key: str
    generation: int
    node_ids: frozenset[str]
    complete: Callable[[Sequence[Node], bool, bool], None]
    staged_for_sync: bool


@dataclass(frozen=True, slots=True)
class _JwlMeetingImport:
    nodes: list[Node]
    created_paths: tuple[Path, ...]


def _dialog_parent(parent: QObject | None) -> QWidget | None:
    while parent is not None and not isinstance(parent, QWidget):
        parent = parent.parent()
    return parent


def _reset_media_requests(controller: Any) -> None:
    info_queue = getattr(controller, "_info_queue", None)
    clear_info = getattr(info_queue, "clear", None)
    if callable(clear_info):
        clear_info()
    requests = getattr(controller, "_info_request_by_token", None)
    if requests is not None:
        requests.clear()
    active = getattr(controller, "_active_info_requests", None)
    if active is not None:
        active.clear()


def _emit_controller_state_changed(controller: Any) -> None:
    controller.stateChanged.emit()


_PLAYLIST_EDIT_CONTEXT = "PlaylistEditView"
_CANONICAL_RESTORE_CONTEXT = "MeetingCanonicalRestore"
_RESTORE_CONFIRM_SOURCE = QT_TRANSLATE_NOOP(
    "MeetingCanonicalRestore",
    "Restore the official meeting content?\n\nManually added content, trims, framing and expanded state will be kept.",
)
_RESTORE_TITLE_SOURCE = QT_TRANSLATE_NOOP(
    "MeetingCanonicalRestore",
    "Restore official meeting content",
)


class _SyncRecoveryPending(Exception):
    """An edit may be published, but neither durable copy can be confirmed yet."""


class MeetingTreeController(QObject):
    backRequested = Signal()
    projectRequested = Signal(object)
    addToDestinationRequested = Signal(object)
    setAsIdleRequested = Signal(object)
    pointerEntered = Signal()
    pointerCursorEntered = Signal(str, int)
    pointerCursorChanged = Signal(str, int)
    pointerCursorExited = Signal(str)
    pointerExited = Signal()

    stateChanged = Signal()
    chromeChanged = Signal()
    markerEditRequested = Signal(str)
    syncStateChanged = Signal()
    canonicalStateChanged = Signal()
    canonicalMediaRecoveryRequested = Signal(str, str)  # tree_key, missing local source
    storageSaved = Signal(str)  # tree_key
    storageSaveFailed = Signal(str, str)  # tree_key, error message
    mediaAlreadyAdded = Signal(str, str)  # title, stable identity token
    _syncSaveCompleted = Signal(str, int, object, object)

    def __init__(
        self,
        service,
        *,
        meeting_type: str,
        language_code: str,
        store: MeetingTreeStore,
        profile_media_store: ProfileMediaStore,
        meeting_thumbnail_store: ThumbnailStore,
        watched_folder_file_store: WatchedFolderFileStore,
        jwpub_import_thread_factory: JwpubImportThreadFactory,
        jwpub_selection_factory: JwpubSelectionFactory,
        document_conversion_service: DocumentConversionService,
        profile_paths: ProfilePaths,
        runtime_paths: RuntimePaths,
        cache_manager: MediaCacheManager,
        media_tree_runtime,
        linked_folder_sync: MeetingLinkedFolderSync,
        media_info_queue_factory: Callable[[QObject], MediaInfoQueue],
        projection_aspect_ratio_provider: Callable[[], object] | None = None,
        active_media_paths_provider: Callable[[], Sequence[str]] | None = None,
        fallback_language_code: str = "",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._part_placement = MediaPlacementBridge(self)
        self._svc = service
        self._meeting_type = meeting_type
        self._language_code = language_code or "E"
        self._fallback_language_code = fallback_language_code or self._language_code
        self._store = store
        self._profile_media_store = profile_media_store
        self._meeting_thumbnail_store = meeting_thumbnail_store
        self._watched_folder_file_store = watched_folder_file_store
        self._jwpub_import_thread_factory = jwpub_import_thread_factory
        self._jwpub_selection_factory = jwpub_selection_factory
        self._jwpub_origin_generation = 0
        self._document_conversion_service = document_conversion_service
        self._profile_paths = profile_paths
        self._runtime_paths = runtime_paths
        self._media_cache_manager = cache_manager
        self._media_tree_runtime = media_tree_runtime
        self._projection_aspect_ratio_provider = projection_aspect_ratio_provider or (
            lambda: DEFAULT_PROJECTION_ASPECT_RATIO
        )
        self._builder = MeetingTreeBuilder(
            media_fallback_title=lambda: QCoreApplication.translate("_MediaRow", "Media"),
        )
        self._sync_service = linked_folder_sync
        self._active_media_paths_provider = active_media_paths_provider or (lambda: ())
        self._nodes: list[Node] = []
        self._tree_key = ""
        self._canonical_hash = ""
        self._canonical_nodes: list[Node] = []
        self._canonical_reset_generation = 0
        self._hidden_canonical_media: dict[str, Node] = {}
        self._canonical_restore_available = False
        self._canonical_media_recovery_requests: set[str] = set()
        self._sync_identity: MeetingSyncIdentity | None = None
        self._sync_root = ""
        self._sync_folder = ""
        self._folder_state = "checking"
        self._folder_mutation_pending = False
        self._folder_deletion_persistence: dict[str, MeetingFolderDeletion] = {}
        self._pending_folder_delete: tuple[str, MeetingSyncIdentity, str, str] | None = None
        self._folder_delete_timer = QTimer(self)
        self._folder_delete_timer.setInterval(25)
        self._folder_delete_timer.timeout.connect(self._drain_folder_deletion)
        self._sync_available = False
        self._sync_enabled = False
        self._sync_busy = False
        self._sync_busy_message = ""
        self._modal_operation_id = ""
        self._modal_operation_cancellable = True
        media_tree_runtime.operations.operationChanged.connect(self._on_modal_operation_changed)
        self._sync_revision = 0
        self._sync_snapshot = ReplicaSnapshot()
        # Keep activation barriers per local snapshot, including when the user
        # navigates away while a write is still in flight.
        self._sync_binding_writes: dict[str, int] = {}
        self._unstaged_sync_edits: set[str] = set()
        self._sync_recovery_bases: dict[str, ReplicaSnapshot] = {}
        self._deferred_media_cleanup: list[tuple[str, str | None, str, str, str]] = []
        self._sync_refresh_generation = 0
        self._sync_refresh_operation_id = ""
        self._local_snapshot_generation = 0
        self._local_snapshot_operation_id = ""
        self._pending_sync_saves: dict[str, _PendingSyncSave] = {}
        self._sync_save_inflight: tuple[str, int] | None = None
        self._sync_save_future: Future[MeetingSyncRecord] | None = None
        self._sync_save_executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="meeting-manifest",
        )
        self._syncSaveCompleted.connect(self._on_sync_save_completed)
        self._sync_save_timer = QTimer(self)
        self._sync_save_timer.setSingleShot(True)
        self._sync_save_timer.timeout.connect(self._drain_sync_manifest_saves)
        self._sync_retry_timer = QTimer(self)
        self._sync_retry_timer.setSingleShot(True)
        self._sync_retry_timer.timeout.connect(self._request_sync_refresh)
        self._sync_transport_pending = False
        self._deleted_source_keys: set[str] = set()
        self._playlist_name = ""
        self._thumb_cache: dict[str, QPixmap] = {}
        self._thumb_versions: dict[str, int] = {}
        self._info_queue = media_info_queue_factory(self)
        self._info_queue.info_ready.connect(self._on_info_ready)
        self._info_queue.duration_ready.connect(self._on_duration_ready)
        self._info_queue.request_failed.connect(self._on_info_failed)
        self._info_request_by_token: dict[int, tuple[str, str, str, str]] = {}
        self._active_info_requests: set[tuple[str, str, str, str]] = set()
        self._next_token = 1
        self._resolve_to_node_id: dict[str, str] = {}
        self._resolve_to_identity: dict[str, tuple] = {}
        self._resolved_urls: dict[str, str] = {}
        self._cloud_progress_by_url: dict[str, float] = {}
        self._derived_media_patches: dict[
            str,
            tuple[tuple, dict[str, Any]],
        ] = {}
        self._derived_media_save_timer = QTimer(self)
        self._derived_media_save_timer.setSingleShot(True)
        self._derived_media_save_timer.setInterval(_DERIVED_MEDIA_SAVE_DEBOUNCE_MS)
        self._derived_media_save_timer.timeout.connect(self._flush_derived_media_patches)
        self._image_framing_save_pending = False
        self._image_framing_save_timer = QTimer(self)
        self._image_framing_save_timer.setSingleShot(True)
        self._image_framing_save_timer.setInterval(200)
        self._image_framing_save_timer.timeout.connect(self._flush_image_framing_save)
        self._pdf_threads: list[Any] = []
        self._jwpub_threads: list[Any] = []
        self._lo_threads: list[Any] = []
        self._linked_folder_files: dict[str, str] = {}  # file_path → node_id
        self._meeting_folder_imports: dict[str, dict[str, Any]] = {}
        self._meeting_folder_pending_sources: set[str] = set()
        self._meeting_folder_scan_generation = 0
        self._meeting_folder_scan_operation_id = ""
        self._local_edit_revision = 0
        self._external_write_receipts: list[_PendingExternalWrite] = []
        self._latest_snapshot_generation = 0
        self._detach_pending_persistence: set[str] = set()
        self._overview: MeetingTreeOverview | None = None
        self._connect_services()
        self._tree_session = MeetingTreeSession(
            media_tree_runtime,
            self._thumbnail_local_path,
            badge_provider=lambda media_type: self._badge_for({}, media_type),
            thumbnail_ready=self._accept_probed_thumbnail,
            parent=self,
        )
        self.stateChanged.connect(self._schedule_tree_snapshot)
        media_tree_runtime.registry.stateChanged.connect(self._on_presentation_state_changed)
        media_tree_runtime.snapshots.writeCompleted.connect(self._on_snapshot_write_completed)
        media_tree_runtime.snapshots.writeFailed.connect(self._on_snapshot_write_failed)

    @Property(QObject, constant=True)
    def treeSource(self):  # noqa: N802 - QML API
        return self._tree_session.source

    def _schedule_tree_snapshot(self, *_args: object) -> None:
        if not self._tree_key:
            return
        expected_owner = f"meeting:{self._tree_key}"
        if self._tree_session.owner_id != expected_owner:
            self._tree_session.activate(
                self._tree_key,
                self._nodes,
                resolved_urls=self._resolved_urls,
            )
        else:
            self._tree_session.refresh(
                self._nodes,
                resolved_urls=self._resolved_urls,
            )

    @Slot(str)
    def cancelOperation(self, operation_id: str) -> None:  # noqa: N802 - QML API
        self._media_tree_runtime.operations.cancel(operation_id)

    @Slot(str)
    def retryOperation(self, operation_id: str) -> None:  # noqa: N802 - QML API
        self._media_tree_runtime.operations.retry(operation_id)

    def refresh_theme(self) -> None:
        _emit_controller_state_changed(self)
        self._emit_section_counts()

    def refresh_language(self) -> None:
        _emit_controller_state_changed(self)

    def _reset_media_requests(self) -> None:
        _reset_media_requests(self)

    @property
    def thumb_cache(self) -> dict[str, QPixmap]:
        return self._thumb_cache

    @Property(str, notify=stateChanged)
    def playlistName(self):
        return self._playlist_name

    @Property(bool, notify=chromeChanged)
    def isTemp(self):
        return False

    @Property(bool, notify=chromeChanged)
    def isWatched(self):
        return False

    @Property(bool, notify=syncStateChanged)
    def syncEnabled(self):
        return self._sync_enabled

    @Property(bool, notify=syncStateChanged)
    def syncBusy(self):
        return self._sync_busy

    @Property(str, notify=syncStateChanged)
    def syncBusyMessage(self):
        return self._sync_busy_message

    @Property(bool, notify=syncStateChanged)
    def modalCancellable(self):
        return self._modal_operation_cancellable

    @Property(bool, notify=syncStateChanged)
    def syncPending(self):
        if self._tree_key in getattr(self, "_folder_deletion_persistence", {}):
            return True
        if not self._sync_folder:
            return False
        key = os.path.normcase(os.path.abspath(self._sync_folder))
        return key in self._pending_sync_saves or getattr(self, "_sync_transport_pending", False)

    @Property(str, notify=syncStateChanged)
    def folderPath(self):
        return self._sync_folder

    @Property(str, notify=syncStateChanged)
    def folderState(self):
        return self._folder_state

    @Property(bool, notify=syncStateChanged)
    def folderManagementAvailable(self):
        return bool(self._sync_root and self._sync_identity is not None)

    @Property(bool, notify=canonicalStateChanged)
    def canonicalRestoreAvailable(self):
        return self._canonical_restore_available

    def _canonical_diff(self) -> CanonicalTreeDiff:
        return canonical_tree_diff(
            getattr(self, "_canonical_nodes", []),
            getattr(self, "_nodes", []),
            getattr(self, "_deleted_source_keys", set()),
        )

    def _prune_deleted_source_keys(self) -> None:
        canonical_nodes = getattr(self, "_canonical_nodes", [])
        if canonical_nodes:
            valid_keys = canonical_source_keys(canonical_nodes)
            self._deleted_source_keys.intersection_update(valid_keys)
            hidden_media = getattr(self, "_hidden_canonical_media", {})
            self._hidden_canonical_media = {
                key: node for key, node in hidden_media.items() if key in valid_keys
            }

    def _refresh_canonical_restore_state(self) -> None:
        canonical_nodes = getattr(self, "_canonical_nodes", [])
        available = bool(
            canonical_nodes and MeetingTreeController._canonical_diff(self).has_changes
        )
        if available == getattr(self, "_canonical_restore_available", False):
            return
        self._canonical_restore_available = available
        signal = getattr(self, "canonicalStateChanged", None)
        if signal is not None:
            signal.emit()

    @Property(bool, notify=chromeChanged)
    def hasItems(self):
        return bool(self._nodes)

    @Property(str, notify=chromeChanged)
    def itemCountText(self):
        count = count_media(self._nodes)
        return tr_item_count(count)

    def placement_playlist_ref(self) -> MeetingCatalogPlaylistRef:
        return build_meeting_catalog_playlist_ref(
            self._nodes,
            section_title=display_meeting_section_title,
        )

    def add_external_media_items(
        self,
        items: list[dict[str, Any]],
        *,
        list_id: str = "root",
        insert_index: int = _BIG_INDEX,
        is_current: Callable[[], bool],
        completed: Callable[[MediaInsertResult], None],
    ) -> None:
        """Insert prepared playlist-shaped media through the meeting save path."""

        if not is_current() or self._children_for_target(*self._parse_list_id(list_id)) is None:
            completed(MediaInsertResult(target_valid=False))
            return
        candidate_indices = [
            index for index, item in enumerate(items) if isinstance(item, dict) and playlist_item_media_url(item)
        ]
        candidates = [items[index] for index in candidate_indices]
        existing = _media_identity_records_for_nodes(self._nodes)
        partition = partition_media_items(existing, candidates)
        # Pending copies reserve a placement but may still fail. They cannot
        # acknowledge another route's source files as duplicates.
        reservations = partition_media_items(
            self._media_identity_records(), partition.unique_items, match_within_batch=False,
        )
        nodes = [
            self._node_from_playlist_item(
                item,
                str(item.get("title") or QCoreApplication.translate("_MediaRow", "Media")),
            )
            for item in reservations.unique_items
        ]

        def inserted(committed: list[Node] | None) -> None:
            if committed is None:
                completed(MediaInsertResult(target_valid=False))
                return

            def settle(saved_nodes: Sequence[Node], storage_failed: bool, retain_pending: bool) -> None:
                committed_ids = {node["id"] for node in committed}
                candidate_by_node = {
                    node["id"]: partition.unique_indices[index]
                    for node, index in zip(nodes, reservations.unique_indices, strict=True)
                    if node["id"] in committed_ids
                }
                added = {}
                for node in iter_nodes(saved_nodes):
                    if (index := candidate_by_node.get(node["id"])) is not None:
                        ref = node.get("media_ref") or {}
                        added[index] = dict(candidates[index], url=str(
                            ref.get("file_path") or ref.get("jworg_url") or playlist_item_media_url(candidates[index])
                        ))
                stored_refs = _media_identity_records_for_nodes(saved_nodes)
                duplicates = partition_media_items(
                    [*stored_refs, *(candidates[index] for index in added)],
                    candidates,
                    match_within_batch=False,
                )
                duplicate_indices = [index for index in duplicates.duplicate_indices if index not in added]
                saved_paths = {str(ref.get("file_path") or ref.get("jworg_url") or "") for ref in stored_refs}
                completed(MediaInsertResult(
                    added_items=tuple(added[index] for index in sorted(added)),
                    duplicate_items=tuple(candidates[index] for index in duplicate_indices),
                    target_valid=not storage_failed and len(added) == len(candidate_by_node),
                    retained_items=tuple(
                        candidates[index] for index in candidate_by_node.values()
                        if retain_pending and index not in added
                    ),
                    storage_failed=storage_failed,
                    confirmed_item_indices=tuple(candidate_indices[index] for index in (*added, *duplicate_indices)),
                    existing_reference_urls=tuple(
                        url for index in duplicate_indices
                        if (url := playlist_item_media_url(candidates[index])) in saved_paths
                    ),
                ))

            MeetingTreeController._await_inserted_snapshot(self, committed, settle)

        if nodes:
            self._insert_nodes(
                list_id, insert_index, nodes, on_completed=inserted, is_current=is_current,
                report_duplicates=False,
            )
        else:
            inserted([])

    def has_pending_snapshot_write(self) -> bool:
        return self._media_tree_runtime.snapshots.has_pending_write(self._snapshot_storage_key())

    @Slot(str)
    def set_sync_root(self, watched_folder_path: str) -> None:
        self._flush_image_framing_save()
        root = watched_folder_path or ""
        if root != self._sync_root:
            self._folder_state = "checking"
        self._sync_root = root
        self._refresh_sync_availability()
        if self._tree_key:
            self._request_sync_refresh()

    def load_saved_tree(
        self,
        snapshot: MeetingTreeSnapshot,
        *,
        start_media_requests: bool = True,
    ) -> MeetingTreeSnapshot | None:
        """Load an already persisted meeting tree without building empty canonical data."""
        if not MeetingTreeController._flush_image_framing_save(self):
            return None
        if not MeetingTreeController._flush_derived_media_patches(self):
            return None
        cached_lookup = getattr(getattr(self, "_store", None), "cached_snapshot", None)
        latest = cached_lookup(snapshot.tree_key) if callable(cached_lookup) else None
        if latest is not None and latest.revision > snapshot.revision:
            snapshot = latest
        _reset_media_requests(self)
        self._meeting_type = snapshot.pub_type
        self._tree_key = snapshot.tree_key
        self._canonical_hash = snapshot.canonical_hash
        self._canonical_nodes = clone_nodes(snapshot.canonical_nodes)
        self._canonical_reset_generation = snapshot.canonical_reset_generation
        self._hidden_canonical_media = copy.deepcopy(snapshot.hidden_canonical_media)
        self._playlist_name = snapshot.overview.title or (
            QCoreApplication.translate("_PubCard", "Life & Ministry")
            if snapshot.pub_type == "mwb"
            else QCoreApplication.translate("_PubCard", "Watchtower Study")
        )
        self._overview = snapshot.overview
        self._sync_identity = MeetingSyncIdentity(
            tree_key=snapshot.tree_key,
            pub_type=snapshot.pub_type,
            monday=snapshot.monday,
            canonical_hash=snapshot.canonical_hash,
        )
        self._refresh_sync_availability()
        self._deleted_source_keys = set(snapshot.deleted_source_keys)
        self._linked_folder_files = dict(snapshot.linked_folder_files)
        self._meeting_folder_imports = copy.deepcopy(snapshot.meeting_folder_imports)
        pending_lookup = getattr(self, "_pending_sync_save_for_identity", None)
        pending_sync = pending_lookup(self._sync_identity) if callable(pending_lookup) else None
        if pending_sync is not None:
            self._nodes = MeetingTreeController._merge_snapshot_with_sync(
                self,
                snapshot,
                pending_sync.nodes,
                pending_sync.deleted_source_keys,
                getattr(pending_sync, "canonical_reset_generation", 0),
                getattr(pending_sync, "hidden_canonical_media", {}),
            )
            self._linked_folder_files = {
                **snapshot.linked_folder_files,
                **pending_sync.linked_folder_files,
            }
            self._meeting_folder_imports = {
                **copy.deepcopy(snapshot.meeting_folder_imports),
                **copy.deepcopy(pending_sync.meeting_folder_imports),
            }
            self._sync_folder = os.fspath(pending_sync.folder)
            self._sync_enabled = True
            self._sync_revision = pending_sync.expected_revision
            self._sync_snapshot = pending_sync.snapshot or ReplicaSnapshot()
            self._save_local_cache()
        else:
            MeetingTreeController._restore_local_sync_binding(self, snapshot)
            self._nodes = clone_nodes(snapshot.nodes)
            MeetingTreeController._stage_recovered_local_edit(self)
        self._meeting_folder_pending_sources.clear()
        if start_media_requests:
            MeetingTreeController.start_media_enrichment(self)
        self.chromeChanged.emit()
        self.syncStateChanged.emit()
        MeetingTreeController._refresh_canonical_restore_state(self)
        _emit_controller_state_changed(self)
        if pending_sync is None:
            self._request_sync_refresh()
        return snapshot

    def start_media_enrichment(self) -> None:
        """Start local-only presentation metadata work after the detail is visible."""
        self._start_media_requests()

    def _merge_snapshot_with_sync(
        self,
        snapshot: MeetingTreeSnapshot,
        sync_nodes: list[Node],
        sync_deleted_source_keys: set[str],
        sync_generation: int,
        sync_hidden_canonical_media: dict[str, Node],
    ) -> list[Node]:
        sync_nodes, sync_deleted_source_keys = MeetingTreeController._migrate_sync_publications(
            self, sync_nodes, sync_deleted_source_keys,
        )
        local_nodes = {str(node.get("id")): node for node in iter_nodes(snapshot.nodes)}
        for node in iter_nodes(sync_nodes):
            local = local_nodes.get(str(node.get("id")))
            if local is not None and media_identity_signature(local) == media_identity_signature(node):
                for field in ("resolved_url", "thumbnail_url", "base_duration_ticks"):
                    if local.get(field) not in (None, ""):
                        node[field] = copy.deepcopy(local[field])
        self._deleted_source_keys = set(sync_deleted_source_keys)
        self._canonical_reset_generation = sync_generation
        self._hidden_canonical_media = copy.deepcopy(sync_hidden_canonical_media)
        MeetingTreeController._prune_deleted_source_keys(self)
        return sync_nodes

    def load_memorial(self, md: MemorialData) -> None:
        canonical = self._builder.build_memorial(md)
        year = getattr(md, "year", 0) or (
            md.memorial_date.year if getattr(md, "memorial_date", None) else ""
        )
        date_key = md.memorial_date.isoformat() if md.memorial_date else str(year)
        self._playlist_name = QCoreApplication.translate("_MemorialCard", "MEMORIAL")
        self._overview = None
        self._tree_key = f"memorial:{date_key}:{self._language_code}:{year}"
        self._sync_identity = None
        self._sync_enabled = False
        self._sync_folder = ""
        self._sync_revision = 0
        self._sync_snapshot = ReplicaSnapshot()
        self._refresh_sync_availability()
        self._load_canonical(canonical)

    def _load_canonical(self, canonical: list[Node]) -> None:
        _reset_media_requests(self)
        self._canonical_nodes = clone_nodes(canonical)
        self._canonical_hash = self._builder.canonical_hash(canonical)
        if self._sync_identity is not None:
            self._sync_identity = MeetingSyncIdentity(
                tree_key=self._sync_identity.tree_key,
                pub_type=self._sync_identity.pub_type,
                monday=self._sync_identity.monday,
                canonical_hash=self._canonical_hash,
            )
        stored_snapshot = self._store.cached_snapshot(self._tree_key)
        if not self._store.loaded:
            self._apply_canonical_snapshot(canonical, None, persist=False)
            self._request_local_snapshot(canonical)
            return
        self._apply_canonical_snapshot(canonical, stored_snapshot)

    def _apply_canonical_snapshot(
        self,
        canonical: list[Node],
        stored_snapshot: MeetingTreeSnapshot | None,
        *,
        persist: bool = True,
    ) -> None:
        saved = clone_nodes(stored_snapshot.nodes) if stored_snapshot is not None else None
        self._canonical_reset_generation = (
            stored_snapshot.canonical_reset_generation if stored_snapshot is not None else 0
        )
        self._hidden_canonical_media = (
            copy.deepcopy(getattr(stored_snapshot, "hidden_canonical_media", {}))
            if stored_snapshot is not None
            else {}
        )
        self._deleted_source_keys = (
            set(stored_snapshot.deleted_source_keys) if stored_snapshot is not None else set()
        )
        self._linked_folder_files = (
            dict(stored_snapshot.linked_folder_files) if stored_snapshot is not None else {}
        )
        self._meeting_folder_imports = (
            copy.deepcopy(stored_snapshot.meeting_folder_imports)
            if stored_snapshot is not None
            else {}
        )
        pending_lookup = getattr(self, "_pending_sync_save_for_identity", None)
        pending_sync = pending_lookup(self._sync_identity) if callable(pending_lookup) else None
        if pending_sync is not None:
            pending_generation = getattr(
                pending_sync,
                "canonical_reset_generation",
                0,
            )
            if stored_snapshot is not None:
                saved = MeetingTreeController._merge_snapshot_with_sync(
                    self,
                    stored_snapshot,
                    pending_sync.nodes,
                    pending_sync.deleted_source_keys,
                    pending_generation,
                    getattr(pending_sync, "hidden_canonical_media", {}),
                )
            else:
                saved = clone_nodes(pending_sync.nodes)
                self._deleted_source_keys = set(pending_sync.deleted_source_keys)
                self._canonical_reset_generation = pending_generation
                self._hidden_canonical_media = copy.deepcopy(
                    getattr(pending_sync, "hidden_canonical_media", {})
                )
            self._linked_folder_files = {
                **self._linked_folder_files,
                **pending_sync.linked_folder_files,
            }
            self._meeting_folder_imports = {
                **self._meeting_folder_imports,
                **copy.deepcopy(pending_sync.meeting_folder_imports),
            }
            self._sync_folder = os.fspath(pending_sync.folder)
            self._sync_enabled = True
            self._sync_revision = pending_sync.expected_revision
            self._sync_snapshot = pending_sync.snapshot or ReplicaSnapshot()
        else:
            MeetingTreeController._restore_local_sync_binding(self, stored_snapshot)
        self._meeting_folder_pending_sources.clear()
        if saved is not None:
            migrate_publication_subsections(saved, canonical, self._deleted_source_keys)
        self._nodes = MeetingTreeMerger(
            canonical,
            self._deleted_source_keys,
        ).merge(saved)
        if persist:
            self._save()
        self._start_media_requests()
        self.chromeChanged.emit()
        self.syncStateChanged.emit()
        MeetingTreeController._refresh_canonical_restore_state(self)
        _emit_controller_state_changed(self)
        if pending_sync is None:
            self._request_sync_refresh()

    def _restore_local_sync_binding(self, stored: MeetingTreeSnapshot | None) -> None:
        self._folder_state = "checking"
        binding = stored.linked_sync if stored is not None else {}
        snapshot = binding.get("snapshot")
        self._sync_folder = str(binding.get("folder") or "")
        self._sync_enabled = bool(binding.get("enabled") and self._sync_folder)
        self._sync_snapshot = (
            ReplicaSnapshot.from_dict(snapshot) if isinstance(snapshot, dict) else ReplicaSnapshot()
        )
        self._sync_revision = len(self._sync_snapshot.operation_ids)
        self._sync_transport_pending = self._sync_enabled
        if self._sync_enabled and binding.get("staging_pending"):
            edits = getattr(self, "_unstaged_sync_edits", None)
            if edits is None:
                edits = self._unstaged_sync_edits = set()
            key = self._snapshot_storage_key()
            edits.add(key)
            bases = getattr(self, "_sync_recovery_bases", None)
            if bases is None:
                bases = self._sync_recovery_bases = {}
            bases[key] = self._sync_snapshot

    def _persist_sync_binding(self) -> None:
        """Keep edits behind a barrier until activation is saved on this device."""
        bindings = getattr(self, "_sync_binding_writes", None)
        if bindings is None:
            bindings = self._sync_binding_writes = {}
        bindings[self._snapshot_storage_key()] = 0
        try:
            queued = self._save_local_cache()
        except OSError as exc:
            log.warning("Could not queue meeting sync binding: %s", exc)
            self.storageSaveFailed.emit(self._tree_key, str(exc))
        else:
            if not queued:
                self.storageSaveFailed.emit(
                    self._tree_key, "Could not queue meeting sync binding persistence",
                )

    def _stage_recovered_local_edit(self, *, persist: bool = True) -> None:
        """Replay a locally saved edit once its sync binding is recoverable."""
        if not self._sync_enabled or not getattr(self, "_unstaged_sync_edits", None):
            return
        key = self._snapshot_storage_key()
        if key not in self._unstaged_sync_edits:
            return
        if key in getattr(self, "_sync_binding_writes", {}):
            return
        try:
            staged = self._schedule_sync_manifest_save()
        except (MeetingSyncError, OSError) as exc:
            # The sync queue owns retrying the locally persisted edit.
            log.warning("Could not stage locally recovered meeting edit: %s", exc)
            self.storageSaveFailed.emit(self._tree_key, str(exc))
            return
        if staged and not self._sync_snapshot.durability_pending:
            self._unstaged_sync_edits.discard(key)
            getattr(self, "_sync_recovery_bases", {}).pop(key, None)
            if persist:
                self._save_local_cache()

    def _request_local_snapshot(self, canonical: list[Node]) -> None:
        self._local_snapshot_generation += 1
        generation = self._local_snapshot_generation
        if self._local_snapshot_operation_id:
            self._media_tree_runtime.operations.cancel(self._local_snapshot_operation_id)
        tree_key = self._tree_key
        canonical_hash = self._canonical_hash
        canonical_nodes = clone_nodes(canonical)
        operation_id = f"meeting-local-load:{uuid.uuid4().hex}"
        self._local_snapshot_operation_id = operation_id

        def run(_progress, _cancellation):
            return self._store.snapshot(tree_key)

        def commit(value: object) -> None:
            if (
                generation != self._local_snapshot_generation
                or tree_key != self._tree_key
                or canonical_hash != self._canonical_hash
            ):
                return
            self._local_snapshot_operation_id = ""
            if value is not None and not isinstance(value, MeetingTreeSnapshot):
                raise TypeError("Meeting snapshot load returned an invalid result")
            self._apply_canonical_snapshot(canonical_nodes, value)

        def finished_without_result(*_args) -> None:
            if generation == self._local_snapshot_generation:
                self._local_snapshot_operation_id = ""

        submitted = self._media_tree_runtime.operations.submit(
            MediaOperationSpec(
                operation_id=operation_id,
                scope_id=f"meeting:{tree_key}",
                operation_type="meeting_local_snapshot_load",
                conflict_key=file_resource_key(self._store.path),
                presentation=MediaOperationPresentation.BACKGROUND,
                runner=run,
                commit=commit,
                priority=25,
                failed=finished_without_result,
                cancelled=finished_without_result,
            )
        )
        if not submitted:
            finished_without_result()

    def _cancel_local_snapshot(self) -> None:
        self._local_snapshot_generation = getattr(self, "_local_snapshot_generation", 0) + 1
        operation_id = getattr(self, "_local_snapshot_operation_id", "")
        if not operation_id:
            return
        self._media_tree_runtime.operations.cancel(operation_id)
        self._local_snapshot_operation_id = ""

    def _refresh_sync_availability(self) -> None:
        available = bool(self._sync_root and self._sync_identity is not None)
        if available == self._sync_available:
            return
        self._sync_available = available
        if not available:
            self._sync_enabled = False
            self._sync_folder = ""
            self._sync_revision = 0
            self._sync_snapshot = ReplicaSnapshot()
        self.syncStateChanged.emit()

    def _pending_sync_save_for_identity(
        self,
        identity: MeetingSyncIdentity | None,
    ) -> _PendingSyncSave | None:
        if identity is None:
            return None
        return next(
            (
                request
                for request in getattr(self, "_pending_sync_saves", {}).values()
                if request.identity.tree_key == identity.tree_key
            ),
            None,
        )

    def _request_sync_refresh(self) -> None:
        if (
            getattr(self, "_folder_mutation_pending", False)
            or self._tree_key in getattr(self, "_folder_deletion_persistence", {})
        ):
            return
        root = self._sync_root
        identity = self._sync_identity
        tree_key = self._tree_key
        if not root or identity is None or not tree_key:
            self._refresh_sync_availability()
            return
        self._sync_refresh_generation += 1
        generation = self._sync_refresh_generation
        if self._sync_refresh_operation_id:
            self._media_tree_runtime.operations.cancel(self._sync_refresh_operation_id)
        operation_id = f"meeting-sync-refresh:{uuid.uuid4().hex}"
        self._sync_refresh_operation_id = operation_id
        cached_folder = self._sync_folder
        cached_enabled = self._sync_enabled
        detach_pending = tree_key in getattr(self, "_detach_pending_persistence", set())
        pending_insertions = bool(self._tree_session.pending_nodes())
        local_revision = getattr(self, "_local_edit_revision", 0)
        cached_snapshot = getattr(self, "_sync_snapshot", ReplicaSnapshot())
        cached_nodes = clone_nodes(self._nodes) if cached_enabled else []
        cached_hidden = copy.deepcopy(self._hidden_canonical_media) if cached_enabled else {}
        recovery_nodes = cached_nodes if cached_enabled else clone_nodes(self._nodes)
        recovery_imports = copy.deepcopy(self._meeting_folder_imports)
        deletion_state_dir = self._store.path.parent / "meeting_folder_deletions"

        def run(_progress, _cancellation):
            deletion = MeetingFolderDeletion.pending_for(deletion_state_dir, Path(root), identity)
            if deletion is not None:
                result = deletion.reconcile(recovery_nodes, recovery_imports)
                if result.folder_exists is not None:
                    return _MeetingFolderRecovery(deletion, result)
                return _MeetingSyncDiscovery(
                    False, Path(cached_folder) if cached_folder else None, active=cached_enabled,
                )
            root_path = Path(root)
            if not root_path.is_dir():
                record = (
                    self._sync_service.resume_local_tree(Path(cached_folder), identity, cached_snapshot)
                    if cached_enabled and cached_folder else None
                )
                return _MeetingSyncDiscovery(
                    False,
                    Path(cached_folder) if cached_folder else None,
                    record,
                    active=cached_enabled,
                )
            folder = self._sync_service.locate_folder(
                root,
                identity,
                create=False,
            )
            if folder is None:
                return _MeetingSyncDiscovery(True)
            try:
                record = self._sync_service.load_tree(
                    root,
                    identity,
                    cleanup_inactive=False,
                )
            except MeetingSyncCleanupPending as exc:
                return _MeetingSyncDiscovery(
                    True,
                    folder,
                    active=False,
                    cleanup_errors=exc.errors,
                )
            except MeetingSyncPending:
                return _MeetingSyncDiscovery(True, folder, active=True)
            if record is None:
                if detach_pending or (not cached_enabled and pending_insertions):
                    return _MeetingSyncDiscovery(True, folder, cleanup_deferred=True)
                detached = None
                if cached_enabled:
                    try:
                        detached = MeetingTreeController._detach_sync_state(
                            self,
                            cached_nodes,
                            cached_hidden,
                            folder,
                            MeetingTreeController._durable_detached_dir(self),
                            _cancellation,
                        )
                    except OSError as exc:
                        return _MeetingSyncDiscovery(
                            True,
                            folder,
                            active=True,
                            cleanup_errors=(f"{CACHE_DIR_NAME}: {exc}",),
                        )
                if _cancellation.is_set():
                    raise MediaOperationCancelled("Meeting sync refresh cancelled")
                if detached is not None:
                    # Keep shared cache bytes until the GUI accepts this detach.
                    # Its tree may have changed while the worker was copying.
                    return _MeetingSyncDiscovery(True, folder, detached_state=detached)
                cleanup = self._sync_service.cleanup_inactive_tree(folder)
                return _MeetingSyncDiscovery(
                    True,
                    folder,
                    active=False,
                    cleanup_errors=cleanup.cleanup_errors,
                    detached_state=detached,
                )
            return _MeetingSyncDiscovery(True, folder, record, active=record is not None)

        def commit(value: object) -> None:
            if (
                generation != self._sync_refresh_generation
                or self._tree_key != tree_key
                or self._sync_identity != identity
            ):
                return
            self._sync_refresh_operation_id = ""
            if isinstance(value, _MeetingFolderRecovery):
                if local_revision != getattr(self, "_local_edit_revision", 0):
                    self._request_sync_refresh()
                    return
                MeetingTreeController._apply_folder_deletion_result(self, value.deletion, value.result)
                return
            if not isinstance(value, _MeetingSyncDiscovery):
                raise TypeError("Meeting sync discovery returned an invalid result")
            if value.detached_state is not None and (
                local_revision != getattr(self, "_local_edit_revision", 0)
                or cached_nodes != self._nodes
                or cached_hidden != self._hidden_canonical_media
            ):
                # A received disable must detach the current tree, including edits
                # accepted while its files were being copied in the background.
                self._request_sync_refresh()
                return
            self._apply_sync_discovery(value)

        def finished_without_result(*_args) -> None:
            if generation == self._sync_refresh_generation:
                self._sync_refresh_operation_id = ""
                self._folder_state = "unavailable"
                MeetingTreeController._mark_sync_transport_pending(self)

        submitted = self._media_tree_runtime.operations.submit(
            MediaOperationSpec(
                operation_id=operation_id,
                scope_id=f"meeting:{tree_key}",
                operation_type="meeting_sync_refresh",
                conflict_key=(
                    child_folder_resource_claim(cached_folder)
                    if cached_folder else folder_read_resource_claim(root)
                ),
                presentation=MediaOperationPresentation.BACKGROUND,
                runner=run,
                commit=commit,
                priority=-25,
                failed=finished_without_result,
                cancelled=finished_without_result,
            )
        )
        if not submitted:
            finished_without_result()

    def _cancel_sync_refresh(self) -> None:
        self._sync_refresh_generation += 1
        if not self._sync_refresh_operation_id:
            return
        self._media_tree_runtime.operations.cancel(self._sync_refresh_operation_id)
        self._sync_refresh_operation_id = ""

    def _apply_sync_discovery(self, discovery: _MeetingSyncDiscovery) -> None:
        self._folder_state = (
            "unavailable" if not discovery.available
            else "present" if discovery.folder is not None else "missing"
        )
        self._sync_available = discovery.available
        if not discovery.available and discovery.record is None:
            MeetingTreeController._mark_sync_transport_pending(self)
            return
        pending_lookup = getattr(self, "_pending_sync_save_for_identity", None)
        if callable(pending_lookup) and pending_lookup(self._sync_identity) is not None:
            return  # A local intent arrived while the background read was running.
        unstaged_edits = getattr(self, "_unstaged_sync_edits", None)
        if self._sync_enabled and unstaged_edits:
            storage_key = self._snapshot_storage_key()
            if storage_key in unstaged_edits:
                binding_pending = storage_key in getattr(self, "_sync_binding_writes", {})
                if discovery.active and not binding_pending:
                    MeetingTreeController._stage_recovered_local_edit(self)
                if discovery.active or binding_pending:
                    # A stale discovery must not replace an edit awaiting its journal.
                    MeetingTreeController._mark_sync_transport_pending(self)
                    return
        if not discovery.active:
            folder = discovery.folder or (Path(self._sync_folder) if self._sync_folder else None)
            if folder is not None:
                key = os.path.normcase(os.path.abspath(folder))
                self._pending_sync_saves.pop(key, None)
            self._sync_enabled = False
            if getattr(self, "_unstaged_sync_edits", None):
                self._unstaged_sync_edits.discard(self._snapshot_storage_key())
            if getattr(self, "_sync_recovery_bases", None):
                self._sync_recovery_bases.pop(self._snapshot_storage_key(), None)
            if discovery.detached_state is not None:
                self._nodes = discovery.detached_state.nodes
                self._hidden_canonical_media = (
                    discovery.detached_state.hidden_canonical_media
                )
                self._linked_folder_files = discovery.detached_state.linked_folder_files
            if discovery.detached_state is not None or any(
                tree_key == self._tree_key
                for tree_key, *_rest in getattr(self, "_deferred_media_cleanup", [])
            ):
                # Deactivation may arrive without a detached copy. Persist the
                # accepted logical deletion before releasing its owned files.
                self._detach_pending_persistence.add(self._tree_key)
            self._sync_folder = str(discovery.folder or "")
            self._sync_revision = 0
            self._sync_snapshot = ReplicaSnapshot()
            detach_pending = self._tree_key in getattr(self, "_detach_pending_persistence", set())
            self._sync_transport_pending = bool(
                discovery.cleanup_errors or discovery.cleanup_deferred or detach_pending
            )
            self._sync_busy_message = (
                QCoreApplication.translate("_PlaylistEditView", "Offline / Syncing")
                if self._sync_transport_pending else ""
            )
            if discovery.cleanup_errors or discovery.cleanup_deferred:
                self._sync_retry_timer.start(2_000)
            self._arm_sync_save_timer()
            self._save_local_cache()
            if not detach_pending and self._sync_root:
                self._request_meeting_folder_scan(self._sync_root)
            self.chromeChanged.emit()
            self.syncStateChanged.emit()
            _emit_controller_state_changed(self)
            return
        if discovery.record is None:
            newly_bound = not self._sync_enabled or self._sync_folder != str(
                discovery.folder or self._sync_folder
            )
            self._sync_enabled = True
            self._sync_folder = str(discovery.folder or self._sync_folder)
            MeetingTreeController._mark_sync_transport_pending(self)
            if newly_bound:
                MeetingTreeController._persist_sync_binding(self)
            else:
                self._save_local_cache()
            return
        record = discovery.record
        assert record is not None
        MeetingTreeController._update_sync_transport_state(self, record)
        previous = getattr(self, "_sync_snapshot", None)
        if self._sync_enabled and previous is not None and record.snapshot.token == previous.token:
            if not discovery.available:
                MeetingTreeController._mark_sync_transport_pending(self)
            elif self._sync_root:
                self._request_meeting_folder_scan(self._sync_root)
            if not (record.pending_count or record.waiting_count or record.resource_error):
                MeetingTreeController._release_deferred_media_cleanup(
                    self, published_document_id=record.snapshot.document_id,
                )
            return
        # Pending local edits are durably staged before a refresh can start.
        # The journal has already reconciled them; unioning cached nodes here
        # would turn a remote deletion into a fresh local insertion.
        newly_bound = not self._sync_enabled or getattr(self, "_sync_folder", "") != str(record.folder)
        MeetingTreeController._apply_sync_record(self, record)
        if not (record.pending_count or record.waiting_count or record.resource_error):
            MeetingTreeController._release_deferred_media_cleanup(
                self, published_document_id=record.snapshot.document_id,
            )
        if not discovery.available:
            MeetingTreeController._mark_sync_transport_pending(self)
        self._meeting_folder_pending_sources.clear()
        if newly_bound:
            MeetingTreeController._persist_sync_binding(self)
        else:
            self._save_local_cache()
        self._start_media_requests()
        self.chromeChanged.emit()
        self.syncStateChanged.emit()
        _emit_controller_state_changed(self)
        if discovery.available and self._sync_root:
            self._request_meeting_folder_scan(self._sync_root)

    def _mark_sync_transport_pending(self) -> None:
        # Loss of transport availability does not revoke the user's sync intent
        # or its causal base. Further edits must continue into the local outbox.
        self._sync_transport_pending = True
        self._sync_busy_message = QCoreApplication.translate("_PlaylistEditView", "Offline / Syncing")
        timer = getattr(self, "_sync_retry_timer", None)
        if timer is not None:
            timer.start(2_000)
        self.syncStateChanged.emit()

    def _update_sync_transport_state(self, record: MeetingSyncRecord) -> None:
        pending = bool(record.pending_count or record.waiting_count or record.resource_error)
        self._sync_transport_pending = pending
        timer = getattr(self, "_sync_retry_timer", None)
        if timer is not None:
            timer.start(2_000) if pending else timer.stop()
        self._sync_busy_message = QCoreApplication.translate("_PlaylistEditView", "Offline / Syncing") if pending else ""
        self.syncStateChanged.emit()

    def _apply_sync_record(self, record: MeetingSyncRecord) -> None:
        MeetingTreeController._update_sync_transport_state(self, record)
        self._nodes, self._deleted_source_keys = MeetingTreeController._migrate_sync_publications(
            self, record.nodes, record.deleted_source_keys,
        )
        self._linked_folder_files = record.linked_folder_files
        self._meeting_folder_imports = record.meeting_folder_imports
        self._canonical_reset_generation = getattr(
            record,
            "canonical_reset_generation",
            0,
        )
        self._hidden_canonical_media = copy.deepcopy(getattr(record, "hidden_canonical_media", {}))
        MeetingTreeController._prune_deleted_source_keys(self)
        self._sync_folder = str(record.folder)
        self._sync_enabled = True
        self._sync_revision = record.revision
        self._sync_snapshot = record.snapshot
        MeetingTreeController._refresh_canonical_restore_state(self)

    def _migrate_sync_publications(
        self, nodes: list[Node], deleted: set[str],
    ) -> tuple[list[Node], set[str]]:
        nodes = clone_nodes(nodes)
        deleted = set(deleted)
        migrate_publication_subsections(
            nodes, clone_nodes(getattr(self, "_canonical_nodes", [])), deleted,
        )
        return nodes, deleted

    # ── Meeting-folder autoimport ────────────────────────────────────────────

    def _request_meeting_folder_scan(self, watched_folder_path: str) -> None:
        """Scan meeting-targeted subfolders and import direct source files.

        - ``MW`` folders → ``lac`` section of the midweek tree
        - ``WE`` folders → ``public_talk`` section of the weekend tree

        Sources keep the same linked-folder meeting semantics as direct media:
        local items are tracked for availability and removal deletes their file.
        Processing state follows the active persistence target: local store when
        sync is off, operation journal when sync is on.
        """
        if (
            not watched_folder_path or not self._tree_key
            or getattr(self, "_folder_mutation_pending", False)
        ):
            return

        # Determine which monday this tree belongs to
        # tree_key format: "<pub_type>:<monday>:<lang>:<issue>"
        parts = self._tree_key.split(":")
        if len(parts) < 2:
            return
        tree_monday = parts[1]  # ISO date string
        tree_pub_type = parts[0]  # "mwb" or "wt"
        self._meeting_folder_scan_generation += 1
        generation = self._meeting_folder_scan_generation
        if self._meeting_folder_scan_operation_id:
            self._media_tree_runtime.operations.cancel(self._meeting_folder_scan_operation_id)
        operation_id = f"meeting-folder-scan:{uuid.uuid4().hex}"
        self._meeting_folder_scan_operation_id = operation_id
        tree_key = self._tree_key
        local_revision = getattr(self, "_local_edit_revision", 0)
        sync_enabled = self._sync_enabled

        def run(_progress, _cancellation):
            return self._watched_folder_file_store.scan_meeting_sources(watched_folder_path)

        def commit(value: object) -> None:
            if generation != self._meeting_folder_scan_generation or self._tree_key != tree_key:
                return
            self._meeting_folder_scan_operation_id = ""
            if not isinstance(value, list):
                raise TypeError("Meeting-folder scan returned an invalid result")
            if sync_enabled != self._sync_enabled:
                return  # Activation discovery schedules a scan for its new mode.
            if local_revision != getattr(self, "_local_edit_revision", 0):
                self._request_meeting_folder_scan(watched_folder_path)
                return
            self._apply_meeting_folder_scan(value, tree_monday, tree_pub_type)

        def finished_without_result(*_args) -> None:
            if generation == self._meeting_folder_scan_generation:
                self._meeting_folder_scan_operation_id = ""

        submitted = self._media_tree_runtime.operations.submit(
            MediaOperationSpec(
                operation_id=operation_id,
                scope_id=f"meeting:{tree_key}",
                operation_type="meeting_folder_scan",
                conflict_key=folder_read_resource_claim(watched_folder_path),
                presentation=MediaOperationPresentation.BACKGROUND,
                runner=run,
                commit=commit,
                priority=-25,
                failed=finished_without_result,
                cancelled=finished_without_result,
            )
        )
        if not submitted:
            finished_without_result()

    def _apply_meeting_folder_scan(
        self,
        folders: list[dict[str, Any]],
        tree_monday: str,
        tree_pub_type: str,
    ) -> None:
        if getattr(self, "_folder_mutation_pending", False):
            return
        touched = False
        snapshot = getattr(self, "_sync_snapshot", ReplicaSnapshot())
        suppressions = ResourceSuppressions(snapshot.entities)
        for folder in folders:
            if not meeting_folder_matches_tree(
                folder,
                tree_monday=tree_monday,
                tree_pub_type=tree_pub_type,
            ):
                continue

            if not getattr(self, "_sync_enabled", False):
                touched = self._reconcile_local_meeting_folder(folder) or touched

            for source in folder.get("sources", []):
                office_conversion_available = (
                    self._document_conversion_service.office_conversion_available()
                    if str(source.get("kind") or "") == "lo"
                    else False
                )
                if not is_meeting_folder_source_supported(
                    source,
                    office_conversion_available=office_conversion_available,
                ):
                    continue
                source_key = str(source.get("source_key") or "")
                if not source_key or source_key in self._meeting_folder_pending_sources:
                    continue
                folder_path = Path(str(folder.get("path") or ""))
                try:
                    resource = portable_resource_key(str(source.get("path") or ""), folder_path)
                except ValueError:
                    log.warning("Skipping nonportable meeting source %s", source.get("name"))
                    continue
                if suppressions.blocks(resource, source.get("signature")):
                    continue
                record = find_meeting_folder_import_record(
                    source,
                    self._meeting_folder_imports,
                )
                if not self._watched_folder_file_store.meeting_source_needs_processing(
                    source,
                    record,
                ):
                    continue

                if source.get("kind") == "media":
                    adopted_ids = self._adopt_existing_meeting_folder_source(
                        source, str(folder.get("path") or "")
                    )
                    if adopted_ids:
                        self._record_meeting_folder_import(source, adopted_ids)
                        touched = True
                        continue

                source_with_folder = dict(source)
                source_with_folder["folder_path"] = str(folder.get("path") or "")
                target_list_id = self._meeting_folder_target_list_id(tree_pub_type)
                self._import_meeting_folder_source(source_with_folder, target_list_id, 0)
                touched = True

        self._start_media_requests()
        if touched:
            self.chromeChanged.emit()

    def _reconcile_local_meeting_folder(self, folder: dict[str, Any]) -> bool:
        """Remove absent direct sources only after their owning folder was scanned."""
        folder_path = str(folder.get("path") or "")
        if not folder_path:
            return False
        folder_key = folder_resource_key(folder_path)
        present = {
            file_resource_key(str(source["path"]))
            for source in folder.get("sources", []) if source.get("path")
        }
        removed = False

        def missing_direct_source(node: Node) -> bool:
            if node.get("type") != "media" or node.get("meeting_generated"):
                return False
            linked_source = str(node.get("linked_folder_source") or "")
            path = self._url_for_node(node)
            return bool(
                linked_source and path and not path.startswith(NON_FILE_URL_PREFIXES)
                and folder_resource_key(linked_source) == folder_key
                and folder_resource_key(Path(path).parent) == folder_key
                and file_resource_key(path) not in present
            )

        def reconcile_children(children: list[Node]) -> None:
            nonlocal removed
            retained = []
            for node in children:
                if missing_direct_source(node):
                    self._cancel_media_info_requests_for_item(str(node.get("id") or ""))
                    self._linked_folder_files.pop(self._url_for_node(node), None)
                    removed = True
                else:
                    reconcile_children(node.get("children", []))
                    retained.append(node)
            children[:] = retained

        reconcile_children(self._nodes)
        # Clear processed/suppressed direct sources after observing their absence,
        # so a later inclusion of identical bytes is a new local import.
        for key, record in list(self._meeting_folder_imports.items()):
            path = str(record.get("path") or "")
            if (
                record.get("kind") == "media" and path
                and folder_resource_key(Path(path).parent) == folder_key
                and file_resource_key(path) not in present
            ):
                self._meeting_folder_imports.pop(key)
                removed = True
        if removed:
            self._save()
            self._emit_section_counts()
            _emit_controller_state_changed(self)
        return removed

    def _meeting_folder_target_list_id(self, tree_pub_type: str) -> str:
        target_section_code = target_section_code_for_pub_type(tree_pub_type)
        target_section = self._find_section_by_code(target_section_code)
        if target_section:
            return f"section:{target_section.get('id', '')}"
        return "root"

    def _adopt_existing_meeting_folder_source(
        self, source: dict[str, Any], folder_path: str
    ) -> list[str]:
        """Treat an already-present direct media file as processed."""
        if source.get("kind") != "media":
            return []
        source_path = str(source.get("path") or "")
        adopted: list[str] = []
        changed = False
        for node in iter_nodes(self._nodes):
            if node.get("type") != "media":
                continue
            if not same_local_source(self._url_for_node(node), source_path):
                continue
            node_id = str(node.get("id") or "")
            if node_id:
                adopted.append(node_id)
            if node.get("linked_folder_source") != folder_path:
                node["linked_folder_source"] = folder_path
                changed = True
            if content_identity(source.get("signature")) is not None and node.get(CONTENT) != source["signature"]:
                node[CONTENT] = dict(source["signature"])
                changed = True
            if node_id and self._linked_folder_files.get(source_path) != node_id:
                self._linked_folder_files[source_path] = node_id
                changed = True
        if changed:
            self._save()
            _emit_controller_state_changed(self)
        return adopted

    def _record_meeting_folder_import(
        self,
        source: dict[str, Any],
        node_ids: list[str] | None = None,
        *,
        status: str = "processed",
        error: str = "",
    ) -> None:
        source_key = str(source.get("source_key") or "")
        record = make_meeting_folder_import_record(
            source,
            node_ids,
            status=status,
            error=error,
        )
        if not record:
            return
        self._meeting_folder_imports = upsert_meeting_folder_import_record(
            self._meeting_folder_imports,
            record,
        )
        self._meeting_folder_pending_sources.discard(source_key)
        self._save()

    def _record_meeting_folder_failure(self, source: dict[str, Any], name: str, error: str) -> None:
        if getattr(self, "_folder_mutation_pending", False):
            self._meeting_folder_pending_sources.discard(str(source.get("source_key") or ""))
            return
        self._record_meeting_folder_import(
            source,
            [],
            status="failed",
            error=error,
        )
        self._warn_import_failed(name, error)

    def _page_nodes(self, pages: list[str], stem: str) -> list[Node]:
        return [
            self._manual_media_node(
                page,
                title=tr_document_page_title(stem, idx + 1),
            )
            for idx, page in enumerate(pages)
        ]

    def _insert_meeting_folder_nodes(
        self, source: dict[str, Any], nodes: list[Node], list_id: str, insert_index: int,
    ) -> None:
        source_key = str(source.get("source_key") or "")
        if getattr(self, "_folder_mutation_pending", False):
            self._meeting_folder_pending_sources.discard(source_key)
            return
        if source.get("_tree_key", getattr(self, "_tree_key", "")) != getattr(self, "_tree_key", ""):
            return
        folder_path = str(source.get("folder_path") or "")
        previous = find_meeting_folder_import_record(source, getattr(self, "_meeting_folder_imports", {}))
        previous_ids = list((previous or {}).get("node_ids", []))
        changed_content = (
            content_identity(source.get("signature")) is not None
            and content_identity((previous or {}).get("signature")) != content_identity(source["signature"])
        )
        resource = ""
        if source.get("path") and folder_path:
            resource = portable_resource_key(str(source["path"]), Path(folder_path))
        snapshot = getattr(self, "_sync_snapshot", ReplicaSnapshot())
        if resource and ResourceSuppressions(snapshot.entities).blocks(resource, source.get("signature")):
            self._meeting_folder_pending_sources.discard(source_key)
            return
        accepted_existing: list[Node] = []
        new_nodes: list[Node] = []
        for index, node in enumerate(nodes):
            if folder_path:
                node["linked_folder_source"] = folder_path
            node_id = str(previous_ids[index]) if index < len(previous_ids) else ""
            existing = self._find_node(node_id) if node_id and hasattr(self, "_find_node") else None
            if existing is not None:
                # Converted bytes change independently of title, framing and position.
                for field in ("media_ref", "media_type", "resolved_url", "thumbnail_local_path", "thumbnail_cache_key"):
                    if field in node:
                        existing[field] = copy.deepcopy(node[field])
                accepted_existing.append(existing)
                continue
            if node_id and not changed_content:
                continue  # Removed while conversion was running.
            if resource:
                node["id"] = automatic_occurrence_id(
                    f"{resource}#output:{index}", content=source.get("signature"),
                )
                node[DISCOVERED] = True
                if source.get("kind") == "media" and content_identity(source.get("signature")) is not None:
                    node[CONTENT] = dict(source["signature"])
                url = self._url_for_node(node)
                if url and Path(url).resolve().is_relative_to(Path(folder_path).resolve()):
                    node[RESOURCE] = portable_resource_key(url, Path(folder_path))
            new_nodes.append(node)

        def completed(accepted: list[Node] | None) -> None:
            if accepted is None:
                self._meeting_folder_pending_sources.discard(source_key)
                return
            committed = [*accepted_existing, *accepted]
            if not getattr(self, "_sync_enabled", False):
                for node in committed:
                    url = self._url_for_node(node)
                    if url and node.get("id"):
                        self._linked_folder_files[url] = str(node["id"])
            self._record_meeting_folder_import(
                source, [str(node["id"]) for node in committed if node.get("id")],
            )

        if new_nodes:
            self._insert_nodes(list_id or "root", insert_index, new_nodes, on_completed=completed)
        else:
            completed([])

    def _import_meeting_folder_source(
        self,
        source: dict[str, Any],
        list_id: str,
        insert_index: int,
    ) -> None:
        if getattr(self, "_folder_mutation_pending", False):
            return
        source_key = str(source.get("source_key") or "")
        path = str(source.get("path") or "")
        kind = str(source.get("kind") or "")
        if not source_key or not path:
            return
        source = {**source, "_tree_key": getattr(self, "_tree_key", "")}
        self._meeting_folder_pending_sources.add(source_key)

        if kind == "media":
            self._insert_meeting_folder_nodes(
                source, [self._manual_media_node(path)], list_id, insert_index
            )
            return
        if kind == "pdf":
            self._import_meeting_folder_pdf(source, list_id, insert_index)
            return
        if kind == "lo":
            self._import_meeting_folder_lo(source, list_id, insert_index)
            return
        if kind == "jwpub":
            self._import_meeting_folder_jwpub(source, list_id, insert_index)
            return
        if kind == "jwlplaylist":
            self._import_meeting_folder_jwlplaylist(source, list_id, insert_index)
            return
        self._meeting_folder_pending_sources.discard(source_key)

    def _import_meeting_folder_pdf(
        self, source: dict[str, Any], list_id: str, insert_index: int
    ) -> None:
        path = str(source.get("path") or "")
        stem = Path(path).stem
        pages = self._document_conversion_service.cached_pdf_pages(path)
        if pages:
            self._insert_meeting_folder_nodes(
                source, self._page_nodes(pages, stem), list_id, insert_index
            )
            return
        thread = self._document_conversion_service.create_pdf_thread(path, parent=self)
        self._pdf_threads.append(thread)
        thread.pages_ready.connect(
            lambda pages, pdf_stem, _source=dict(source), _list=list_id, _index=insert_index: (
                self._insert_meeting_folder_nodes(
                    _source, self._page_nodes(pages, pdf_stem), _list, _index
                )
            )
        )
        thread.conversion_failed.connect(
            lambda error, _source=dict(source), _name=stem: self._record_meeting_folder_failure(
                _source, _name, error
            )
        )
        thread.finished.connect(
            lambda t=thread: self._pdf_threads.remove(t) if t in self._pdf_threads else None
        )
        thread.start()

    def _import_meeting_folder_lo(
        self, source: dict[str, Any], list_id: str, insert_index: int
    ) -> None:
        path = str(source.get("path") or "")
        stem = Path(path).stem
        pages = self._document_conversion_service.cached_office_pages(path)
        if pages:
            self._insert_meeting_folder_nodes(
                source, self._page_nodes(pages, stem), list_id, insert_index
            )
            return
        thread = self._document_conversion_service.create_office_thread(
            path,
            parent=self,
        )
        self._lo_threads.append(thread)
        thread.pages_ready.connect(
            lambda pages, doc_stem, _source=dict(source), _list=list_id, _index=insert_index: (
                self._insert_meeting_folder_nodes(
                    _source, self._page_nodes(pages, doc_stem), _list, _index
                )
            )
        )
        thread.conversion_failed.connect(
            lambda error, _source=dict(source), _name=stem: self._record_meeting_folder_failure(
                _source, _name, error
            )
        )
        thread.finished.connect(
            lambda t=thread: self._lo_threads.remove(t) if t in self._lo_threads else None
        )
        thread.start()

    def _import_meeting_folder_jwpub(
        self, source: dict[str, Any], list_id: str, insert_index: int
    ) -> None:
        path = str(source.get("path") or "")
        stem = Path(path).stem
        thread = self._jwpub_import_thread_factory.create(
            path,
            lang=self._language_code,
            parent=self,
        )
        self._jwpub_threads.append(thread)
        thread.items_ready.connect(
            lambda items, file_stem, _source=dict(source), _list=list_id, _index=insert_index: (
                self._insert_meeting_folder_nodes(
                    _source,
                    [self._node_from_playlist_item(raw, file_stem) for raw in items],
                    _list,
                    _index,
                )
            )
        )
        thread.failed.connect(
            lambda error, _source=dict(source), _name=stem: self._record_meeting_folder_failure(
                _source, _name, error
            )
        )
        thread.finished.connect(
            lambda t=thread: self._jwpub_threads.remove(t) if t in self._jwpub_threads else None
        )
        thread.start()

    def _import_meeting_folder_jwlplaylist(
        self, source: dict[str, Any], list_id: str, insert_index: int
    ) -> None:
        path = str(source.get("path") or "")
        self._queue_jwl_import(
            [path],
            list_id,
            insert_index,
            linked_source=source,
        )

    def _find_section_by_code(self, section_code: str) -> Node | None:
        """Find a section node by its ``section_code`` attribute."""
        for node in iter_nodes(self._nodes):
            if node.get("type") in ("section", "subsection"):
                if node.get("section_code") == section_code:
                    return node
                # Also match by meeting_source_key pattern
                source_key = node.get("meeting_source_key", "")
                if source_key.endswith(f":{section_code}"):
                    return node
        return None

    def queue_pending_edits(self) -> bool:
        framing_queued = self._flush_image_framing_save()
        derived_queued = self._flush_derived_media_patches()
        return framing_queued and derived_queued

    def cleanup(self, *, flush: bool = False) -> None:
        self._jwpub_origin_generation += 1
        self._folder_delete_timer.stop()
        self._pending_folder_delete = None
        self._folder_mutation_pending = False
        owner_id = self._tree_session.owner_id
        if owner_id:
            self._media_tree_runtime.operations.cancel_scope(owner_id)
        if self._modal_operation_id:
            self._media_tree_runtime.operations.cancel(self._modal_operation_id)
            self._modal_operation_id = ""
        self._cancel_local_snapshot()
        self._cancel_sync_refresh()
        self._meeting_folder_scan_generation += 1
        if self._meeting_folder_scan_operation_id:
            self._media_tree_runtime.operations.cancel(self._meeting_folder_scan_operation_id)
            self._meeting_folder_scan_operation_id = ""
        self._tree_session.close()
        self.queue_pending_edits()
        self._sync_save_timer.stop()
        snapshots = self._media_tree_runtime.snapshots
        pending_keys = [self._snapshot_storage_key()]
        for request in self._pending_sync_saves.values():
            pending = copy.deepcopy(request)
            key = f"meeting-manifest:{os.path.normcase(os.path.abspath(pending.folder))}"
            pending_keys.append(key)
            snapshots.request(
                key,
                lambda current=pending: retry_manifest_write(
                    lambda: self._sync_service.save_tree(
                        current.folder,
                        current.identity,
                        nodes=current.nodes,
                        deleted_source_keys=current.deleted_source_keys,
                        linked_folder_files=current.linked_folder_files,
                        meeting_folder_imports=current.meeting_folder_imports,
                        expected_revision=current.expected_revision,
                        base_snapshot=current.snapshot,
                        canonical_reset_generation=current.canonical_reset_generation,
                        hidden_canonical_media=current.hidden_canonical_media,
                    )
                ),
                conflict_key=child_folder_resource_claim(pending.folder),
            )
        if self._sync_save_future is not None:
            self._sync_save_future.cancel()
        self._sync_save_executor.shutdown(wait=False, cancel_futures=True)
        self._pending_sync_saves.clear()
        if flush or self._external_write_receipts:
            for key in pending_keys:
                snapshots.flush_pending(key, retry_failed=True)
        receipts, self._external_write_receipts = self._external_write_receipts, []
        for receipt in receipts:
            receipt.complete((), True, True)
        snapshots.writeCompleted.disconnect(self._on_snapshot_write_completed)
        snapshots.writeFailed.disconnect(self._on_snapshot_write_failed)
        _reset_media_requests(self)
        for threads in (
            self._pdf_threads,
            self._lo_threads,
            self._jwpub_threads,
        ):
            for thread in list(threads):
                stop_owned_qthread(
                    thread,
                    wait_ms=3_000,
                    label="Meeting tree",
                )
            threads.clear()
        try:
            self._info_queue.info_ready.disconnect(self._on_info_ready)
            self._info_queue.duration_ready.disconnect(self._on_duration_ready)
            self._info_queue.request_failed.disconnect(self._on_info_failed)
        except Exception:  # noqa: BLE001 - Qt signal cleanup boundary
            log_ignored_exception(__name__, "Could not disconnect meeting tree info queue")
        try:
            self._svc.media_resolved.disconnect(self._on_media_resolved)
        except Exception:  # noqa: BLE001 - Qt signal cleanup boundary
            log_ignored_exception(__name__, "Could not disconnect meeting tree video resolver")
        try:
            mgr = self._media_cache_manager
            mgr.cache_changed.disconnect(self._on_cache_changed)
            mgr.cache_removed.disconnect(self._on_cache_removed)
            mgr.prefetch_progress.disconnect(self._on_prefetch_progress)
            mgr.prefetch_error.disconnect(self._on_prefetch_error)
        except Exception:  # noqa: BLE001 - Qt signal cleanup boundary
            log_ignored_exception(__name__, "Could not disconnect meeting tree cache signals")

    def _accept_probed_thumbnail(
        self,
        item_id: str,
        image: QImage | None,
    ) -> None:
        if image is None or image.isNull():
            self._thumb_cache.pop(item_id, None)
            return
        self._thumb_cache[item_id] = QPixmap.fromImage(image)

    def add_files(
        self, paths: list[str], list_id: str | None = None, insert_index: int = _BIG_INDEX
    ) -> None:
        if getattr(self, "_folder_mutation_pending", False):
            return
        media_paths = []
        pdf_paths = []
        jwpub_paths = []
        jwl_paths = []
        lo_paths = []
        for path in paths:
            ext = Path(path).suffix.lower() if path else ""
            if ext in MEDIA_EXTS:
                media_paths.append(path)
            elif ext in PDF_EXTS:
                pdf_paths.append(path)
            elif ext in JWPUB_EXTS:
                jwpub_paths.append(path)
            elif ext in PLAYLIST_EXTS:
                jwl_paths.append(path)
            elif (
                ext in (PPTX_EXTS | DOCX_EXTS)
                and self._document_conversion_service.office_conversion_available()
            ):
                lo_paths.append(path)

        cursor = insert_index
        if media_paths:
            candidates = [{"file_path": path} for path in media_paths]
            partition = partition_media_items(
                self._media_identity_records(),
                candidates,
            )
            MeetingTreeController._emit_duplicate_media_records(
                self,
                partition.duplicate_items,
            )
            nodes = [
                self._manual_media_node(str(candidate["file_path"]))
                for candidate in partition.unique_items
            ]
            if nodes:
                self._insert_nodes(list_id or "root", cursor, nodes)
            if cursor < _BIG_INDEX:
                cursor += len(nodes)
        if pdf_paths:
            self._import_pdfs(pdf_paths, list_id or "root", cursor)
        if jwpub_paths:
            self._import_jwpubs(jwpub_paths, list_id, cursor)
        if jwl_paths:
            self._import_jwlplaylists(jwl_paths, list_id or "root", cursor)
        if lo_paths:
            self._import_lo_files(lo_paths, list_id or "root", cursor)

    def add_from_jw_catalog(
        self,
        item_data: MediaInsertPayload | dict[str, Any],
        list_id: str = "root",
        insert_index: int = _BIG_INDEX,
    ) -> MediaInsertResult:
        payload = (
            item_data
            if isinstance(item_data, MediaInsertPayload)
            else MediaInsertPayload.from_mapping(item_data)
        )
        node_id = new_node_id()
        node = create_jw_media_node(
            payload,
            node_id=node_id,
            fallback_title=QCoreApplication.translate("_MediaRow", "Media"),
        )
        ref = node["media_ref"]
        partition = partition_media_items(self._media_identity_records(), [ref])
        if partition.duplicate_items:
            return MediaInsertResult(duplicate_items=partition.duplicate_items)
        thumb_path = payload.thumbnail_path
        thumbnail_copy: tuple[str, str] | None = None
        if thumb_path:
            source_key = self._thumbnail_provenance(node)
            storage_id = self._thumbnail_storage_id(node, node_id, source_key)
            target_path = self._meeting_thumbnail_store.path(storage_id)
            node["thumbnail_cache_key"] = target_path.name
            node["thumbnail_local_path"] = os.fspath(target_path)
            node["thumbnail_source_key"] = thumbnail_source_fingerprint(source_key)
            thumbnail_copy = (storage_id, thumb_path)
        if not self._insert_nodes(list_id or "root", insert_index, [node]):
            return MediaInsertResult(target_valid=False)
        if thumbnail_copy is not None:
            storage_id, source_path = thumbnail_copy
            self._media_tree_runtime.thumbnails.copy_file(
                owner_id=self._tree_session.owner_id,
                node_id=node_id,
                storage_id=storage_id,
                store=self._meeting_thumbnail_store,
                source=source_path,
                source_signature=(
                    thumbnail_source_fingerprint(payload.thumbnail_url)
                    if payload.thumbnail_url
                    else ""
                ),
            )
        return MediaInsertResult(added_items=(payload.to_identity_mapping(),))

    def _media_identity_records(self) -> list[dict[str, Any]]:
        records = _media_identity_records_for_nodes(self._nodes)
        pending_nodes = getattr(getattr(self, "_tree_session", None), "pending_nodes", None)
        if callable(pending_nodes):
            records.extend(_media_identity_records_for_nodes(pending_nodes()))
        return records

    def _emit_duplicate_media_records(
        self,
        records: Sequence[Mapping[str, Any]],
    ) -> None:
        signal = getattr(self, "mediaAlreadyAdded", None)
        if signal is None:
            return
        for record in records:
            location = next(
                (
                    str(record.get(field) or "")
                    for field in (
                        "file_path",
                        "source_url",
                        "url",
                        "download_url",
                        "jworg_url",
                    )
                    if record.get(field)
                ),
                "",
            )
            title = str(
                record.get("title")
                or record.get("label")
                or record.get("caption")
                or Path(location).stem
                or QCoreApplication.translate("_MediaRow", "Media")
            )
            identity = media_identity(record)
            signal.emit(
                title,
                identity.dedupe_token if identity is not None else "unknown",
            )

    def _emit_duplicate_media_nodes(self, nodes: Sequence[Node]) -> None:
        records: list[dict[str, Any]] = []
        for node in nodes:
            ref = node.get("media_ref")
            if not isinstance(ref, dict):
                continue
            record = dict(ref)
            if node.get("title"):
                record["title"] = node["title"]
            records.append(record)
        MeetingTreeController._emit_duplicate_media_records(self, records)

    def _import_pdfs(self, paths: list[str], list_id: str, insert_index: int) -> None:
        for path in paths:
            stem = Path(path).stem
            pages = self._document_conversion_service.cached_pdf_pages(path)
            if pages:
                self._on_pdf_pages_ready(pages, stem, list_id, insert_index)
                if insert_index < _BIG_INDEX:
                    insert_index += len(pages)
                continue
            thread = self._document_conversion_service.create_pdf_thread(
                path,
                parent=self,
            )
            self._pdf_threads.append(thread)
            thread.pages_ready.connect(
                lambda pages, pdf_stem, _list=list_id, _index=insert_index: (
                    self._on_pdf_pages_ready(pages, pdf_stem, _list, _index)
                )
            )
            thread.conversion_failed.connect(
                lambda error, _name=stem: self._warn_import_failed(_name, error)
            )
            thread.finished.connect(
                lambda t=thread: self._pdf_threads.remove(t) if t in self._pdf_threads else None
            )
            thread.start()

    def _on_pdf_pages_ready(
        self,
        pages: list[str],
        pdf_stem: str,
        list_id: str,
        insert_index: int,
    ) -> None:
        nodes = [
            self._manual_media_node(
                page,
                title=tr_document_page_title(pdf_stem, idx + 1),
            )
            for idx, page in enumerate(pages)
        ]
        if nodes:
            self._insert_nodes(list_id or "root", insert_index, nodes)

    def _import_lo_files(self, paths: list[str], list_id: str, insert_index: int) -> None:
        for path in paths:
            stem = Path(path).stem
            pages = self._document_conversion_service.cached_office_pages(path)
            if pages:
                self._on_lo_pages_ready(pages, stem, list_id, insert_index)
                if insert_index < _BIG_INDEX:
                    insert_index += len(pages)
                continue
            thread = self._document_conversion_service.create_office_thread(
                path,
                parent=self,
            )
            self._lo_threads.append(thread)
            thread.pages_ready.connect(
                lambda pages, doc_stem, _list=list_id, _index=insert_index: self._on_lo_pages_ready(
                    pages, doc_stem, _list, _index
                )
            )
            thread.conversion_failed.connect(
                lambda error, _name=stem: self._warn_import_failed(_name, error)
            )
            thread.finished.connect(
                lambda t=thread: self._lo_threads.remove(t) if t in self._lo_threads else None
            )
            thread.start()

    def _on_lo_pages_ready(
        self,
        pages: list[str],
        stem: str,
        list_id: str,
        insert_index: int,
    ) -> None:
        nodes = [
            self._manual_media_node(
                page,
                title=tr_document_page_title(stem, idx + 1),
            )
            for idx, page in enumerate(pages)
        ]
        if nodes:
            self._insert_nodes(list_id or "root", insert_index, nodes)

    def import_publications(
        self,
        paths: list[str],
        *,
        is_current: Callable[[], bool] | None = None,
    ) -> MediaDestinationOutcome | None:
        """Import selected publication contents using the manual placement workflow."""
        if not paths:
            return None
        return self._import_jwpubs(paths, origin_is_current=is_current)

    def _import_jwpubs(
        self,
        paths: list[str],
        list_id: str | None = None,
        insert_index: int = _BIG_INDEX,
        *,
        public_talk: bool = False,
        origin_is_current: Callable[[], bool] | None = None,
    ) -> MediaDestinationOutcome | None:
        session = self._tree_session
        owner_id, generation = session.owner_id, session.generation
        tree_key, language = self._tree_key, self._language_code
        origin_generation = self._jwpub_origin_generation
        inserted_count = 0
        committed_refs: list[dict[str, Any]] = []
        if not owner_id or not tree_key or self._folder_mutation_pending:
            return None

        def is_current() -> bool:
            return (
                (origin_is_current is None or origin_is_current())
                and self._jwpub_origin_generation == origin_generation
                and self._tree_session is session
                and session.owner_id == owner_id
                and session.generation == generation
                and self._tree_key == tree_key
                and self._language_code == language
            )

        def insert(items, target_list_id, target_index, completed) -> None:
            acknowledged = False
            submitted_items = [dict(item) for item in items]

            def finish(committed: list[Node] | None) -> None:
                nonlocal acknowledged
                if acknowledged:
                    return
                acknowledged = True
                if committed is None:
                    completed(MediaInsertResult(target_valid=False))
                    return

                def settled(saved_nodes: Sequence[Node], storage_failed: bool, retain_pending: bool) -> None:
                    nonlocal inserted_count
                    ids = {node["id"] for node in committed}
                    references = {
                        node["id"]: dict(node.get("media_ref") or {})
                        for node in iter_nodes(saved_nodes) if node["id"] in ids
                    }
                    inserted_count += len(references)
                    committed_refs.extend(references.values())
                    completed(MediaInsertResult(
                        added_items=tuple(references.values()),
                        target_valid=not storage_failed and len(references) == len(ids),
                        retained_items=tuple(
                            dict(node.get("media_ref") or {}) for node in committed
                            if retain_pending and node["id"] not in references
                        ),
                        storage_failed=storage_failed,
                    ))

                if origin_is_current is not None:
                    MeetingTreeController._await_inserted_snapshot(self, committed, settled)
                else:
                    settled(committed, False, False)

            if not is_current():
                finish(None)
                return
            try:
                nodes = [
                    self._node_from_playlist_item(item, str(item.get("title") or ""))
                    for item in submitted_items
                ]
                if (
                    list_id is not None
                    and target_list_id == list_id
                    and target_index == insert_index
                    and target_index < _BIG_INDEX
                ):
                    target_index += inserted_count
                accepted = self._insert_nodes(
                    target_list_id,
                    target_index,
                    nodes,
                    on_completed=finish,
                    is_current=is_current,
                )
                if not accepted:
                    finish(None)
            except Exception:  # noqa: BLE001 - complete the selector's origin insertion boundary
                log_ignored_exception(__name__, "Could not insert selected publication media")
                finish(None)

        if not is_current():
            return None
        self._jwpub_selection_factory.select(
            paths,
            parent=_dialog_parent(self.parent()),
            operations=self._media_tree_runtime.operations,
            language=language,
            dest_images_dir=self._jwpub_image_dir(),
            scope_id=owner_id,
            is_current=is_current,
            placement_ref=lambda: self.placement_playlist_ref() if is_current() else None,
            insert=insert,
            list_id=list_id,
            insert_index=insert_index,
            public_talk=public_talk,
            auto_target=self._public_talk_target if public_talk else None,
        )
        if not committed_refs:
            return None
        urls = (str(ref.get("file_path") or "") for ref in committed_refs)
        return MediaDestinationOutcome(
            inserted_count,
            tuple(dict.fromkeys(url for url in urls if url)),
        )

    def _public_talk_target(self) -> tuple[str, int] | None:
        if self._meeting_type != "wt":
            return None
        for node in iter_nodes(self._nodes):
            if (
                node.get("type") == "section"
                and node.get("meeting_source_key") == "section:wt:public_talk"
                and node.get("id")
            ):
                return f"section:{node['id']}", _BIG_INDEX
        return None

    @Slot()
    def publicTalkMediaClicked(self) -> None:
        self._import_jwpubs([], public_talk=True)

    def _import_jwlplaylists(
        self,
        paths: list[str],
        list_id: str,
        insert_index: int,
    ) -> None:
        self._queue_jwl_import(paths, list_id, insert_index)

    def _queue_jwl_import(
        self,
        paths: list[str],
        list_id: str,
        insert_index: int,
        *,
        linked_source: dict[str, Any] | None = None,
    ) -> None:
        normalized = [str(Path(path)) for path in paths if path]
        owner_id = self._tree_session.owner_id
        tree_key = self._tree_key
        session_generation = self._tree_session.generation
        if not normalized or not owner_id or not tree_key:
            return
        operation_id = f"meeting-jwl-import:{uuid.uuid4().hex}"
        placeholders = [
            {
                "id": new_node_id(),
                "type": "media",
                "title": Path(path).stem,
                "media_type": "video",
                "media_ref": {"file_path": ""},
                "children": [],
                "meeting_generated": False,
            }
            for path in normalized
        ]
        self._tree_session.add_pending(
            operation_id,
            placeholders,
            target_list_id=list_id,
            insert_index=insert_index,
        )
        stage = QCoreApplication.translate("PlaylistTransfer", "Opening playlist…")
        fallback_language = self._fallback_language_code
        profile_store = self._profile_media_store
        embedded_conflict = folder_resource_key(profile_store.embedded_dir)

        def run(report, cancellation):
            created_paths: list[Path] = []

            def save_embedded(
                data: bytes,
                filename: str,
                identifier: str,
                default_suffix: str,
            ) -> str:
                if cancellation.is_set():
                    raise MediaOperationCancelled("Playlist import cancelled")
                destination = profile_store.save_embedded(
                    data,
                    filename,
                    identifier=identifier,
                    default_suffix=default_suffix,
                )
                created_paths.append(Path(destination))
                return destination

            nodes: list[Node] = []
            try:
                for index, path in enumerate(normalized):
                    if cancellation.is_set():
                        raise MediaOperationCancelled("Playlist import cancelled")
                    report(
                        MediaOperationProgress(
                            MediaOperationState.PROCESSING,
                            stage=stage,
                            detail=Path(path).name,
                            completed=index,
                            total=len(normalized),
                        )
                    )
                    document = read_jwlplaylist_document(
                        path,
                        fallback_lang_code=fallback_language,
                    )
                    result = playlist_items_from_jwl_document_items(
                        document.items,
                        source_name=Path(path).name,
                        save_embedded=save_embedded,
                    )
                    for raw in result.items:
                        node_id = new_node_id()
                        nodes.append(
                            create_playlist_media_node(
                                raw,
                                Path(path).stem,
                                node_id=node_id,
                                url=playlist_item_media_url(raw),
                                media_fallback_title=QCoreApplication.translate("_MediaRow", "Media"),
                            )
                        )
                if cancellation.is_set():
                    raise MediaOperationCancelled("Playlist import cancelled")
                return _JwlMeetingImport(nodes, tuple(created_paths))
            except BaseException:  # noqa: BLE001 - imported-media rollback boundary
                for created in reversed(created_paths):
                    if not profile_store.remove_file(created):
                        log.warning(
                            "Could not roll back meeting playlist import %s",
                            created,
                        )
                raise

        def commit(value: object) -> None:
            if not isinstance(value, _JwlMeetingImport):
                raise TypeError("Meeting playlist import returned an invalid result")
            if self._tree_key != tree_key or self._tree_session.generation != session_generation:
                discard(value)
                return
            if linked_source is not None:
                self._insert_meeting_folder_nodes(
                    linked_source,
                    value.nodes,
                    list_id,
                    insert_index,
                )
            elif value.nodes and not self._insert_nodes(
                list_id or "root",
                insert_index,
                value.nodes,
            ):
                raise RuntimeError("Meeting insertion target is no longer available")
            self._tree_session.remove_pending(operation_id)

        def discard(value: object | None) -> None:
            if linked_source is not None:
                self._meeting_folder_pending_sources.discard(
                    str(linked_source.get("source_key") or "")
                )
            if isinstance(value, _JwlMeetingImport):
                self._media_tree_runtime.schedule_artifact_cleanup(
                    value.created_paths,
                    conflict_key=embedded_conflict,
                )

        def failed(message: str, _retryable: bool) -> None:
            if linked_source is not None:
                self._record_meeting_folder_failure(
                    linked_source,
                    Path(normalized[0]).name,
                    message,
                )
                self._meeting_folder_pending_sources.add(str(linked_source.get("source_key") or ""))
            else:
                self._warn_import_failed(Path(normalized[0]).name, message)

        submitted = self._media_tree_runtime.operations.submit(
            MediaOperationSpec(
                operation_id=operation_id,
                scope_id=owner_id,
                operation_type="meeting_jwl_import",
                conflict_key=embedded_conflict,
                presentation=MediaOperationPresentation.TREE_LOCAL,
                runner=run,
                commit=commit,
                priority=100,
                initial_stage=stage,
                retryable=True,
                failed=failed,
                discarded=discard,
            )
        )
        if not submitted:
            discard(None)
            self._tree_session.remove_pending(operation_id)

    def _on_playlist_items_ready(
        self,
        items: list[dict[str, Any]],
        file_stem: str,
        list_id: str,
        insert_index: int,
    ) -> None:
        nodes = [self._node_from_playlist_item(raw, file_stem) for raw in items]
        if nodes:
            self._insert_nodes(list_id or "root", insert_index, nodes)

    def _save_jwl_embedded(
        self,
        data: bytes,
        filename: str,
        identifier: str,
        default_suffix: str,
    ) -> str:
        return self._profile_media_store.save_embedded(
            data,
            filename,
            identifier=identifier,
            default_suffix=default_suffix,
        )

    def _node_from_playlist_item(self, raw: dict[str, Any], fallback_title: str) -> Node:
        node_id = new_node_id()
        url = playlist_item_media_url(raw)
        if raw.get("data") and not url:
            url = self._profile_media_store.save_embedded(
                raw["data"],
                str(raw.get("filename") or "media"),
                identifier=node_id,
            )
        return create_playlist_media_node(
            raw,
            fallback_title,
            node_id=node_id,
            url=url,
            media_fallback_title=QCoreApplication.translate("_MediaRow", "Media"),
        )

    def _warn_import_failed(self, name: str, error: str) -> None:
        if getattr(self, "_folder_mutation_pending", False):
            return
        parent = _dialog_parent(self.parent())
        QMessageBox.warning(
            parent,
            QCoreApplication.translate("_PlaylistEditView", "Add Media"),
            f"{name}\n{str(error)[:160]}",
        )

    @Slot()
    def backClicked(self):
        self._flush_image_framing_save()
        self.backRequested.emit()

    @Slot()
    def addClicked(self):
        parent = _dialog_parent(self.parent())
        filter_text = (
            "Media, PDF & Publication "
            "(*.mp4 *.mkv *.mov *.avi *.webm *.mp3 *.m4a *.wav "
            "*.jpg *.jpeg *.png *.gif *.webp *.pdf *.jwpub *.jwlplaylist);;"
            "JW Playlist (*.jwlplaylist);;"
            "JW Publication (*.jwpub);;"
            "PDF (*.pdf);;"
            "Video (*.mp4 *.mkv *.mov *.avi *.webm);;"
            "Audio (*.mp3 *.m4a *.wav);;"
            "Image (*.jpg *.jpeg *.png *.gif *.webp);;"
            "All (*)"
        )
        paths, _ = QFileDialog.getOpenFileNames(
            parent,
            QCoreApplication.translate("_PlaylistEditView", "Add Media"),
            "",
            filter_text,
        )
        if paths:
            self.add_files(paths)

    @Property(QObject, constant=True)
    def partPlacement(self) -> MediaPlacementBridge:  # noqa: N802 - QML API
        return self._part_placement

    @Slot()
    def newPartClicked(self):  # noqa: N802 - QML API
        """Add a Part row: projecting it takes a scene (or the hosted meeting's next
        participants) on the projection and the virtual camera."""
        from ..playlist.dialogs import PartDialog

        session = self._tree_session
        generation = session.generation
        choice = PartDialog.choose(self._media_tree_runtime.part_choices(), _dialog_parent(self.parent()))
        if not choice or generation != session.generation:
            return
        title, scene_id = choice

        def insert(list_id: str, index: int) -> None:
            if generation == session.generation:
                self.add_part(title, scene_id, list_id, index)

        self.partPlacement.request(title, self.placement_playlist_ref(), insert)

    def add_part(
        self, title: str, scene_id: str = "", list_id: str = "root", insert_index: int = _BIG_INDEX
    ) -> bool:
        return self._insert_nodes(list_id or "root", insert_index, [create_part_media_node(title, scene_id)])

    @Slot(bool)
    def setSyncEnabled(self, enabled: bool) -> None:
        if (
            self._sync_busy or getattr(self, "_folder_mutation_pending", False)
            or self._folder_state not in ("present", "missing")
            or self.syncPending or bool(enabled) == self._sync_enabled
        ):
            return
        if not enabled:
            self._disable_sync()
        else:
            self._enable_sync()

    @Slot()
    def createMeetingFolder(self) -> None:
        if (
            not self._sync_available or self._sync_identity is None
            or getattr(self, "_sync_busy", False)
            or self.syncPending
            or getattr(self, "_folder_mutation_pending", False)
            or self._folder_state != "missing"
        ):
            return
        self._cancel_sync_refresh()
        root, identity, tree_key = self._sync_root, self._sync_identity, self._tree_key

        def run(_report, cancellation):
            if cancellation.is_set():
                raise MediaOperationCancelled("Folder creation cancelled")
            return self._sync_service.locate_folder(root, identity, create=True)

        def commit(value: object) -> None:
            if tree_key != self._tree_key or root != self._sync_root:
                return
            if not isinstance(value, Path):
                raise MeetingSyncError("Meeting folder is not available")
            self._sync_folder = str(value)
            self._folder_state = "present"
            self._save_local_cache()
            self.syncStateChanged.emit()
            self._request_sync_refresh()

        self._submit_modal_operation(
            operation_type="create_meeting_folder",
            conflict_key=folder_resource_key(root),
            stage=QCoreApplication.translate("MeetingSync", "Creating folder…"),
            runner=run,
            commit=commit,
            failed=lambda message: MeetingTreeController._warn_folder_failed(self, message),
        )

    @Slot()
    def openMeetingFolder(self) -> None:
        if self._folder_state == "present" and self._sync_folder:
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(self._sync_folder)):
                MeetingTreeController._warn_folder_failed(
                    self, QCoreApplication.translate("MeetingSync", "The folder could not be opened."),
                )

    def _warn_folder_failed(self, message: str) -> None:
        QMessageBox.warning(
            _dialog_parent(self.parent()), QCoreApplication.translate("MeetingSync", "Meeting folder"),
            QCoreApplication.translate("MeetingSync", "Could not update the meeting folder.") + "\n\n" + message,
        )

    def _folder_has_active_media(self, folder: Path) -> bool:
        resolved = folder.resolve()
        for source in self._active_media_paths_provider():
            url = QUrl(source)
            if url.isLocalFile():
                source = url.toLocalFile()
            elif source.startswith(NON_FILE_URL_PREFIXES):
                continue
            if source and Path(source).resolve().is_relative_to(resolved):
                return True
        return False

    def _confirm_folder_deletion(self, folder: Path) -> bool:
        dialog = QMessageBox(_dialog_parent(self.parent()))
        dialog.setIcon(QMessageBox.Icon.Warning)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setWindowTitle(QCoreApplication.translate("MeetingSync", "Delete folder"))
        dialog.setText(QCoreApplication.translate("MeetingSync", 'Delete folder "{name}" and all its contents?').replace(
            "{name}", folder.name,
        ))
        dialog.setInformativeText(QCoreApplication.translate(
            "MeetingSync",
            "The meeting items associated with these files will also be removed. "
            "This action cannot be undone.\n\n"
            "Your folder-sync service may also delete these files on other computers.",
        ) + "\n\n" + str(folder))
        delete = dialog.addButton(
            QCoreApplication.translate("MeetingSync", "Delete folder"), QMessageBox.ButtonRole.DestructiveRole,
        )
        dialog.addButton(QMessageBox.StandardButton.Cancel)
        dialog.setDefaultButton(QMessageBox.StandardButton.Cancel)
        dialog.setEscapeButton(QMessageBox.StandardButton.Cancel)
        dialog.exec()
        return dialog.clickedButton() is delete

    @Slot()
    def deleteMeetingFolder(self) -> None:
        if (
            self._sync_identity is None or not self._sync_folder
            or self._sync_enabled or self._sync_busy or self.syncPending
            or self._folder_mutation_pending or self._folder_state != "present"
        ):
            return
        folder = Path(self._sync_folder)
        if self._folder_has_active_media(folder):
            self._warn_folder_failed(QCoreApplication.translate(
                "MeetingSync", "Stop the projection before deleting this folder.",
            ))
            return
        if not self._confirm_folder_deletion(folder):
            return
        if not self._flush_image_framing_save() or not self._flush_derived_media_patches():
            return
        self._folder_mutation_pending = True
        self._pending_folder_delete = (
            self._sync_root, self._sync_identity, self._sync_folder, self._tree_key,
        )
        self._cancel_sync_refresh()
        self._cancel_local_snapshot()
        self._sync_retry_timer.stop()
        self._meeting_folder_scan_generation += 1
        self._media_tree_runtime.operations.cancel_scope(f"meeting:{self._tree_key}")
        self._set_sync_busy(True, QCoreApplication.translate("MeetingSync", "Preparing folder deletion…"))
        self._folder_delete_timer.start()
        self._drain_folder_deletion()

    def _finish_folder_deletion(self) -> None:
        self._folder_delete_timer.stop()
        self._pending_folder_delete = None
        self._folder_mutation_pending = False
        self._set_sync_busy(False)
        self._request_sync_refresh()

    def _drain_folder_deletion(self) -> None:
        pending = self._pending_folder_delete
        if pending is None:
            return
        root, identity, folder, tree_key = pending
        if (root, identity, tree_key) != (self._sync_root, self._sync_identity, self._tree_key):
            self._finish_folder_deletion()
            return
        if not self._media_tree_runtime.operations.scope_is_idle(f"meeting:{tree_key}"):
            return
        # Finished callbacks remove these entries only after queued document
        # results have run. isRunning() alone would miss pending GUI callbacks.
        if any(getattr(self, field, ()) for field in ("_pdf_threads", "_lo_threads", "_jwpub_threads")):
            return
        self._folder_delete_timer.stop()
        if self._folder_has_active_media(Path(folder)):
            self._finish_folder_deletion()
            self._warn_folder_failed(QCoreApplication.translate(
                "MeetingSync", "Stop the projection before deleting this folder.",
            ))
            return
        deletion = MeetingFolderDeletion(
            Path(root), Path(folder), identity, self._store.path.parent / "meeting_folder_deletions",
        )
        nodes, imports = clone_nodes(self._nodes), copy.deepcopy(self._meeting_folder_imports)
        stage = QCoreApplication.translate("MeetingSync", "Deleting folder…")

        def run(report, cancellation):
            report(MediaOperationProgress(
                MediaOperationState.FINALIZING, stage=stage, cancellable=False,
            ))
            return deletion.delete(
                self._watched_folder_file_store, self._sync_service,
                nodes=nodes, imports=imports, cancellation=cancellation,
            )

        def commit(value: object) -> None:
            if not isinstance(value, MeetingFolderDeletionResult):
                raise TypeError("Meeting folder deletion returned an invalid result")
            if (root, identity, tree_key) != (self._sync_root, self._sync_identity, self._tree_key):
                return  # The durable intent will reconcile when this meeting is reopened.
            MeetingTreeController._apply_folder_deletion_result(self, deletion, value)
            if value.error:
                self._warn_folder_failed(value.error)

        if not self._submit_modal_operation(
            operation_type="delete_meeting_folder", conflict_key=folder_resource_key(root),
            stage=stage, runner=run, commit=commit, failed=self._warn_folder_failed,
            settled=self._finish_folder_deletion,
        ):
            self._finish_folder_deletion()

    def _apply_folder_deletion_result(
        self, deletion: MeetingFolderDeletion, result: MeetingFolderDeletionResult,
    ) -> None:
        self._nodes = result.nodes
        self._meeting_folder_imports = result.imports
        self._linked_folder_files = {
            path: node_id for path, node_id in self._linked_folder_files.items()
            if node_id not in result.removed_node_ids
        }
        self._meeting_folder_pending_sources.clear()
        self._sync_enabled = False
        self._sync_revision = 0
        self._sync_snapshot = ReplicaSnapshot()
        self._sync_transport_pending = False
        self._sync_folder = "" if result.folder_exists is False else str(deletion.folder)
        self._folder_state = (
            "unavailable" if result.folder_exists is None
            else "present" if result.folder_exists else "missing"
        )
        if not hasattr(self, "_folder_deletion_persistence"):
            self._folder_deletion_persistence = {}
        if result.pending and result.folder_exists is not None:
            self._folder_deletion_persistence[self._tree_key] = deletion
        _reset_media_requests(self)
        self._save_local_cache()
        self.chromeChanged.emit()
        self.syncStateChanged.emit()
        self._emit_section_counts()
        _emit_controller_state_changed(self)

    @Slot()
    def restoreCanonicalContent(self) -> None:
        if not self._canonical_nodes:
            return
        if not MeetingTreeController._flush_image_framing_save(self):
            return
        if not MeetingTreeController._flush_derived_media_patches(self):
            return
        diff = self._canonical_diff()
        if not diff.has_changes:
            MeetingTreeController._refresh_canonical_restore_state(self)
            return

        message = QCoreApplication.translate(
            _CANONICAL_RESTORE_CONTEXT,
            _RESTORE_CONFIRM_SOURCE,
        )
        reply = QMessageBox.question(
            _dialog_parent(self.parent()),
            QCoreApplication.translate(_CANONICAL_RESTORE_CONTEXT, _RESTORE_TITLE_SOURCE),
            message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        fallback_key = {
            "mwb": "section:mwb:lac",
            "wt": "section:wt:public_talk",
        }.get(self._meeting_type, "")
        tree_key = self._tree_key
        canonical_nodes = clone_nodes(self._canonical_nodes)
        current_nodes = clone_nodes(self._nodes)
        hidden_media = copy.deepcopy(self._hidden_canonical_media)
        orphan_media_ids = MeetingTreeController._meeting_folder_imported_node_ids(self)
        linked_files = dict(self._linked_folder_files)
        generation = self._canonical_reset_generation + 1
        sync_folder = self._sync_folder if self._sync_enabled else ""
        generated_roots = self._generated_asset_roots()
        stage = QCoreApplication.translate("MediaDestinationDialog", "Preparing media")

        def run(report, cancellation):
            report(MediaOperationProgress(MediaOperationState.PROCESSING, stage=stage))
            candidate = restore_canonical_tree(
                canonical_nodes,
                current_nodes,
                hidden_canonical_media=hidden_media,
                orphan_section_source_key=fallback_key,
                orphan_media_ids=orphan_media_ids,
            )
            candidate_linked_files = linked_files
            if sync_folder:
                report(MediaOperationProgress(MediaOperationState.COPYING, stage=stage))
                candidate, candidate_linked_files = self._sync_service.materialize_tree_files(
                    candidate,
                    Path(sync_folder),
                    generated_roots=generated_roots,
                    cancellation=cancellation,
                )
            return _CanonicalRestoreState(
                candidate,
                candidate_linked_files,
                generation,
            )

        def commit(value: object) -> None:
            if not isinstance(value, _CanonicalRestoreState):
                raise TypeError("Canonical restore returned an invalid result")
            if self._tree_key != tree_key:
                raise RuntimeError("Meeting changed while content was being restored")
            self._nodes = value.nodes
            self._deleted_source_keys.clear()
            self._linked_folder_files = value.linked_folder_files
            self._canonical_reset_generation = value.generation
            self._hidden_canonical_media = {}
            _reset_media_requests(self)
            MeetingTreeController._refresh_canonical_restore_state(self)
            if self._sync_enabled:
                self._schedule_sync_manifest_save()
            self._save_local_cache()
            MeetingTreeController._resolve_unresolved_canonical_media(
                self,
                value.nodes,
            )
            self._start_media_requests()
            self.chromeChanged.emit()
            self._emit_section_counts()
            _emit_controller_state_changed(self)

        def failed(message: str) -> None:
            self.storageSaveFailed.emit(tree_key, message)

        self._submit_modal_operation(
            operation_type="canonical_restore",
            conflict_key=f"meeting-tree:{tree_key}",
            stage=stage,
            runner=run,
            commit=commit,
            failed=failed,
        )

    def _enable_sync(self) -> None:
        if not self._sync_available or self._sync_identity is None:
            return
        self._cancel_sync_refresh()
        tree_key = self._tree_key
        sync_root = self._sync_root
        identity = self._sync_identity
        nodes = clone_nodes(self._nodes)
        deleted_source_keys = set(self._deleted_source_keys)
        meeting_folder_imports = copy.deepcopy(self._meeting_folder_imports)
        canonical_generation = self._canonical_reset_generation
        hidden_media = copy.deepcopy(self._hidden_canonical_media)
        generated_roots = self._generated_asset_roots()
        stage = QCoreApplication.translate("_PlaylistEditView", "Offline / Syncing")

        def run(report, cancellation):
            report(MediaOperationProgress(MediaOperationState.PREPARING, stage=stage))
            folder = self._sync_service.locate_folder(
                sync_root,
                identity,
                create=True,
            )
            if folder is None:
                raise MeetingSyncError("Linked folder is not available.")
            record = self._sync_service.load_tree(sync_root, identity)
            if record is not None:
                return record
            report(MediaOperationProgress(MediaOperationState.COPYING, stage=stage))
            materialized, linked_files = self._sync_service.materialize_tree_files(
                nodes,
                folder,
                generated_roots=generated_roots,
                cancellation=cancellation,
            )
            report(MediaOperationProgress(MediaOperationState.FINALIZING, stage=stage))
            return self._sync_service.save_tree(
                folder,
                identity,
                nodes=materialized,
                deleted_source_keys=deleted_source_keys,
                linked_folder_files=linked_files,
                meeting_folder_imports=meeting_folder_imports,
                expected_revision=0,
                enable=True,
                canonical_reset_generation=canonical_generation,
                hidden_canonical_media=hidden_media,
            )

        def commit(value: object) -> None:
            if not isinstance(value, MeetingSyncRecord):
                raise TypeError("Meeting sync returned an invalid result")
            if self._tree_key != tree_key or self._sync_identity != identity:
                raise RuntimeError("Meeting changed while sync was being enabled")
            self._apply_sync_record(value)
            self._folder_state = "present"
            # Activation is already published. Until its local binding reaches
            # disk, an offline restart cannot discover newly staged edits.
            MeetingTreeController._persist_sync_binding(self)
            self._start_media_requests()
            self.chromeChanged.emit()
            _emit_controller_state_changed(self)

        self._submit_modal_operation(
            operation_type="enable_meeting_sync",
            conflict_key=folder_resource_key(sync_root),
            stage=stage,
            runner=run,
            commit=commit,
            failed=self._warn_sync_failed,
        )

    def _detach_sync_state(
        self,
        nodes: list[Node],
        hidden_media: dict[str, Node],
        folder: Path,
        durable_dir: Path,
        cancellation: CancellationFlag,
    ) -> _DisabledSyncState:
        detached_nodes = self._sync_service.detach_cache_references(
            nodes,
            folder,
            durable_dir,
            cancellation=cancellation,
        )
        hidden_keys = list(hidden_media)
        detached_hidden = self._sync_service.detach_cache_references(
            [hidden_media[key] for key in hidden_keys],
            folder,
            durable_dir,
            cancellation=cancellation,
        )
        hidden = {
            key: node
            for key, node in zip(hidden_keys, detached_hidden, strict=True)
        }
        linked_files: dict[str, str] = {}
        for node in iter_nodes(detached_nodes):
            if node.get("type") != "media" or not node.get("linked_folder_source"):
                continue
            node_id = str(node.get("id") or "")
            ref = node.get("media_ref") or {}
            url = str(node.get("resolved_url") or ref.get("file_path") or "")
            if node_id and url:
                linked_files[url] = node_id
        return _DisabledSyncState(
            detached_nodes,
            hidden,
            linked_files,
            folder,
        )

    def _disable_sync(self) -> None:
        if not self._sync_folder or self._sync_identity is None:
            return
        current_key = os.path.normcase(os.path.abspath(self._sync_folder))
        if current_key in self._pending_sync_saves:
            return
        reply = QMessageBox.question(
            _dialog_parent(self.parent()),
            QCoreApplication.translate("MeetingSync", "Meeting sync"),
            QCoreApplication.translate(
                "MeetingSync",
                "Turn off synchronization for this meeting on linked computers?\n\n"
                "The folder and its visible files will be kept.",
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._cancel_sync_refresh()

        folder = Path(self._sync_folder)
        folder_key = os.path.normcase(os.path.abspath(folder))
        self._pending_sync_saves.pop(folder_key, None)
        self._arm_sync_save_timer()
        tree_key = self._tree_key
        identity = self._sync_identity
        nodes = clone_nodes(self._nodes)
        hidden_media = copy.deepcopy(self._hidden_canonical_media)
        local_revision = self._local_edit_revision
        durable_dir = self._durable_detached_dir()
        stage = QCoreApplication.translate("_PlaylistEditView", "Offline / Syncing")

        def run(report, cancellation):
            report(MediaOperationProgress(MediaOperationState.COPYING, stage=stage))
            detached = self._detach_sync_state(
                nodes,
                hidden_media,
                folder,
                durable_dir,
                cancellation,
            )
            report(MediaOperationProgress(MediaOperationState.FINALIZING, stage=stage))
            deactivation = self._sync_service.deactivate_tree(folder, identity, cleanup=False)
            return _DisabledSyncState(
                detached.nodes,
                detached.hidden_canonical_media,
                detached.linked_folder_files,
                detached.folder,
                deactivation.cleanup_errors,
            )

        def commit(value: object) -> None:
            if not isinstance(value, _DisabledSyncState):
                raise TypeError("Meeting sync detach returned an invalid result")
            if self._tree_key != tree_key or Path(self._sync_folder) != value.folder:
                raise RuntimeError("Meeting changed while sync was being disabled")
            if (
                local_revision != self._local_edit_revision
                or nodes != self._nodes
                or hidden_media != self._hidden_canonical_media
            ):
                self._request_sync_refresh()
                return
            self._nodes = value.nodes
            self._hidden_canonical_media = value.hidden_canonical_media
            self._linked_folder_files = value.linked_folder_files
            self._sync_enabled = False
            self._sync_revision = 0
            self._sync_snapshot = ReplicaSnapshot()
            if getattr(self, "_unstaged_sync_edits", None):
                self._unstaged_sync_edits.discard(self._snapshot_storage_key())
            if getattr(self, "_sync_recovery_bases", None):
                self._sync_recovery_bases.pop(self._snapshot_storage_key(), None)
            self._detach_pending_persistence.add(tree_key)
            self._sync_transport_pending = True
            self._sync_busy_message = (
                QCoreApplication.translate("_PlaylistEditView", "Offline / Syncing")
                if self._sync_transport_pending else ""
            )
            if value.cleanup_errors:
                self._sync_retry_timer.start(2_000)
            self._save_local_cache()
            self._sync_folder = str(value.folder)
            self.chromeChanged.emit()
            _emit_controller_state_changed(self)

        self._submit_modal_operation(
            operation_type="disable_meeting_sync",
            conflict_key=child_folder_resource_claim(folder),
            stage=stage,
            runner=run,
            commit=commit,
            failed=self._warn_sync_failed,
        )

    def _set_sync_busy(self, value: bool, message: str = "") -> None:
        normalized_message = message if value else ""
        if self._sync_busy == value and self._sync_busy_message == normalized_message:
            return
        self._sync_busy = value
        self._sync_busy_message = normalized_message
        self.syncStateChanged.emit()

    @Slot()
    def cancelModalOperation(self) -> None:  # noqa: N802 - QML API
        if not self._modal_operation_cancellable:
            return
        if self._modal_operation_id:
            self._media_tree_runtime.operations.cancel(self._modal_operation_id)
        elif self._pending_folder_delete is not None:
            self._finish_folder_deletion()

    def _on_modal_operation_changed(self, record) -> None:
        if record.operation_id != self._modal_operation_id:
            return
        if self._modal_operation_cancellable != record.cancellable:
            self._modal_operation_cancellable = record.cancellable
            self.syncStateChanged.emit()

    def _submit_modal_operation(
        self,
        *,
        operation_type: str,
        conflict_key: str,
        stage: str,
        runner,
        commit,
        failed,
        settled: Callable[[], None] | None = None,
    ) -> bool:
        if self._modal_operation_id:
            return False
        operation_id = f"{operation_type}:{uuid.uuid4().hex}"
        self._modal_operation_id = operation_id
        self._modal_operation_cancellable = True
        self._set_sync_busy(True, stage)

        def finish() -> None:
            if self._modal_operation_id != operation_id:
                return
            self._modal_operation_id = ""
            self._modal_operation_cancellable = True
            self._set_sync_busy(False)
            if settled is not None:
                settled()

        def guarded_commit(value: object) -> None:
            if self._modal_operation_id != operation_id:
                return
            commit(value)
            finish()

        def guarded_failure(message: str, _retryable: bool) -> None:
            if self._modal_operation_id != operation_id:
                return
            finish()
            failed(message)

        submitted = self._media_tree_runtime.operations.submit(
            MediaOperationSpec(
                operation_id=operation_id,
                scope_id=f"meeting:{self._tree_key}",
                operation_type=operation_type,
                conflict_key=conflict_key,
                presentation=MediaOperationPresentation.WINDOW_MODAL,
                runner=runner,
                commit=guarded_commit,
                priority=100,
                initial_stage=stage,
                failed=guarded_failure,
                cancelled=finish,
            )
        )
        if not submitted:
            finish()
        return submitted

    def _durable_detached_dir(self) -> Path:
        return self._profile_paths.embedded_dir / "meeting_sync"

    def _warn_sync_failed(
        self,
        message: str,
        *,
        folder_path: str | None = None,
    ) -> bool:
        dialog = QMessageBox(_dialog_parent(self.parent()))
        dialog.setIcon(QMessageBox.Icon.Warning)
        dialog.setWindowTitle(QCoreApplication.translate("MeetingSync", "Meeting sync"))
        dialog.setText(QCoreApplication.translate("MeetingSync", "Could not update meeting sync."))
        dialog.setInformativeText(
            QCoreApplication.translate(
                "MeetingSync",
                "Your changes are saved on this computer. Try again or open the linked folder.",
            )
        )
        if message:
            dialog.setDetailedText(message[:2_000])
        dialog.setStandardButtons(
            QMessageBox.StandardButton.Retry
            | QMessageBox.StandardButton.Open
            | QMessageBox.StandardButton.Close
        )
        result = dialog.exec()
        if result == QMessageBox.StandardButton.Retry:
            if folder_path is None:
                self._schedule_sync_manifest_save(delay_ms=0)
            return True
        target_folder = folder_path or self._sync_folder
        if result == QMessageBox.StandardButton.Open and target_folder:
            QDesktopServices.openUrl(QUrl.fromLocalFile(target_folder))
        return False

    @Slot()
    def newSectionClicked(self):
        dlg = NameDialog(
            parent=_dialog_parent(self.parent()),
            lang=True,
            label=QCoreApplication.translate(_PLAYLIST_EDIT_CONTEXT, "Section name:"),
            placeholder=QCoreApplication.translate(_PLAYLIST_EDIT_CONTEXT, "E.g.: Introduction"),
        )
        dlg.setWindowTitle(QCoreApplication.translate(_PLAYLIST_EDIT_CONTEXT, "New Section"))
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        name = dlg.get_name()
        if not name:
            return
        hues = [int(n.get("color_hue", 0)) for n in iter_nodes(self._nodes)]
        node = {
            "id": new_node_id(),
            "type": "section",
            "title": name,
            "color_hue": generate_section_hue(hues),
            "collapsed": False,
            "children": [],
            "meeting_generated": False,
        }
        self._insert_nodes("root", _BIG_INDEX, [node], signal_name="nodes")

    @Slot(str)
    def newSubsectionClicked(self, parent_section_id: str):
        parent_node = self._find_node(parent_section_id)
        if not parent_node or parent_node.get("type") != "section":
            return
        dlg = NameDialog(
            parent=_dialog_parent(self.parent()),
            lang=True,
            label=QCoreApplication.translate(_PLAYLIST_EDIT_CONTEXT, "Subsection name:"),
            placeholder=QCoreApplication.translate(_PLAYLIST_EDIT_CONTEXT, "E.g.: Part 1"),
        )
        dlg.setWindowTitle(QCoreApplication.translate(_PLAYLIST_EDIT_CONTEXT, "New Subsection"))
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        name = dlg.get_name()
        if not name:
            return
        node = {
            "id": new_node_id(),
            "type": "subsection",
            "title": name,
            "color_hue": parent_node.get("color_hue", 215),
            "collapsed": False,
            "children": [],
            "meeting_generated": False,
        }
        self._insert_nodes(f"section:{parent_section_id}", _BIG_INDEX, [node], signal_name="nodes")

    @Slot(str)
    def newMarkerClicked(self, subsection_id: str):
        parent_node = self._find_node(subsection_id)
        if not parent_node or parent_node.get("type") != "subsection":
            return
        node = {
            "id": new_node_id(),
            "type": "marker",
            "text": "",
            "children": [],
            "meeting_generated": False,
        }
        if parent_node.get("collapsed"):
            parent_node["collapsed"] = False
            self._insert_nodes(f"subsection:{subsection_id}", 0, [node], signal_name="state")
        else:
            self._insert_nodes(f"subsection:{subsection_id}", 0, [node], signal_name="nodes")
        self.markerEditRequested.emit(node["id"])

    @Slot(str)
    def projectItem(self, item_id: str):
        self._flush_image_framing_save()
        node = self._find_node(item_id)
        if not node or node.get("type") != "media":
            return
        ref = copy.deepcopy(node.get("media_ref") or {})
        title = node.get("title", "")
        if title:
            ref["label"] = title
        resolved = self._resolved_urls.get(item_id) or node.get("resolved_url", "")
        if resolved:
            ref["file_path"] = resolved
        framing = image_transform_to_record(image_transform_from_record(node.get("image_framing")))
        self.projectRequested.emit(
            meeting_media_from_ref(
                ref,
                image_framing=framing,
                start_trim_ticks=self._trim_ticks(node, "start_trim_ticks"),
                end_trim_ticks=self._trim_ticks(node, "end_trim_ticks"),
                base_duration_ticks=self._trim_ticks(node, "base_duration_ticks"),
                origin_kind="meeting",
                origin_container_id=self._tree_key,
                origin_item_id=item_id,
            )
        )

    @Slot(str)
    def addToDestination(self, item_id: str) -> None:  # noqa: N802 - QML API
        if not self._flush_image_framing_save():
            return
        node = self._find_node(item_id)
        if not node or node.get("type") != "media":
            return
        state = self._media_tree_runtime.registry.state(
            self._tree_session.owner_id,
            item_id,
        )
        if state.availability != MediaAvailability.AVAILABLE:
            return
        url = self._url_for_node(node)
        if not url:
            return
        item = playlist_item_from_meeting_node(node, url=url)
        request = create_media_destination_request(item)
        if request is None:
            return
        self.addToDestinationRequested.emit(request)

    @Slot(str)
    def setAsIdle(self, item_id: str) -> None:  # noqa: N802 - QML API
        if not self._flush_image_framing_save():
            return
        node = self._find_node(item_id)
        if not node or node.get("type") != "media":
            return
        state = self._media_tree_runtime.registry.state(
            self._tree_session.owner_id,
            item_id,
        )
        if state.availability != MediaAvailability.AVAILABLE:
            return
        ref = node.get("media_ref") or {}
        media_type = str(
            node.get("media_type") or self._media_type_from_ref(ref)
        ).strip().lower()
        source = existing_idle_media_path(media_type, self._url_for_node(node))
        if not source:
            return
        thumbnail_path = ""
        if media_type == "video":
            thumbnail_path = self._thumbnail_local_path(node, item_id, source)
        request = create_idle_media_request(
            title=str(node.get("title") or media_ref_title(ref)),
            media_type=media_type,
            source=source,
            thumbnail_path=thumbnail_path,
        )
        if request is None:
            return
        self.setAsIdleRequested.emit(request)

    @Slot(result=float)
    def imageFramingAspectRatio(self) -> float:  # noqa: N802 - QML API
        try:
            ratio = self._projection_aspect_ratio_provider()
        except Exception:  # noqa: BLE001 - defensive UI provider boundary
            ratio = DEFAULT_PROJECTION_ASPECT_RATIO
        if not isinstance(ratio, ProjectionAspectRatio):
            ratio = DEFAULT_PROJECTION_ASPECT_RATIO
        return ratio.value

    @Slot(str, result=float)
    def imageFramingSourceAspectRatio(self, item_id: str) -> float:  # noqa: N802
        return float(
            self._media_tree_runtime.registry.state(
                self._tree_session.owner_id,
                item_id,
            ).image_aspect_ratio
        )

    @Slot(str, float, float, float, float, float, bool)
    def setImageFraming(  # noqa: N802 - QML API
        self,
        item_id: str,
        zoom: float,
        norm_x: float,
        norm_y: float,
        source_width: float,
        source_height: float,
        snap_zoom_to_cover: bool,
    ) -> None:
        node = self._find_node(item_id)
        if not node or node.get("type") != "media":
            return
        ref = node.get("media_ref") or {}
        media_type = node.get("media_type") or self._media_type_from_ref(ref)
        if media_type != "image":
            return
        source_aspect_ratio = self.imageFramingSourceAspectRatio(item_id)
        if source_aspect_ratio > 0.0:
            source_width = source_aspect_ratio
            source_height = 1.0
        current_transform = image_transform_from_record(node.get("image_framing"))
        transform = prepare_image_transform_for_aspect(
            source_width,
            source_height,
            self.imageFramingAspectRatio(),
            current_transform,
            ImageTransform(zoom, norm_x, norm_y),
            snap_zoom_to_cover=snap_zoom_to_cover,
        )
        record = image_transform_to_record(transform)
        current = image_transform_to_record(current_transform)
        if record == current:
            return
        if record is None:
            node.pop("image_framing", None)
        else:
            node["image_framing"] = record
        _emit_controller_state_changed(self)
        self._schedule_image_framing_save()

    @Slot(str)
    def resetImageFraming(self, item_id: str) -> None:  # noqa: N802 - QML API
        node = self._find_node(item_id)
        if not node or "image_framing" not in node:
            return
        node.pop("image_framing", None)
        _emit_controller_state_changed(self)
        self._schedule_image_framing_save()

    @Slot(str, float, float, float)
    def setMediaTrim(  # noqa: N802 - QML API
        self,
        item_id: str,
        start_ms: float,
        end_ms: float,
        duration_ms: float,
    ) -> None:
        node = self._find_node(item_id)
        if not node or node.get("type") != "media":
            return
        ref = node.get("media_ref") or {}
        media_type = node.get("media_type") or self._media_type_from_ref(ref)
        if media_type not in {"audio", "video"}:
            return
        try:
            trim = MediaTrim.from_millisecond_bounds(start_ms, end_ms, duration_ms)
        except (TypeError, ValueError):
            return
        values = {
            "start_trim_ticks": trim.start_trim_ticks,
            "end_trim_ticks": trim.end_trim_ticks,
            "base_duration_ticks": trim.base_duration_ticks,
        }
        for field, value in values.items():
            ref.pop(field, None)
            if field != "base_duration_ticks" and value == 0:
                node.pop(field, None)
            else:
                node[field] = value
        self.stateChanged.emit()
        self._save()

    def _schedule_image_framing_save(self) -> None:
        self._image_framing_save_pending = True
        self._image_framing_save_timer.start()

    def _flush_image_framing_save(self) -> bool:
        if not getattr(self, "_image_framing_save_pending", False):
            return True
        timer = getattr(self, "_image_framing_save_timer", None)
        if timer is not None:
            timer.stop()
        return bool(self._save())

    @Slot(str)
    def removeItem(self, item_id: str):
        if getattr(self, "_folder_mutation_pending", False):
            return
        if self._tree_session.remove_pending_node(item_id):
            return
        result = MeetingTreeController._remove_media_ids(self, {item_id})
        MeetingTreeController._warn_blocked_removal(self, result)

    def remove_additional_media(self, scope_id: str = "root") -> MediaRemovalResult:
        """Remove additional committed occurrences, without confirmation UI."""
        return MeetingTreeController._remove_media_ids(self, set(select_media_ids(
            self._nodes, scope_id, eligible=additional_meeting_media,
        )))

    @Slot(str)
    def removeAdditionalMedia(self, scope_id: str) -> None:
        if getattr(self, "_folder_mutation_pending", False):
            return
        kind, _, node_id = scope_id.partition(":")
        node = self._find_node(node_id)
        if kind not in {"section", "subsection"} or not node or node.get("type") != kind:
            return
        selected = set(select_media_ids(
            self._nodes, scope_id, eligible=additional_meeting_media,
        ))
        if not selected:
            return
        context = (self._tree_key, self._tree_session.generation)
        if not confirm_additional_media_removal(
            _dialog_parent(self.parent()), display_meeting_section_title(node), len(selected),
        ):
            return
        if context != (self._tree_key, self._tree_session.generation):
            return
        selected.intersection_update(select_media_ids(
            self._nodes, scope_id, eligible=additional_meeting_media,
        ))
        result = MeetingTreeController._remove_media_ids(self, selected)
        MeetingTreeController._warn_blocked_removal(self, result)

    def _warn_blocked_removal(self, result: MediaRemovalResult) -> None:
        if not result.blocked_ids:
            return
        blocked = set(result.blocked_ids)
        titles = ", ".join(
            str(node.get("title") or self._url_for_node(node))
            for node in iter_nodes(self._nodes)
            if node.get("type") == "media" and node.get("id") in blocked
        )
        warn_playing_media_removal(_dialog_parent(self.parent()), titles)

    def _remove_media_ids(
        self, item_ids: set[str], *, container_id: str = "",
    ) -> MediaRemovalResult:
        """Commit one logical edit before scheduling owned-file cleanup."""
        if getattr(self, "_folder_mutation_pending", False):
            return MediaRemovalResult(failed_ids=tuple(sorted(item_ids)))
        selected = [
            node for node in iter_nodes(self._nodes)
            if node.get("type") == "media" and node.get("id") in item_ids
        ]
        active_sources = tuple(
            QUrl(source).toLocalFile() if QUrl(source).isLocalFile() else source
            for source in getattr(self, "_active_media_paths_provider", lambda: ())()
            if source
        )
        blocked_ids = tuple(
            str(node["id"]) for node in selected
            if any(
                same_local_source(self._url_for_node(node), source)
                for source in active_sources
            )
        )
        blocked = set(blocked_ids)
        selected = [node for node in selected if str(node["id"]) not in blocked]
        removed_ids = {str(node["id"]) for node in selected}
        container = self._find_node(container_id) if container_id else None
        if not selected and container is None:
            return MediaRemovalResult(
                blocked_ids=blocked_ids,
                missing_ids=tuple(sorted(item_ids - blocked)),
            )
        previous_nodes = self._nodes
        previous_deleted = set(self._deleted_source_keys)
        previous_linked = dict(self._linked_folder_files)
        previous_imports = copy.deepcopy(self._meeting_folder_imports)
        previous_hidden = copy.deepcopy(getattr(self, "_hidden_canonical_media", {}))
        previous_framing_pending = getattr(self, "_image_framing_save_pending", False)
        cleanup = []
        for node in selected:
            item_id = str(node["id"])
            MeetingTreeController._remember_hidden_canonical_media(self, node)
            linked_source = node.get("linked_folder_source", "")
            if linked_source and not node.get("meeting_generated"):
                file_path = self._url_for_node(node)
                if MeetingTreeController._is_direct_meeting_folder_media(self, item_id, file_path):
                    cleanup.append((item_id, file_path, linked_source))
                self._linked_folder_files.pop(file_path, None)
                self._cleanup_meeting_folder_import_for_removed_node(
                    item_id, file_path, source_removed=False,
                )
            self._remember_deleted_sources(node, include_media=True)
        self._nodes = without_media(self._nodes, removed_ids)
        if container is not None:
            self._remember_deleted_sources(container, include_media=False)
            surviving = self._find_node(container_id)
            replace_tree_node(self._nodes, container_id, media_descendants(surviving))
        saved = False
        durability_pending = False
        try:
            try:
                saved = self._save(require_staged_sync=True)
            except _SyncRecoveryPending:
                # A published journal operation cannot safely be rolled back.
                # Keep its logical state for retry but report it as pending.
                saved = True
                durability_pending = True
        finally:
            if not saved:
                self._nodes = previous_nodes
                self._deleted_source_keys = previous_deleted
                self._linked_folder_files = previous_linked
                self._meeting_folder_imports = previous_imports
                self._hidden_canonical_media = previous_hidden
                MeetingTreeController._refresh_canonical_restore_state(self)
                if previous_framing_pending:
                    self._schedule_image_framing_save()
        if not saved:
            return MediaRemovalResult(
                blocked_ids=blocked_ids,
                failed_ids=tuple(str(node["id"]) for node in selected),
            )
        for node in selected:
            self._cancel_media_info_requests_for_item(str(node["id"]))
        self._emit_section_counts()
        if getattr(getattr(self, "_sync_snapshot", None), "durability_pending", False):
            # Leave owned files in place until the journal edit reaches durable
            # sync storage. The normal sync retry will finish this cleanup.
            document_id = self._sync_snapshot.document_id
            self._deferred_media_cleanup.extend(
                (self._tree_key, document_id, item_id, file_path, source)
                for item_id, file_path, source in cleanup
            )
        else:
            MeetingTreeController._schedule_linked_media_cleanup(self, cleanup)
        return MediaRemovalResult(
            removed_ids=(
                () if durability_pending else tuple(str(node["id"]) for node in selected)
            ),
            blocked_ids=blocked_ids,
            missing_ids=tuple(sorted(item_ids - removed_ids - blocked)),
            pending_ids=(
                tuple(str(node["id"]) for node in selected) if durability_pending else ()
            ),
        )

    def _schedule_linked_media_cleanup(self, cleanup: list[tuple[str, str, str]]) -> None:
        scheduled_sources = set()
        for item_id, file_path, linked_source in cleanup:
            source = os.path.normcase(os.path.normpath(file_path))
            if source not in scheduled_sources:
                scheduled_sources.add(source)
                self._queue_linked_media_removal(item_id, file_path, linked_source)

    def _release_deferred_media_cleanup(
        self, *, published_document_id: str | None = None, detached: bool = False,
    ) -> None:
        """Retire owned files only after the matching deletion has a durable owner."""
        if detached and self._sync_enabled:
            return
        folder = os.path.normcase(os.path.abspath(self._sync_folder)) if self._sync_folder else ""
        retained = []
        ready = []
        for tree_key, document_id, item_id, file_path, source in getattr(
            self, "_deferred_media_cleanup", [],
        ):
            matches = (
                tree_key == self._tree_key
                and folder
                and os.path.normcase(os.path.abspath(source)) == folder
                and (
                    detached
                    or (document_id is not None and document_id == published_document_id)
                )
            )
            if matches:
                ready.append((item_id, file_path, source))
            else:
                retained.append((tree_key, document_id, item_id, file_path, source))
        self._deferred_media_cleanup = retained
        MeetingTreeController._schedule_linked_media_cleanup(self, ready)

    def _queue_linked_media_removal(
        self,
        item_id: str,
        file_path: str,
        linked_source: str,
    ) -> None:
        owner_id = self._tree_session.owner_id
        if not item_id or not owner_id:
            return
        # Logical removal has been accepted by the local store or sync journal.
        referenced = any(
            other.get("type") == "media" and same_local_source(self._url_for_node(other), file_path)
            for other in iter_nodes(self._nodes)
        )
        if referenced:
            return
        operation_id = f"meeting-remove:{uuid.uuid4().hex}"
        stage = QCoreApplication.translate("MediaDestinationDialog", "Preparing media")
        tree_key = self._tree_key
        identity = self._sync_identity
        document_id = getattr(self, "_sync_snapshot", ReplicaSnapshot()).document_id

        def run(report, _cancellation):
            report(MediaOperationProgress(MediaOperationState.FINALIZING, stage=stage))
            if identity is None:
                return self._watched_folder_file_store.remove_file_inside(file_path, linked_source)
            return self._sync_service.remove_media_file(
                Path(linked_source), identity, file_path, document_id=document_id,
                file_store=self._watched_folder_file_store,
            )

        def commit(value: object) -> None:
            if not isinstance(value, bool):
                raise TypeError("Meeting media removal returned an invalid result")
            if not value or self._sync_enabled or self._tree_key != tree_key:
                return
            if any(
                other.get("type") == "media"
                and same_local_source(self._url_for_node(other), file_path)
                for other in iter_nodes(self._nodes)
            ):
                return
            self._cleanup_meeting_folder_import_for_removed_node(
                "", file_path, source_removed=True,
            )
            self._save()

        self._media_tree_runtime.operations.submit(
            MediaOperationSpec(
                operation_id=operation_id,
                scope_id=owner_id,
                subject_id=item_id,
                operation_type="meeting_linked_media_remove",
                conflict_key=child_folder_resource_claim(linked_source),
                presentation=MediaOperationPresentation.TREE_LOCAL,
                runner=run,
                commit=commit,
                priority=100,
                initial_stage=stage,
                retryable=True,
            )
        )

    def _is_direct_meeting_folder_media(self, node_id: str, file_path: str) -> bool:
        if node_id in MeetingTreeController._meeting_folder_imported_node_ids(self):
            return True
        for record in getattr(self, "_meeting_folder_imports", {}).values():
            if not isinstance(record, dict):
                continue
            source_path = str(record.get("path") or "")
            if (
                record.get("kind") == "media"
                and file_path
                and source_path
                and same_local_source(source_path, file_path)
            ):
                return True
        return False

    def _remember_hidden_canonical_media(self, node: Node) -> None:
        source_key = str(node.get("meeting_source_key") or "")
        if node.get("type") == "media" and node.get("meeting_generated") and source_key:
            hidden_media = getattr(self, "_hidden_canonical_media", None)
            if hidden_media is None:
                hidden_media = {}
                self._hidden_canonical_media = hidden_media
            hidden_media[source_key] = copy.deepcopy(node)

    def _meeting_folder_imported_node_ids(self) -> set[str]:
        result: set[str] = set()
        for record in getattr(self, "_meeting_folder_imports", {}).values():
            if not isinstance(record, dict):
                continue
            node_ids = record.get("node_ids", [])
            if not isinstance(node_ids, list):
                continue
            result.update(str(node_id) for node_id in node_ids if node_id)
        return result

    def _cleanup_meeting_folder_import_for_removed_node(
        self,
        node_id: str,
        file_path: str,
        *,
        source_removed: bool,
    ) -> None:
        if not node_id and not file_path:
            return
        for key, record in list(self._meeting_folder_imports.items()):
            if not isinstance(record, dict):
                continue
            record_path = str(record.get("path") or "")
            node_ids = [str(value) for value in record.get("node_ids", []) if value]
            contains_node = bool(node_id and node_id in node_ids)
            same_source_file = bool(
                file_path and record_path and same_local_source(record_path, file_path)
            )
            source_is_gone = bool(record_path and same_source_file and source_removed)
            if source_is_gone:
                self._meeting_folder_imports.pop(key, None)
                continue
            if contains_node:
                remaining = [value for value in node_ids if value != node_id]
                if remaining != node_ids:
                    record["node_ids"] = remaining

    @Slot(str)
    def renameItem(self, item_id: str):
        node = self._find_node(item_id)
        if not node or node.get("type") != "media":
            return
        dlg = NameDialog(node.get("title", ""), lang=True, parent=_dialog_parent(self.parent()))
        dlg.setWindowTitle(QCoreApplication.translate(_PLAYLIST_EDIT_CONTEXT, "Rename media"))
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        name = dlg.get_name()
        if not name:
            return
        node["title"] = name
        node["user_title_override"] = True
        ref = node.setdefault("media_ref", {})
        ref["label"] = name
        self._save()
        _emit_controller_state_changed(self)

    @Slot(str)
    def downloadItem(self, item_id: str):
        url = self._url_for_node_id(item_id)
        if not url:
            return
        mgr = self._media_cache_manager
        state = self._media_tree_runtime.registry.state(
            self._tree_session.owner_id,
            item_id,
        )
        if not state.cached and not mgr.is_prefetching(url):
            mgr.prefetch(url, priority=True)
            self._emit_cloud_for_node(item_id)

    @Slot(str, str)
    def renameMarker(self, marker_id: str, text: str):
        node = self._find_node(marker_id)
        if not node or node.get("type") != "marker":
            return
        node["text"] = text
        node["user_title_override"] = True
        self._save()
        _emit_controller_state_changed(self)

    @Slot(str)
    def deleteMarker(self, marker_id: str):
        node = self._find_node(marker_id)
        if node:
            self._remember_deleted_sources(node, include_media=False)
        if self._replace_node(marker_id, []):
            self._save_and_emit_replace(marker_id, [])

    @Slot(str)
    def renameSection(self, section_id: str):
        node = self._find_node(section_id)
        if not node or node.get("type") not in ("section", "subsection"):
            return
        canonical = MeetingTreeController._canonical_counterpart(self, node)
        initial_title = display_meeting_section_title(node)
        label = (
            QCoreApplication.translate(_PLAYLIST_EDIT_CONTEXT, "Subsection name:")
            if node.get("type") == "subsection"
            else QCoreApplication.translate(_PLAYLIST_EDIT_CONTEXT, "Section name:")
        )
        dlg = NameDialog(initial_title, lang=True, parent=_dialog_parent(self.parent()), label=label)
        dlg.setWindowTitle(QCoreApplication.translate(_PLAYLIST_EDIT_CONTEXT, "Rename section"))
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        name = dlg.get_name()
        if not name:
            return
        canonical_title = display_meeting_section_title(canonical) if canonical is not None else ""
        if canonical is not None and name == canonical_title:
            canonical_value = str(canonical.get("title") or "")
            if str(node.get("title") or "") == canonical_value and not node.get(
                "user_title_override"
            ):
                return
            node["title"] = canonical_value
            node.pop("user_title_override", None)
        else:
            if name == initial_title:
                return
            node["title"] = name
            node["user_title_override"] = True
        self._save()
        self._emit_section_changed(node)

    @Slot(str)
    def deleteSection(self, section_id: str):
        if getattr(self, "_folder_mutation_pending", False):
            return
        node = self._find_node(section_id)
        if not node or node.get("type") not in ("section", "subsection"):
            return
        scope_id = f"{node['type']}:{section_id}"
        selected = set(select_media_ids(self._nodes, scope_id))
        context = (self._tree_key, self._tree_session.generation)
        choice = confirm_container_removal(
            _dialog_parent(self.parent()), display_meeting_section_title(node),
            subsection=node.get("type") == "subsection",
        )
        if choice is ContainerRemovalChoice.CANCEL:
            return
        if context != (self._tree_key, self._tree_session.generation):
            return
        node = self._find_node(section_id)
        if not node or node.get("type") not in ("section", "subsection"):
            return
        selected.intersection_update(select_media_ids(self._nodes, scope_id))
        result = MeetingTreeController._remove_media_ids(
            self,
            selected if choice is ContainerRemovalChoice.DELETE_MEDIA else set(),
            container_id=section_id,
        )
        MeetingTreeController._warn_blocked_removal(self, result)

    @Slot(str)
    def recolorSection(self, section_id: str):
        node = self._find_node(section_id)
        if not node or node.get("type") not in ("section", "subsection"):
            return
        dlg = HuePickerDialog(int(node.get("color_hue", 215)), parent=_dialog_parent(self.parent()))
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        node["color_hue"] = dlg.selected_hue()
        self._save()
        self._emit_section_changed(node)

    @Slot(str)
    def toggleCollapse(self, section_id: str):
        node = self._find_node(section_id)
        if not node or node.get("type") not in ("section", "subsection"):
            return
        node["collapsed"] = not bool(node.get("collapsed", False))
        self._save()
        _emit_controller_state_changed(self)

    @Slot()
    def pointerEnter(self):  # noqa: N802
        self.pointerEntered.emit()

    @Slot(str, int)
    def pointerCursorEnter(  # noqa: N802
        self,
        cursor_source: str,
        cursor_shape: int,
    ):
        self.pointerCursorEntered.emit(cursor_source, cursor_shape)

    @Slot(str, int)
    def pointerCursorChange(  # noqa: N802
        self,
        cursor_source: str,
        cursor_shape: int,
    ):
        self.pointerCursorChanged.emit(cursor_source, cursor_shape)

    @Slot(str)
    def pointerCursorExit(self, cursor_source: str):  # noqa: N802
        self.pointerCursorExited.emit(cursor_source)

    @Slot()
    def pointerExit(self):  # noqa: N802
        self.pointerExited.emit()

    @Slot(str, str, str, result=bool)
    def canDrop(self, node_id: str, node_type: str, target_list_id: str) -> bool:
        return can_drop_tree_node(node_type, target_list_id)

    @Slot(result=int)
    def treeStructureRevision(self) -> int:  # noqa: N802
        return self._tree_session.structure_revision

    @Slot(result=str)
    def treeIdentity(self) -> str:  # noqa: N802
        return self._tree_session.tree_id

    @Slot(str, str, int, str, int, result=bool)
    def moveNode(
        self,
        node_id: str,
        target_list_id: str,
        insert_index: int,
        expected_tree_id: str,
        expected_structure_revision: int,
    ) -> bool:
        if (
            expected_tree_id != self._tree_session.tree_id
            or expected_structure_revision != self._tree_session.structure_revision
        ):
            return False
        if not move_tree_node(self._nodes, node_id, target_list_id, insert_index):
            return False
        self._save()
        self.stateChanged.emit()
        self._emit_section_counts()
        return True

    def _connect_services(self) -> None:
        self._svc.media_resolved.connect(self._on_media_resolved)
        mgr = self._media_cache_manager
        mgr.cache_changed.connect(self._on_cache_changed)
        mgr.cache_removed.connect(self._on_cache_removed)
        mgr.prefetch_progress.connect(self._on_prefetch_progress)
        mgr.prefetch_error.connect(self._on_prefetch_error)

    def _save(self, *, require_staged_sync: bool = False) -> bool:
        self._image_framing_save_timer.stop()
        self._image_framing_save_pending = False
        MeetingTreeController._prune_deleted_source_keys(self)
        MeetingTreeController._refresh_canonical_restore_state(self)
        if not self._tree_key:
            return True
        if self._sync_enabled:
            storage_key = self._snapshot_storage_key()
            binding_pending = storage_key in getattr(
                self, "_sync_binding_writes", {},
            )
            if require_staged_sync:
                if binding_pending:
                    self.storageSaveFailed.emit(
                        self._tree_key, "Meeting sync binding is still being saved",
                    )
                    return False
                try:
                    if not self._schedule_sync_manifest_save(
                        require_staged=True, persist_recovery=False,
                    ):
                        log.warning("Cannot save meeting edit without a durable sync journal")
                        self.storageSaveFailed.emit(
                            self._tree_key, "Meeting sync journal is unavailable",
                        )
                        return False
                except (MeetingSyncError, OSError) as exc:
                    log.warning("Could not stage meeting edit: %s", exc)
                    self.storageSaveFailed.emit(self._tree_key, str(exc))
                    return False
                if getattr(self._sync_snapshot, "durability_pending", False):
                    self.storageSaveFailed.emit(
                        self._tree_key,
                        "Meeting sync journal durability is pending verification",
                    )
            else:
                if binding_pending:
                    # Ordinary edits have no transaction rollback. Persist the
                    # binding and current tree before sending an edit to a
                    # journal that a fresh offline process could not discover.
                    self._unstaged_sync_edits.add(storage_key)
                    try:
                        self._binding_save_inline = True
                        local_saved = self._save_local_cache(durable=True)
                    except OSError as exc:
                        self.storageSaveFailed.emit(self._tree_key, str(exc))
                        return False
                    finally:
                        self._binding_save_inline = False
                    if not local_saved:
                        return False
                    MeetingTreeController._stage_recovered_local_edit(self, persist=False)
                else:
                    self._schedule_sync_manifest_save(persist_recovery=False)
        # Once a synced edit is staged, its journal is authoritative.
        # A rejected local cache request cannot undo the durable edit.
        pending_durability = bool(
            self._sync_enabled
            and getattr(self._sync_snapshot, "durability_pending", False)
        )
        try:
            local_saved = (
                self._save_local_cache(durable=True)
                if pending_durability else self._save_local_cache()
            )
        except OSError as exc:
            if not (self._sync_enabled and (require_staged_sync or pending_durability)):
                raise
            log.warning("Could not queue local snapshot for staged meeting edit: %s", exc)
            if pending_durability:
                self.storageSaveFailed.emit(self._tree_key, str(exc))
                if require_staged_sync:
                    raise _SyncRecoveryPending from exc
            return True
        if not local_saved and self._sync_enabled and (require_staged_sync or pending_durability):
            log.debug("Recovery snapshot is queued while meeting sync is pending")
            if pending_durability:
                if require_staged_sync:
                    raise _SyncRecoveryPending
            return True
        return local_saved

    def _save_local_cache(self, *, durable: bool = False) -> bool:
        self._local_edit_revision = getattr(self, "_local_edit_revision", 0) + 1
        MeetingTreeController._cancel_local_snapshot(self)
        if not self._tree_key:
            return True
        tree_key = self._tree_key
        nodes = clone_nodes(self._nodes)
        canonical_hash = self._canonical_hash
        deleted = set(self._deleted_source_keys)
        linked = dict(self._linked_folder_files) or None
        imports = copy.deepcopy(self._meeting_folder_imports) or None
        overview = self._current_overview()
        canonical_nodes = clone_nodes(getattr(self, "_canonical_nodes", []))
        canonical_generation = getattr(self, "_canonical_reset_generation", 0)
        hidden_media = copy.deepcopy(getattr(self, "_hidden_canonical_media", {}))
        linked_sync = {
            "folder": getattr(self, "_sync_folder", ""),
            "enabled": getattr(self, "_sync_enabled", False),
            "snapshot": getattr(self, "_sync_snapshot", ReplicaSnapshot()).to_dict(),
        }
        storage_key = self._snapshot_storage_key(tree_key)
        recovery_base = getattr(self, "_sync_recovery_bases", {}).get(storage_key)
        if recovery_base is not None:
            linked_sync["snapshot"] = recovery_base.to_dict()
        if storage_key in getattr(self, "_unstaged_sync_edits", set()):
            linked_sync["staging_pending"] = True
        deletion = getattr(self, "_folder_deletion_persistence", {}).get(tree_key)

        def persist_snapshot() -> None:
            self._store.save(
                tree_key,
                nodes,
                canonical_hash,
                deleted,
                linked,
                imports,
                overview,
                canonical_nodes=canonical_nodes,
                canonical_reset_generation=canonical_generation,
                hidden_canonical_media=hidden_media,
                linked_sync=linked_sync,
            )
            if deletion is not None:
                deletion.acknowledge()

        snapshots = self._media_tree_runtime.snapshots
        try:
            receipt = snapshots.request_critical(storage_key, persist_snapshot) if durable else None
            generation = receipt.generation if receipt else snapshots.request(
                storage_key, persist_snapshot,
            )
        except OSError:
            # An immediate recovery write may fail while background retries
            # remain viable. Replace any older pending body with this snapshot.
            retry_generation = snapshots.request(storage_key, persist_snapshot)
            self._latest_snapshot_generation = retry_generation
            binding_writes = getattr(self, "_sync_binding_writes", {})
            if retry_generation > 0 and storage_key in binding_writes:
                binding_writes[storage_key] = retry_generation
            raise
        if generation <= 0:
            if durable:
                raise OSError("Meeting recovery snapshot writer is unavailable")
            return False
        self._latest_snapshot_generation = generation
        binding_writes = getattr(self, "_sync_binding_writes", {})
        if durable and receipt is not None and receipt.durable:
            binding_writes.pop(storage_key, None)
        elif storage_key in binding_writes:
            binding_writes[storage_key] = generation
        derived_timer = getattr(self, "_derived_media_save_timer", None)
        if derived_timer is not None:
            derived_timer.stop()
        derived_patches = getattr(self, "_derived_media_patches", None)
        if derived_patches is not None:
            derived_patches.clear()
        if durable and receipt is not None and not receipt.durable:
            return False
        return True

    def _snapshot_storage_key(self, tree_key: str | None = None) -> str:
        return meeting_snapshot_write_key(self._store.path, tree_key or self._tree_key)

    def _await_inserted_snapshot(
        self,
        committed: Sequence[Node],
        complete: Callable[[Sequence[Node], bool, bool], None],
    ) -> None:
        if self._sync_enabled and not getattr(getattr(self, "_sync_snapshot", None), "durability_pending", False):
            complete(self._nodes, False, False)
        elif committed and self.has_pending_snapshot_write():
            self._external_write_receipts.append(_PendingExternalWrite(
                self._snapshot_storage_key(),
                self._latest_snapshot_generation,
                frozenset(node["id"] for node in committed),
                complete,
                staged_for_sync=self._sync_enabled,
            ))
        else:
            saved = self._store.cached_snapshot(self._tree_key)
            complete(saved.nodes if saved is not None else (), False, False)

    def _finish_external_writes(self, key: str, generation: int, *, failed: bool = False) -> None:
        receipts = [
            receipt for receipt in self._external_write_receipts
            if receipt.key == key and receipt.generation <= generation
        ]
        if not receipts:
            return
        self._external_write_receipts = [
            receipt for receipt in self._external_write_receipts if receipt not in receipts
        ]
        saved = self._store.cached_snapshot(self._tree_key)
        saved_nodes = saved.nodes if saved is not None else ()
        persisted_ids = {node["id"] for node in iter_nodes(saved_nodes)}
        if failed:
            rejected_ids = {
                node_id for receipt in receipts if not receipt.staged_for_sync
                for node_id in receipt.node_ids if node_id not in persisted_ids
            }
            if rejected_ids:
                self._media_tree_runtime.snapshots.discard_failed(key, generation)
                for node_id in rejected_ids:
                    self._replace_node(node_id, [])
                self._emit_section_counts()
                if (
                    saved is None or self._nodes != saved_nodes
                    or self._deleted_source_keys != saved.deleted_source_keys
                    or self._tree_key in self._detach_pending_persistence
                    or self._tree_key in self._folder_deletion_persistence
                ):
                    # Requeue unrelated edits and pending binding changes.
                    self._save_local_cache()
        for receipt in receipts:
            rejected = failed and bool(receipt.node_ids - persisted_ids)
            receipt.complete(saved_nodes, rejected, failed and receipt.staged_for_sync)

    @Slot(str, int)
    def _on_snapshot_write_completed(self, key: str, _generation: int) -> None:
        binding_writes = getattr(self, "_sync_binding_writes", {})
        if key in binding_writes and _generation >= binding_writes[key] > 0:
            binding_writes.pop(key)
            if key == self._snapshot_storage_key() and not getattr(
                self, "_binding_save_inline", False,
            ):
                MeetingTreeController._stage_recovered_local_edit(self)
        pending_deletions = getattr(self, "_folder_deletion_persistence", {})
        for tree_key in tuple(pending_deletions):
            if key == self._snapshot_storage_key(tree_key):
                pending_deletions.pop(tree_key)
                if tree_key == self._tree_key:
                    self._request_sync_refresh()
        pending_detach = getattr(self, "_detach_pending_persistence", set())
        for tree_key in tuple(pending_detach):
            if key == self._snapshot_storage_key(tree_key):
                pending_detach.remove(tree_key)
                if tree_key == self._tree_key and not self._sync_enabled:
                    MeetingTreeController._release_deferred_media_cleanup(self, detached=True)
                    self._request_sync_refresh()
        if key == self._snapshot_storage_key():
            self.storageSaved.emit(self._tree_key)
            if getattr(self, "_external_write_receipts", None):
                self._finish_external_writes(key, _generation)

    @Slot(str, int, str)
    def _on_snapshot_write_failed(
        self,
        key: str,
        _generation: int,
        message: str,
    ) -> None:
        if key == self._snapshot_storage_key():
            if getattr(self, "_external_write_receipts", None):
                self._finish_external_writes(key, _generation, failed=True)
            self.storageSaveFailed.emit(self._tree_key, message)

    def _current_overview(self) -> MeetingTreeOverview | None:
        if self._overview is None:
            return None
        return MeetingTreeOverview(
            title=self._overview.title,
            media_count=count_media(self._nodes),
            cover_bytes=self._overview.cover_bytes,
        )

    def _schedule_sync_manifest_save(
        self, *, delay_ms: int = _SYNC_SAVE_DEBOUNCE_MS,
        require_staged: bool = False,
        persist_recovery: bool = True,
    ) -> bool:
        if not self._sync_identity or not self._sync_folder:
            return False
        cancel_refresh = getattr(self, "_cancel_sync_refresh", None)
        folder = Path(self._sync_folder)
        key = os.path.normcase(os.path.abspath(folder))
        now = time.monotonic()
        previous = self._pending_sync_saves.get(key)
        request = _PendingSyncSave(
            folder=folder,
            identity=self._sync_identity,
            nodes=clone_nodes(self._nodes),
            deleted_source_keys=set(self._deleted_source_keys),
            linked_folder_files=dict(self._linked_folder_files),
            meeting_folder_imports=copy.deepcopy(self._meeting_folder_imports),
            canonical_reset_generation=getattr(
                self,
                "_canonical_reset_generation",
                0,
            ),
            hidden_canonical_media=copy.deepcopy(getattr(self, "_hidden_canonical_media", {})),
            expected_revision=self._sync_revision,
            snapshot=getattr(self, "_sync_snapshot", None),
            next_attempt_at=now + max(0, delay_ms) / 1000,
            generation=(previous.generation + 1) if previous else 1,
            first_attempt_at=previous.first_attempt_at if previous else None,
            retry_index=previous.retry_index if previous else 0,
        )
        service = getattr(self, "_sync_service", None)
        staged_successfully = False
        if isinstance(service, MeetingLinkedFolderSync):
            recovery_base = request.snapshot
            try:
                staged = service.save_tree(
                    request.folder, request.identity, nodes=request.nodes,
                    deleted_source_keys=request.deleted_source_keys,
                    linked_folder_files=request.linked_folder_files,
                    meeting_folder_imports=request.meeting_folder_imports,
                    canonical_reset_generation=request.canonical_reset_generation,
                    hidden_canonical_media=request.hidden_canonical_media,
                    base_snapshot=request.snapshot, stage_only=True,
                )
            except (MeetingSyncError, OSError):
                if not require_staged:
                    self._pending_sync_saves[key] = request
                    if callable(cancel_refresh):
                        cancel_refresh()
                    self._arm_sync_save_timer()
                    self.syncStateChanged.emit()
                raise
            request.snapshot = staged.snapshot
            request.nodes = clone_nodes(staged.nodes)
            self._sync_snapshot = staged.snapshot
            staged_successfully = True
            if staged.snapshot.durability_pending:
                # The operation may not exist after restart. Keep the desired
                # tree against a confirmed causal base until replay is safe.
                storage_key = self._snapshot_storage_key()
                edits = getattr(self, "_unstaged_sync_edits", None)
                if edits is None:
                    edits = self._unstaged_sync_edits = set()
                edits.add(storage_key)
                bases = getattr(self, "_sync_recovery_bases", None)
                if bases is None:
                    bases = self._sync_recovery_bases = {}
                if isinstance(recovery_base, ReplicaSnapshot):
                    bases.setdefault(storage_key, recovery_base)
                if persist_recovery:
                    try:
                        self._save_local_cache(durable=True)
                    except OSError as exc:
                        log.warning("Could not persist uncertain meeting sync edit: %s", exc)
                        self.storageSaveFailed.emit(self._tree_key, str(exc))
        if require_staged and not staged_successfully:
            return False
        self._pending_sync_saves[key] = request
        if callable(cancel_refresh):
            cancel_refresh()
        self._arm_sync_save_timer()
        self.syncStateChanged.emit()
        return staged_successfully

    def _arm_sync_save_timer(self) -> None:
        if self._sync_save_inflight is not None:
            self._sync_save_timer.stop()
            return
        if not self._pending_sync_saves:
            self._sync_save_timer.stop()
            return
        next_attempt = min(request.next_attempt_at for request in self._pending_sync_saves.values())
        delay_ms = max(0, int((next_attempt - time.monotonic()) * 1000))
        self._sync_save_timer.start(delay_ms)

    def _save_sync_manifest(self) -> None:
        """Immediately enqueue the latest state and run one due transaction."""

        self._schedule_sync_manifest_save(delay_ms=0)
        self._drain_sync_manifest_saves()

    def _drain_sync_manifest_saves(self) -> None:
        if self._sync_save_inflight is not None:
            return
        if not self._pending_sync_saves:
            self.syncStateChanged.emit()
            return
        now = time.monotonic()
        key, request = min(
            self._pending_sync_saves.items(),
            key=lambda item: item[1].next_attempt_at,
        )
        if request.next_attempt_at > now:
            self._arm_sync_save_timer()
            return
        if request.first_attempt_at is None:
            request.first_attempt_at = now
        generation = request.generation
        self._sync_save_inflight = (key, generation)
        self._sync_save_timer.stop()
        future = self._sync_save_executor.submit(
            self._media_tree_runtime.resource_lanes.run,
            child_folder_resource_claim(request.folder),
            lambda: self._sync_service.save_tree(
                request.folder,
                request.identity,
                nodes=request.nodes,
                deleted_source_keys=request.deleted_source_keys,
                linked_folder_files=request.linked_folder_files,
                meeting_folder_imports=request.meeting_folder_imports,
                expected_revision=request.expected_revision,
                base_snapshot=request.snapshot,
                canonical_reset_generation=request.canonical_reset_generation,
                hidden_canonical_media=request.hidden_canonical_media,
            ),
        )
        self._sync_save_future = future
        future.add_done_callback(
            lambda completed, save_key=key, save_generation=generation: (
                self._emit_sync_save_completed(
                    save_key,
                    save_generation,
                    completed,
                )
            )
        )

    def _emit_sync_save_completed(
        self,
        key: str,
        generation: int,
        future: Future[MeetingSyncRecord],
    ) -> None:
        try:
            record = future.result()
        except BaseException as exc:  # noqa: BLE001 - worker-to-Qt exception boundary
            self._syncSaveCompleted.emit(key, generation, None, exc)
        else:
            self._syncSaveCompleted.emit(key, generation, record, None)

    @Slot(str, int, object, object)
    def _on_sync_save_completed(
        self,
        key: str,
        generation: int,
        saved_record: MeetingSyncRecord | None,
        error: BaseException | None,
    ) -> None:
        self._sync_save_inflight = None
        self._sync_save_future = None
        request = self._pending_sync_saves.get(key)
        if request is None:
            self._arm_sync_save_timer()
            return

        now = time.monotonic()
        is_latest = request.generation == generation
        if error is None and saved_record is not None:
            if is_latest:
                transport_pending = bool(
                    saved_record.pending_count or saved_record.waiting_count or saved_record.resource_error
                )
                if transport_pending:
                    # Keep retrying even if this meeting is no longer on screen.
                    # The body and causal base must advance together; otherwise
                    # a retry could delete remote nodes absent in the old body.
                    request.nodes = clone_nodes(saved_record.nodes)
                    request.snapshot = saved_record.snapshot
                    request.deleted_source_keys = set(saved_record.deleted_source_keys)
                    request.linked_folder_files = dict(saved_record.linked_folder_files)
                    request.meeting_folder_imports = copy.deepcopy(saved_record.meeting_folder_imports)
                    request.canonical_reset_generation = saved_record.canonical_reset_generation
                    request.hidden_canonical_media = copy.deepcopy(saved_record.hidden_canonical_media)
                    request.expected_revision = saved_record.revision
                    request.next_attempt_at = now + 2.0
                else:
                    self._pending_sync_saves.pop(key, None)
            else:
                request.expected_revision = saved_record.revision
                request.next_attempt_at = now
            current_key = os.path.normcase(os.path.abspath(self._sync_folder))
            if is_latest and key == current_key and self._sync_identity == request.identity:
                pending_framing = MeetingTreeController._pending_image_framing_state(self)
                self._apply_sync_record(saved_record)
                MeetingTreeController._restore_pending_image_framing(
                    self,
                    pending_framing,
                )
                if not transport_pending and getattr(self, "_unstaged_sync_edits", None):
                    self._unstaged_sync_edits.discard(self._snapshot_storage_key())
                if not transport_pending and getattr(self, "_sync_recovery_bases", None):
                    self._sync_recovery_bases.pop(self._snapshot_storage_key(), None)
                self._save_local_cache()
                if not transport_pending:
                    MeetingTreeController._release_deferred_media_cleanup(
                        self, published_document_id=saved_record.snapshot.document_id,
                    )
            elif key == current_key:
                self._sync_revision = saved_record.revision
        elif isinstance(error, MeetingSyncInactive):
            self._pending_sync_saves.pop(key, None)
            self._request_sync_refresh()
        elif not is_latest:
            request.next_attempt_at = now
        elif isinstance(error, MeetingSyncPending):
            request.next_attempt_at = now + 2.0
            if (
                self._sync_enabled
                and key == os.path.normcase(os.path.abspath(self._sync_folder))
                and self._sync_identity == request.identity
            ):
                MeetingTreeController._mark_sync_transport_pending(self)
        elif isinstance(error, ManifestWriteError):
            elapsed = now - (request.first_attempt_at or now)
            if error.retryable and elapsed < _SYNC_SAVE_RETRY_BUDGET_SECONDS:
                delay = _SYNC_SAVE_RETRY_DELAYS_MS[
                    min(request.retry_index, len(_SYNC_SAVE_RETRY_DELAYS_MS) - 1)
                ]
                request.retry_index += 1
                request.next_attempt_at = now + (delay * random.uniform(0.8, 1.2)) / 1000
                log.warning(
                    "Meeting manifest publish is busy; retry %d in %d ms: %s",
                    request.retry_index,
                    delay,
                    error.path,
                )
            else:
                if self._notify_sync_save_failure(error, request):
                    request.first_attempt_at = None
                    request.retry_index = 0
                    request.next_attempt_at = now
                else:
                    request.first_attempt_at = None
                    request.next_attempt_at = now + 30.0
        else:
            assert error is not None
            if self._notify_sync_save_failure(error, request):
                request.first_attempt_at = None
                request.retry_index = 0
                request.next_attempt_at = now
            else:
                request.first_attempt_at = None
                request.next_attempt_at = now + 30.0

        self._arm_sync_save_timer()
        self.syncStateChanged.emit()

    def _pending_image_framing_state(
        self,
    ) -> dict[str, tuple[tuple, dict[str, Any]]]:
        if not getattr(self, "_image_framing_save_pending", False):
            return {}
        state: dict[str, tuple[tuple, dict[str, Any]]] = {}
        for node in iter_nodes(self._nodes):
            node_id = str(node.get("id") or "")
            framing = node.get("image_framing")
            if node_id and isinstance(framing, dict):
                state[node_id] = (
                    media_identity_signature(node),
                    copy.deepcopy(framing),
                )
        return state

    def _restore_pending_image_framing(
        self,
        state: dict[str, tuple[tuple, dict[str, Any]]],
    ) -> None:
        if not state:
            return
        for node in iter_nodes(self._nodes):
            entry = state.get(str(node.get("id") or ""))
            if entry is None or media_identity_signature(node) != entry[0]:
                continue
            node["image_framing"] = copy.deepcopy(entry[1])

    def _notify_sync_save_failure(
        self,
        error: BaseException,
        request: _PendingSyncSave,
    ) -> bool:
        log.error(
            "Could not save meeting sync manifest",
            exc_info=(type(error), error, error.__traceback__),
        )
        return bool(
            self._warn_sync_failed(
                str(error),
                folder_path=os.fspath(request.folder),
            )
        )

    def _jwpub_image_dir(self) -> str:
        if self._sync_enabled and self._sync_folder:
            return str(cache_dir(Path(self._sync_folder)))
        return os.fspath(self._profile_paths.images_dir)

    def _embedded_media_dir(self) -> str:
        if self._sync_enabled and self._sync_folder:
            return str(cache_dir(Path(self._sync_folder)))
        return os.fspath(self._profile_paths.embedded_dir)

    def _generated_asset_roots(self) -> tuple[str, ...]:
        return tuple(
            root
            for root in (
                os.fspath(self._runtime_paths.cache_dir),
                os.fspath(self._runtime_paths.publication_assets_dir),
                os.fspath(self._profile_paths.images_dir),
                os.fspath(self._profile_paths.embedded_dir),
                os.fspath(self._meeting_thumbnail_store.root),
            )
            if root
        )

    def _manual_media_node(self, path: str, title: str = "") -> Node:
        return create_manual_media_node(path, title)

    def _insert_nodes(
        self,
        list_id: str,
        insert_index: int,
        nodes: list[Node],
        *,
        signal_name: str = "media",
        on_completed: Callable[[list[Node] | None], None] | None = None,
        is_current: Callable[[], bool] | None = None,
        report_duplicates: bool = True,
    ) -> bool:
        if (is_current is not None and not is_current()) or getattr(self, "_folder_mutation_pending", False):
            if on_completed is not None:
                on_completed(None)
            return False
        kind, target_id = self._parse_list_id(list_id)
        target_children = self._children_for_target(kind, target_id)
        if target_children is None:
            if on_completed is not None:
                on_completed(None)
            return False
        nodes, duplicates = _partition_meeting_media_nodes(
            self._media_identity_records(),
            nodes,
        )
        if report_duplicates:
            MeetingTreeController._emit_duplicate_media_nodes(self, duplicates)
        if not nodes:
            if on_completed is not None:
                on_completed([])
            return True
        index = max(0, min(insert_index, len(target_children)))
        if self._sync_enabled and self._sync_folder and nodes:
            return self._queue_nodes_for_sync(
                list_id,
                index,
                nodes,
                signal_name=signal_name,
                on_completed=on_completed,
                is_current=is_current,
                report_duplicates=report_duplicates,
            )
        committed = self._commit_inserted_nodes(
            list_id,
            index,
            nodes,
            signal_name=signal_name,
        )
        if on_completed is not None:
            on_completed(nodes if committed else None)
        return committed

    def _queue_nodes_for_sync(
        self,
        list_id: str,
        insert_index: int,
        nodes: list[Node],
        *,
        signal_name: str,
        on_completed: Callable[[list[Node] | None], None] | None = None,
        is_current: Callable[[], bool] | None = None,
        report_duplicates: bool = True,
    ) -> bool:
        owner_id = self._tree_session.owner_id
        sync_folder = self._sync_folder
        tree_key = self._tree_key
        session_generation = self._tree_session.generation
        document_id = getattr(self, "_sync_snapshot", ReplicaSnapshot()).document_id
        if not owner_id or not sync_folder or not tree_key:
            if on_completed is not None:
                on_completed(None)
            return False
        operation_id = f"meeting-copy:{uuid.uuid4().hex}"
        pending_nodes = clone_nodes(nodes)
        prepared_result: list[_PreparedMeetingNodes] = []
        stage = QCoreApplication.translate("MediaDestinationDialog", "Preparing media")
        self._tree_session.add_pending(
            operation_id,
            pending_nodes,
            target_list_id=list_id,
            insert_index=insert_index,
        )

        def run(report, cancellation):
            report(
                MediaOperationProgress(
                    state=MediaOperationState.COPYING,
                    stage=stage,
                )
            )
            created_files: list[WatchedFolderCopyResult] = []
            prepared, linked_files = self._sync_service.materialize_tree_files(
                pending_nodes,
                Path(sync_folder),
                generated_roots=self._generated_asset_roots(),
                cancellation=cancellation,
                created_files_out=created_files,
            )
            if cancellation.is_set():
                self._sync_service.rollback_materialized_files(Path(sync_folder), created_files)
                raise MediaOperationCancelled("Meeting media copy cancelled")
            value = _PreparedMeetingNodes(
                prepared,
                linked_files,
                tuple(created_files),
            )
            prepared_result.append(value)
            return value

        def commit(value: object) -> None:
            if not isinstance(value, _PreparedMeetingNodes):
                raise TypeError("Meeting media preparation returned an invalid result")
            if (
                self._tree_key != tree_key
                or self._sync_folder != sync_folder
                or self._tree_session.generation != session_generation
                or (is_current is not None and not is_current())
            ):
                discard(value)
                return
            if not self._sync_enabled:
                # Pending media is absent from the accepted tree detach. Keep its
                # shared bytes until this separate local insertion is durable.
                self._queue_detached_meeting_nodes(
                    list_id, insert_index, value.nodes, Path(sync_folder),
                    signal_name=signal_name, on_completed=on_completed, is_current=is_current,
                    report_duplicates=report_duplicates,
                )
                self._tree_session.remove_pending(operation_id)
                return
            if getattr(self, "_sync_snapshot", ReplicaSnapshot()).document_id != document_id:
                self._tree_session.remove_pending(operation_id)
                self._insert_nodes(
                    list_id, insert_index, pending_nodes,
                    signal_name=signal_name, on_completed=on_completed, is_current=is_current,
                    report_duplicates=report_duplicates,
                )
                return
            suppressions = ResourceSuppressions(self._sync_snapshot.entities)
            if any(
                node.get(DISCOVERED) and node.get(RESOURCE)
                and suppressions.blocks(str(node[RESOURCE]), node.get(CONTENT))
                for node in iter_nodes(value.nodes)
            ):
                discard(value)
                return
            accepted_nodes, duplicates = _partition_meeting_media_nodes(
                _media_identity_records_for_nodes(self._nodes),
                value.nodes,
            )
            if report_duplicates:
                MeetingTreeController._emit_duplicate_media_nodes(self, duplicates)
            accepted_node_ids = {
                str(node.get("id") or "")
                for node in iter_nodes(accepted_nodes)
                if node.get("id")
            }
            accepted_linked_files = {
                path: node_id
                for path, node_id in value.linked_files.items()
                if node_id in accepted_node_ids
            }
            if accepted_nodes:
                previous_linked_files = dict(self._linked_folder_files)
                self._linked_folder_files.update(accepted_linked_files)
                if not self._commit_inserted_nodes(
                    list_id,
                    insert_index,
                    accepted_nodes,
                    signal_name=signal_name,
                ):
                    self._linked_folder_files = previous_linked_files
                    raise RuntimeError("Meeting insertion target is no longer available")
            prepared_result.clear()
            self._tree_session.remove_pending(operation_id)
            if on_completed is not None:
                on_completed(accepted_nodes)

        def discard(value: object | None) -> None:
            if value is None and prepared_result:
                value = prepared_result.pop()
            else:
                prepared_result.clear()
            self._tree_session.remove_pending(operation_id)
            if on_completed is not None:
                on_completed(None)
            if not isinstance(value, _PreparedMeetingNodes):
                return
            def rollback() -> None:
                self._sync_service.rollback_materialized_files(Path(sync_folder), value.created_files)

            if not self._media_tree_runtime.snapshots.request(
                f"meeting-copy-rollback:{uuid.uuid4().hex}",
                rollback,
                conflict_key=child_folder_resource_claim(sync_folder),
            ):
                rollback()

        submitted = self._media_tree_runtime.operations.submit(
            MediaOperationSpec(
                operation_id=operation_id,
                scope_id=owner_id,
                operation_type="meeting_media_copy",
                conflict_key=child_folder_resource_claim(sync_folder),
                presentation=MediaOperationPresentation.TREE_LOCAL,
                runner=run,
                commit=commit,
                priority=100,
                initial_stage=stage,
                retryable=on_completed is None,
                failed=(lambda *_args: discard(None)) if on_completed is not None else None,
                discarded=discard,
                cancelled=lambda: discard(None),
            )
        )
        if not submitted:
            if on_completed is not None:
                on_completed(None)
            self._tree_session.remove_pending(operation_id)
        return submitted

    def _queue_detached_meeting_nodes(
        self,
        list_id: str,
        insert_index: int,
        nodes: list[Node],
        folder: Path,
        *,
        signal_name: str,
        on_completed: Callable[[list[Node] | None], None] | None,
        is_current: Callable[[], bool] | None = None,
        report_duplicates: bool = True,
    ) -> bool:
        """Finish a prepared insertion locally when activation disappeared."""
        operation_id = f"meeting-local-copy:{uuid.uuid4().hex}"
        tree_key = self._tree_key
        generation = self._tree_session.generation
        durable_dir = self._durable_detached_dir()
        self._tree_session.add_pending(
            operation_id, nodes, target_list_id=list_id, insert_index=insert_index,
        )

        def run(_report, cancellation):
            return self._sync_service.detach_cache_references(
                nodes, folder, durable_dir, cancellation=cancellation,
            )

        def discard(_value=None):
            self._tree_session.remove_pending(operation_id)
            if on_completed is not None:
                on_completed(None)
            if self._tree_key == tree_key and not self._sync_enabled:
                self._request_sync_refresh()

        def commit(value: object) -> None:
            if not isinstance(value, list):
                raise TypeError("Meeting local insertion returned an invalid result")
            if (
                self._tree_key != tree_key
                or self._tree_session.generation != generation
                or (is_current is not None and not is_current())
            ):
                discard()
                return
            self._tree_session.remove_pending(operation_id)
            if not self._sync_enabled:
                self._detach_pending_persistence.add(tree_key)
            self._insert_nodes(
                list_id, insert_index, value, signal_name=signal_name, on_completed=on_completed,
                is_current=is_current, report_duplicates=report_duplicates,
            )
            if not self._sync_enabled:
                # Duplicate-only and rejected insertions also release the barrier.
                self._save_local_cache()

        submitted = self._media_tree_runtime.operations.submit(
            MediaOperationSpec(
                operation_id=operation_id,
                scope_id=self._tree_session.owner_id,
                operation_type="meeting_local_media_copy",
                conflict_key=child_folder_resource_claim(folder),
                presentation=MediaOperationPresentation.TREE_LOCAL,
                runner=run,
                commit=commit,
                priority=100,
                retryable=on_completed is None,
                failed=(lambda *_args: discard()) if on_completed is not None else None,
                discarded=discard,
                cancelled=discard,
            )
        )
        if not submitted:
            discard()
        return submitted

    def _commit_inserted_nodes(
        self,
        list_id: str,
        insert_index: int,
        nodes: list[Node],
        *,
        signal_name: str,
    ) -> bool:
        kind, target_id = self._parse_list_id(list_id)
        target_children = self._children_for_target(kind, target_id)
        if target_children is None:
            return False
        index = max(0, min(insert_index, len(target_children)))
        previous_children = list(target_children)
        previous_framing_pending = getattr(self, "_image_framing_save_pending", False)
        for offset, node in enumerate(nodes):
            target_children.insert(index + offset, node)
        saved = False
        try:
            # Prepared inserts can be rolled back (and their copied files
            # removed). Stage their intent before considering the edit accepted.
            if getattr(self, "_sync_enabled", False):
                try:
                    saved = self._save(require_staged_sync=True)
                except _SyncRecoveryPending:
                    # Copied bytes must remain available while an uncertain
                    # journal publication is reconciled.
                    saved = True
            else:
                saved = self._save()
        finally:
            if not saved:
                target_children[:] = previous_children
                if previous_framing_pending:
                    self._schedule_image_framing_save()
        if not saved:
            return False
        self._start_media_requests(nodes)
        self._emit_section_counts()
        return saved

    def _children_for_target(self, kind: str, node_id: str) -> list[Node] | None:
        return children_for_tree_target(self._nodes, kind, node_id)

    def _parse_list_id(self, list_id: str) -> tuple[str, str]:
        return parse_tree_list_id(list_id)

    def _find_node(self, node_id: str, nodes: list[Node] | None = None) -> Node | None:
        return find_tree_node(self._nodes, node_id, nodes)

    def _canonical_counterpart(self, node: Node) -> Node | None:
        source_key = str(node.get("meeting_source_key") or "")
        if not node.get("meeting_generated") or not source_key:
            return None
        return next(
            (
                candidate
                for candidate in iter_nodes(getattr(self, "_canonical_nodes", []))
                if candidate.get("meeting_generated")
                and str(candidate.get("meeting_source_key") or "") == source_key
            ),
            None,
        )

    def _replace_node(self, node_id: str, replacement: list[Node]) -> bool:
        return replace_tree_node(self._nodes, node_id, replacement)

    def _save_and_emit_replace(self, node_id: str, replacement: list[Node]) -> None:
        self._save()
        self._emit_section_counts()

    def _emit_section_changed(self, node: Node | None) -> None:
        if not node or node.get("type") not in ("section", "subsection"):
            return
        _emit_controller_state_changed(self)

    def _remember_deleted_sources(self, node: Node, *, include_media: bool) -> None:
        if node.get("meeting_generated"):
            key = node.get("meeting_source_key")
            if key and (include_media or node.get("type") != "media"):
                self._deleted_source_keys.add(str(key))
        for child in node.get("children", []):
            self._remember_deleted_sources(child, include_media=include_media)

    def _badge_for(self, _ref: dict[str, Any], media_type: str) -> str:
        if media_type == "image":
            return QCoreApplication.translate("PlaylistPanel", "Image")
        if media_type == "audio":
            return QCoreApplication.translate("PlaylistPanel", "Audio")
        return QCoreApplication.translate("PlaylistPanel", "Video")

    def _media_type_from_ref(self, ref: dict[str, Any]) -> str:
        mime = str(ref.get("mime_type", "")).lower()
        if "image" in mime:
            return "image"
        if "audio" in mime:
            return "audio"
        return "video"

    @staticmethod
    def _trim_ticks(node: Node, field: str) -> int:
        try:
            return max(
                0,
                int(
                    node.get(field)
                    if node.get(field) is not None
                    else (node.get("media_ref") or {}).get(field, 0)
                ),
            )
        except (TypeError, ValueError):
            return 0

    def _duration_ticks(self, node: Node | None) -> int:
        if not node:
            return 0
        try:
            return int(
                node.get("base_duration_ticks")
                or (node.get("media_ref") or {}).get("base_duration_ticks")
                or 0
            )
        except (TypeError, ValueError):
            return 0

    def _thumbnail_local_path(
        self,
        node: Node | None,
        item_id: str = "",
        source: str = "",
    ) -> str:
        item_id = item_id or str((node or {}).get("id", ""))
        source_key = self._thumbnail_provenance(node, source)
        storage_id = self._thumbnail_storage_id(node, item_id, source_key)
        stored = str((node or {}).get("thumbnail_local_path") or "")
        stored_source_key = str((node or {}).get("thumbnail_source_key") or "")
        if not storage_id:
            return stored
        if stored and (
            stored_source_key == thumbnail_source_fingerprint(source_key)
            and Path(stored).name == self._meeting_thumbnail_store.path(storage_id).name
        ):
            return stored
        return os.fspath(self._meeting_thumbnail_store.path(storage_id))

    def _thumbnail_storage_id(
        self,
        node: Node | None,
        item_id: str = "",
        source: str = "",
    ) -> str:
        item_id = item_id or str((node or {}).get("id", ""))
        base_id = (
            meeting_thumb_storage_id(self._tree_key, item_id)
            if item_id and (node or {}).get("meeting_generated")
            else item_id
        )
        return thumbnail_storage_id(base_id, source or self._thumbnail_provenance(node))

    def _thumbnail_provenance(self, node: Node | None, source: str = "") -> str:
        return str((node or {}).get("thumbnail_url") or source or self._url_for_node(node))

    def _save_thumbnail_for_node(
        self,
        node: Node,
        pixmap: QPixmap,
        source_signature: str,
    ) -> str:
        item_id = str(node.get("id", ""))
        if not item_id or pixmap is None or pixmap.isNull():
            return ""
        source_key = self._thumbnail_provenance(node)
        storage_id = self._thumbnail_storage_id(node, item_id, source_key)
        path = self._meeting_thumbnail_store.path(storage_id)
        node["thumbnail_cache_key"] = path.name
        node["thumbnail_local_path"] = os.fspath(path)
        node["thumbnail_source_key"] = thumbnail_source_fingerprint(source_key)
        self._media_tree_runtime.thumbnails.save_image(
            owner_id=self._tree_session.owner_id,
            node_id=item_id,
            storage_id=storage_id,
            store=self._meeting_thumbnail_store,
            image=pixmap.toImage(),
            source_signature=source_signature,
        )
        return os.fspath(path)

    @staticmethod
    def _bounded_thumbnail(pixmap: QPixmap) -> QPixmap:
        if pixmap.width() <= 400 and pixmap.height() <= 225:
            return pixmap
        return pixmap.scaled(
            400,
            225,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )

    def _url_for_node_id(self, node_id: str) -> str:
        node = self._find_node(node_id)
        return self._url_for_node(node) if node else ""

    def _url_for_node(self, node: Node | None) -> str:
        if not node:
            return ""
        item_id = node.get("id", "")
        if item_id in self._resolved_urls:
            return self._resolved_urls[item_id]
        if node.get("resolved_url"):
            return str(node.get("resolved_url"))
        ref = node.get("media_ref") or {}
        return str(ref.get("file_path") or "")

    def _start_media_requests(
        self,
        nodes: list[Node] | None = None,
        *,
        resolve_jw_metadata: bool = True,
    ) -> None:
        media_nodes = [
            node
            for node in iter_nodes(self._nodes if nodes is None else nodes)
            if node.get("type") == "media"
        ]
        probe_ids: set[str] = set()
        for node in media_nodes:
            source = self._url_for_node(node)
            if source:
                item_id = str(node.get("id") or "")
                if item_id:
                    probe_ids.add(item_id)
            if (
                resolve_jw_metadata
                and node.get("meeting_generated")
                and MeetingTreeController._node_needs_jw_metadata(
                    self,
                    node,
                    source=source,
                )
            ):
                self._request_jw_resolution(
                    node,
                    allow_generated=bool(node.get("meeting_generated")),
                )
        self._tree_session.request_nodes(probe_ids)

    def _node_needs_jw_metadata(self, node: Node, *, source: str = "") -> bool:
        if node.get("type") != "media":
            return False
        ref = node.get("media_ref") or {}
        if not isinstance(ref, dict) or not (ref.get("key_symbol") or ref.get("meps_doc_id")):
            return False
        media_type = str(node.get("media_type") or "").lower()
        if not media_type:
            mime_type = str(ref.get("mime_type") or "").lower()
            if mime_type.startswith("image/"):
                media_type = "image"
            elif mime_type.startswith("audio/"):
                media_type = "audio"
            else:
                media_type = "video"
        if media_type not in {"audio", "video"}:
            return False
        try:
            duration_ticks = int(
                node.get("base_duration_ticks") or ref.get("base_duration_ticks") or 0
            )
        except (TypeError, ValueError, OverflowError):
            duration_ticks = 0
        needs_duration = media_type in {"audio", "video"} and duration_ticks <= 0
        needs_thumbnail = not (node.get("thumbnail_url") or node.get("thumbnail_local_path"))
        return bool(
            not (source or node.get("resolved_url") or ref.get("file_path"))
            or node.get("auto_title")
            or needs_duration
            or needs_thumbnail
        )

    def _resolve_unresolved_canonical_media(self, nodes: list[Node]) -> None:
        resolve_to_node_id = getattr(self, "_resolve_to_node_id", None)
        service = getattr(self, "_svc", None)
        resolve = getattr(service, "resolve_media_async", None)
        if resolve_to_node_id is None or not callable(resolve):
            return
        active_node_ids = set(resolve_to_node_id.values())
        for node in iter_nodes(nodes):
            item_id = str(node.get("id") or "")
            ref = node.get("media_ref") or {}
            has_jw_identity = bool(ref.get("key_symbol") or ref.get("meps_doc_id"))
            url = self._url_for_node(node)
            has_usable_url = bool(url)
            if (
                node.get("type") != "media"
                or not node.get("meeting_generated")
                or not item_id
                or item_id in active_node_ids
                or not has_jw_identity
                or (
                    has_usable_url and not MeetingTreeController._node_needs_jw_metadata(self, node)
                )
            ):
                continue
            active_node_ids.add(item_id)
            self._request_jw_resolution(node, allow_generated=True)

    @Slot(str, str)
    def _on_presentation_state_changed(self, owner_id: str, item_id: str) -> None:
        if owner_id != self._tree_session.owner_id:
            return
        node = self._find_node(item_id)
        if node is None or node.get("type") != "media":
            return
        state = self._media_tree_runtime.registry.state(owner_id, item_id)
        if state.availability in {
            MediaAvailability.UNKNOWN,
            MediaAvailability.CHECKING,
            MediaAvailability.TEMPORARILY_UNAVAILABLE,
        }:
            return
        if state.availability == MediaAvailability.MISSING:
            self._request_canonical_media_recovery(node)
            self._request_jw_resolution(
                node,
                allow_generated=bool(node.get("meeting_generated")),
            )
            return
        recovery_requests = getattr(self, "_canonical_media_recovery_requests", None)
        if isinstance(recovery_requests, set):
            recovery_requests.discard(self._canonical_media_recovery_key(node)[0])
        ref = node.get("media_ref") or {}
        media_type = node.get("media_type") or self._media_type_from_ref(ref)
        if media_type == "image":
            return
        has_duration = self._duration_ticks(node) > 0
        thumbnail_url = str(node.get("thumbnail_url") or "")
        metadata_source = state.local_path or str(
            node.get("resolved_url") or ref.get("file_path") or ""
        )
        needs_media_probe = not has_duration or (not state.thumbnail_source and not thumbnail_url)
        if metadata_source and needs_media_probe:
            self._queue_info(
                item_id,
                metadata_source,
                media_type,
                purpose="metadata",
                source_signature=state.source_signature,
            )
            if not state.thumbnail_source and thumbnail_url:
                self._queue_info(
                    item_id,
                    thumbnail_url,
                    "image",
                    purpose="thumb",
                    source_signature=thumbnail_source_fingerprint(thumbnail_url),
                )
            return
        if not state.thumbnail_source:
            thumbnail_url = str(node.get("thumbnail_url") or "")
            if thumbnail_url:
                self._queue_info(
                    item_id,
                    thumbnail_url,
                    "image",
                    purpose="thumb",
                    source_signature=thumbnail_source_fingerprint(thumbnail_url),
                )

    def _request_canonical_media_recovery(self, node: Node) -> None:
        """Ask the meeting coordinator to rebuild missing official local media."""

        if self._sync_enabled or not self._tree_key:
            return
        canonical = self._canonical_counterpart(node)
        if canonical is None or canonical.get("type") != "media":
            return
        request_key = self._canonical_media_recovery_key(node)
        recovery_scope, source = request_key
        if recovery_scope in self._canonical_media_recovery_requests:
            return
        self._canonical_media_recovery_requests.add(recovery_scope)
        log.info(
            "Canonical meeting media missing; requesting recovery tree=%s source=%s",
            self._tree_key,
            source or recovery_scope,
        )
        self.canonicalMediaRecoveryRequested.emit(
            self._tree_key,
            source,
        )

    def _canonical_media_recovery_key(self, node: Node) -> tuple[str, str]:
        source = self._url_for_node(node)
        ref = node.get("media_ref") or {}
        publication = ref.get("publication_source") or {}
        if publication:
            return (
                ":".join(str(publication.get(field) or "") for field in (
                    "pub", "language", "issue", "checksum",
                )),
                source,
            )
        source_key = str(node.get("meeting_source_key") or node.get("id") or "")
        if source and not source.startswith(NON_FILE_URL_PREFIXES):
            for parent in Path(source).parents:
                if parent.name.startswith("x_"):
                    return os.path.normcase(os.path.abspath(parent)), source
        return source or source_key, source

    def _request_jw_resolution(
        self,
        node: Node,
        *,
        allow_generated: bool = False,
    ) -> None:
        item_id = str(node.get("id") or "")
        ref = node.get("media_ref") or {}
        if (
            not item_id
            or (node.get("meeting_generated") and not allow_generated)
            or not (ref.get("key_symbol") or ref.get("meps_doc_id"))
            or item_id in self._resolve_to_node_id.values()
        ):
            return
        request_id = f"meetingtree:{item_id}:{uuid.uuid4().hex}"
        self._resolve_to_node_id[request_id] = item_id
        identity_map = getattr(self, "_resolve_to_identity", None)
        if isinstance(identity_map, dict):
            identity_map[request_id] = media_identity_signature(node)
        self._svc.resolve_media_async(request_id, meeting_media_from_ref(ref))

    def _queue_info(
        self,
        item_id: str,
        url: str,
        media_type: str,
        *,
        purpose: str = "metadata",
        source_signature: str = "",
    ) -> None:
        source_identity = self._media_info_source_identity(url)
        request_key = (item_id, purpose, source_identity, source_signature)
        if request_key in self._active_info_requests:
            return
        for token, active_key in tuple(self._info_request_by_token.items()):
            if active_key[:2] != request_key[:2]:
                continue
            self._info_queue.invalidate(token)
            self._info_request_by_token.pop(token, None)
            self._active_info_requests.discard(active_key)
        token = self._next_token
        self._next_token += 1
        self._info_request_by_token[token] = request_key
        self._active_info_requests.add(request_key)
        self._info_queue.request(
            token,
            url,
            media_type,
            require_duration=(purpose == "metadata" and media_type in {"audio", "video"}),
            restart_on_source_change=False,
        )

    def _cancel_media_info_requests_for_item(self, item_id: str) -> None:
        """Stop queued, active, and retrying media work for a removed node."""

        for token, request_key in tuple(self._info_request_by_token.items()):
            if request_key[0] != item_id:
                continue
            self._info_queue.invalidate(token)
            self._info_request_by_token.pop(token, None)
            self._active_info_requests.discard(request_key)

    @staticmethod
    def _media_info_source_identity(url: str) -> str:
        if MediaCacheManager.is_remote(url):
            return url
        return os.path.normcase(os.path.abspath(url))

    def _media_info_request_is_current(
        self,
        node: Node,
        purpose: str,
        source_identity: str,
        source_signature: str,
    ) -> bool:
        if purpose == "thumb":
            current_source = str(node.get("thumbnail_url") or "")
        else:
            current_source = self._url_for_node(node)
            if MediaCacheManager.is_remote(current_source) and not MediaCacheManager.is_remote(
                source_identity
            ):
                item_id = str(node.get("id") or "")
                current_source = self._media_tree_runtime.registry.state(
                    self._tree_session.owner_id,
                    item_id,
                ).local_path
        if not current_source or (
            self._media_info_source_identity(current_source) != source_identity
        ):
            return False
        if purpose != "metadata" or not source_signature:
            return True
        item_id = str(node.get("id") or "")
        return (
            self._media_tree_runtime.registry.state(
                self._tree_session.owner_id,
                item_id,
            ).source_signature
            == source_signature
        )

    @Slot(str, object)
    def _on_media_resolved(self, request_id: str, raw_result: object):
        item_id = self._resolve_to_node_id.pop(request_id, "")
        identity_map = getattr(self, "_resolve_to_identity", None)
        expected_identity = (
            identity_map.pop(request_id, None) if isinstance(identity_map, dict) else None
        )
        if not item_id:
            return
        node = self._find_node(item_id)
        if not node:
            return
        if expected_identity is not None and media_identity_signature(node) != expected_identity:
            return
        result = dict(raw_result) if isinstance(raw_result, dict) else {}
        url = str(result.get("url") or "")
        title = str(result.get("title") or "")
        thumb_url = str(result.get("thumbnail") or "")
        try:
            duration_ticks = max(0, int(result.get("duration_ticks") or 0))
        except (TypeError, ValueError, OverflowError):
            duration_ticks = 0
        if url:
            node["resolved_url"] = url
            self._resolved_urls[item_id] = url
            if title and self._should_accept_resolved_title(node):
                node["title"] = title
                node["auto_title"] = False
                node.setdefault("media_ref", {})["label"] = title
        if thumb_url:
            if node.get("thumbnail_url") and node.get("thumbnail_url") != thumb_url:
                node.pop("thumbnail_local_path", None)
                node.pop("thumbnail_cache_key", None)
            node["thumbnail_url"] = thumb_url
            node["thumbnail_binding"] = "jw_artwork"
        if duration_ticks > 0:
            node["base_duration_ticks"] = duration_ticks
        self._save()
        self._emit_media_changed(item_id)
        self._emit_cloud_for_node(item_id)
        self._start_media_requests([node], resolve_jw_metadata=False)

    @Slot(int, object, str)
    def _on_info_ready(self, token: int, pixmap: QPixmap, title: str):
        request_key = self._info_request_by_token.pop(token, None)
        self._info_queue.invalidate(token)
        if request_key is None:
            return
        self._active_info_requests.discard(request_key)
        item_id, purpose, source_identity, source_signature = request_key
        if not item_id:
            return
        node = self._find_node(item_id)
        if not node or not self._media_info_request_is_current(
            node,
            purpose,
            source_identity,
            source_signature,
        ):
            return
        patch: dict[str, Any] = {}
        use_pixmap = bool(
            pixmap and not pixmap.isNull() and (purpose == "thumb" or not node.get("thumbnail_url"))
        )
        if use_pixmap:
            thumbnail = self._bounded_thumbnail(pixmap)
            self._thumb_cache[item_id] = thumbnail
            node["thumbnail_binding"] = "jw_artwork" if purpose == "thumb" else "media_frame"
            if path := self._save_thumbnail_for_node(
                node,
                thumbnail,
                source_signature,
            ):
                patch["thumbnail_local_path"] = path
                patch["thumbnail_cache_key"] = str(node.get("thumbnail_cache_key") or "")
                self._thumb_versions[item_id] = self._thumb_versions.get(item_id, 0) + 1
        if (
            title
            and self._should_accept_resolved_title(node)
            and str(node.get("title") or "") != title
        ):
            node["title"] = title
            node["auto_title"] = False
            node.setdefault("media_ref", {})["label"] = title
            patch.update(
                {
                    "title": title,
                    "auto_title": False,
                    "media_ref_label": title,
                }
            )
        if patch:
            self._queue_derived_media_patch(node, patch)
            self._emit_media_changed(item_id)

    @Slot(int, object)
    def _on_info_failed(self, token: int, failure: object) -> None:
        request_key = self._info_request_by_token.pop(token, None)
        if request_key is not None:
            self._active_info_requests.discard(request_key)
            if getattr(failure, "code", "") == "source-changed":
                self._tree_session.request_nodes({request_key[0]})

    def _should_accept_resolved_title(self, node: Node) -> bool:
        return should_accept_resolved_media_title(
            node,
            placeholder_titles=(QCoreApplication.translate("_MediaRow", "Media"),),
        )

    @Slot(int, int)
    def _on_duration_ready(self, token: int, duration_ms: int):
        request_key = self._info_request_by_token.get(token)
        item_id = request_key[0] if request_key is not None else ""
        if not item_id or duration_ms <= 0:
            return
        node = self._find_node(item_id)
        if (
            not node
            or request_key is None
            or not self._media_info_request_is_current(
                node,
                request_key[1],
                request_key[2],
                request_key[3],
            )
        ):
            return
        ticks = int(duration_ms) * 10_000
        if self._duration_ticks(node) > 0:
            return
        node["base_duration_ticks"] = ticks
        self._queue_derived_media_patch(node, {"base_duration_ticks": ticks})
        self._emit_media_changed(item_id)

    def _queue_derived_media_patch(
        self,
        node: Node,
        patch: dict[str, Any],
    ) -> None:
        item_id = str(node.get("id") or "")
        if not item_id or not patch:
            return
        identity = media_identity_signature(node)
        current = self._derived_media_patches.get(item_id)
        merged = dict(current[1]) if current and current[0] == identity else {}
        merged.update(patch)
        self._derived_media_patches[item_id] = (identity, merged)
        self._derived_media_save_timer.start()

    def _flush_derived_media_patches(self) -> bool:
        timer = getattr(self, "_derived_media_save_timer", None)
        if timer is not None:
            timer.stop()
        pending = getattr(self, "_derived_media_patches", None)
        if not getattr(self, "_tree_key", "") or not pending:
            return True
        patches = pending
        self._derived_media_patches = {}
        if self._save():
            return True
        for item_id, entry in patches.items():
            current = self._derived_media_patches.get(item_id)
            if current is None or current[0] != entry[0]:
                self._derived_media_patches[item_id] = entry
                continue
            merged = dict(entry[1])
            merged.update(current[1])
            self._derived_media_patches[item_id] = (entry[0], merged)
        if timer is not None:
            timer.start()
        return False

    @Slot(str)
    def _on_cache_changed(self, url: str):
        self._cloud_progress_by_url.pop(url, None)
        self._tree_session.request_source(url)

    @Slot(str)
    def _on_cache_removed(self, path: str):
        from ...core.media.download_storage import cached_path_for

        removed = os.path.normcase(os.path.abspath(path))
        for node in iter_nodes(self._nodes):
            if node.get("type") != "media":
                continue
            url = self._url_for_node(node)
            if url and not MediaCacheManager.is_remote(url):
                if os.path.normcase(os.path.abspath(url)) == removed:
                    self._tree_session.request_source(url)
                continue
            if not MediaCacheManager.is_remote(url):
                continue
            cached_path = cached_path_for(
                url,
                self._media_cache_manager.media_cache_dir,
            )
            if os.path.normcase(os.path.abspath(cached_path)) == removed:
                self._tree_session.request_source(url)

    @Slot(str, int, int)
    def _on_prefetch_progress(self, url: str, downloaded: int, total: int):
        if total > 0:
            self._cloud_progress_by_url[url] = downloaded / total
        self._tree_session.patch_source_progress(url, downloaded, total)

    @Slot(str, str)
    def _on_prefetch_error(self, url: str, _message: str):
        self._cloud_progress_by_url.pop(url, None)
        self._tree_session.request_source(url)

    def _emit_media_changed(self, item_id: str) -> None:
        node = self._find_node(item_id)
        if not node:
            return
        state_patch: dict[str, object] = {
            "duration_ticks": self._duration_ticks(node),
        }
        pixmap = self._thumb_cache.get(item_id)
        if pixmap is not None and not pixmap.isNull():
            state_patch["thumbnail_source"] = f"image://playlistthumbs/{item_id}"
        if self._tree_session.owner_id:
            self._media_tree_runtime.registry.patch(
                self._tree_session.owner_id,
                item_id,
                **state_patch,
            )
        _emit_controller_state_changed(self)

    def _emit_cloud_for_url(self, url: str) -> None:
        if not url:
            return
        for node in iter_nodes(self._nodes):
            if node.get("type") == "media" and self._url_for_node(node) == url:
                self._emit_cloud_for_node(str(node.get("id", "")))

    def _emit_cloud_for_node(self, item_id: str) -> None:
        node = self._find_node(item_id)
        if not node:
            return
        self._tree_session.request_source(self._url_for_node(node))

    def _emit_section_counts(self) -> None:
        _emit_controller_state_changed(self)
        self.chromeChanged.emit()
