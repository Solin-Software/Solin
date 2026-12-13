"""Profile-scoped meeting media destinations and their shared tree state."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Protocol

from PySide6.QtCore import QObject, QTimer, Signal, SignalInstance, Slot

from solin.core.foundation.exception_logging import log_ignored_exception
from solin.core.ingest.watched_folder import WatchedFolderWatcher
from solin.core.jw.language_context import JWMediaLanguageContext
from solin.core.media.destination_flow import (
    MeetingDestinationAvailability,
    MeetingInsertCompletion,
)
from solin.core.media.destinations import MediaDestinationOutcome, MeetingDestinationTarget
from solin.core.media.insertion import MediaInsertResult

from .catalog_placement import MeetingCatalogPlaylistRef
from .content_policy import MeetingRequestOrigin
from .meeting_weeks import is_selectable_meeting_week, selectable_meeting_weeks
from .preparation import (
    MeetingPreparationKey,
    MeetingPreparationPhase,
    MeetingPreparationRequest,
    MeetingPreparationService,
)
from .publications import JwpubService
from .tree_store import MeetingTreeSnapshot, parse_meeting_tree_key


_PUBLICATIONS = ("mwb", "wt")


class MeetingDestinationController(Protocol):
    @property
    def storageSaved(self) -> SignalInstance: ...
    @property
    def storageSaveFailed(self) -> SignalInstance: ...
    @property
    def canonicalMediaRecoveryRequested(self) -> SignalInstance: ...

    def placement_playlist_ref(self) -> MeetingCatalogPlaylistRef: ...
    def load_saved_tree(
        self, snapshot: MeetingTreeSnapshot, *, start_media_requests: bool = True,
    ) -> MeetingTreeSnapshot | None: ...
    def add_external_media_items(
        self, items: list[dict[str, Any]], *, list_id: str, insert_index: int,
        is_current: Callable[[], bool], completed: Callable[[MediaInsertResult], None],
    ) -> None: ...
    def import_publications(
        self, paths: list[str], *, is_current: Callable[[], bool],
    ) -> MediaDestinationOutcome | None: ...
    def set_sync_root(self, path: str, /) -> None: ...
    def has_pending_snapshot_write(self) -> bool: ...
    def queue_pending_edits(self) -> bool: ...
    def setParent(self, parent: QObject, /) -> None: ...
    def cleanup(self, *, flush: bool = False) -> None: ...
    def deleteLater(self) -> None: ...


class MeetingDestinationSession:
    """A single route's permission to use one bound meeting tree."""

    def __init__(
        self,
        controller: MeetingDestinationController,
        *,
        is_current: Callable[[], bool],
        release: Callable[[MeetingDestinationSession], None],
    ) -> None:
        self._controller = controller
        self._is_current = is_current
        self._release = release
        self._closed = False
        self._closed_callbacks: set[Callable[[], None]] = set()

    @property
    def is_closed(self) -> bool:
        if not self._closed and not self._is_current():
            self.close()
        return self._closed

    def placement_ref(self) -> MeetingCatalogPlaylistRef:
        if self.is_closed:
            return {"items": [], "sections": []}
        return self._controller.placement_playlist_ref()

    def watch_closed(self, callback: Callable[[], None], /) -> Callable[[], None]:
        if not self._closed:
            self._closed_callbacks.add(callback)
        return lambda: self._closed_callbacks.discard(callback)

    def add_items(
        self, items: list[dict[str, Any]], target: MeetingDestinationTarget,
        completed: MeetingInsertCompletion, /,
    ) -> None:
        if self.is_closed:
            completed(None)
            return

        settled = False

        def inserted(result: MediaInsertResult) -> None:
            nonlocal settled
            if not settled:
                settled = True
                # A write that settled after retirement still owns its source
                # files. An operation rejected by the guard owns nothing.
                has_receipt = bool(result.confirmed_item_indices or result.retained_items)
                completed(None if self.is_closed and not has_receipt else result)

        self._controller.add_external_media_items(
            items,
            list_id=target.list_id,
            insert_index=target.insert_index,
            is_current=lambda: not self.is_closed,
            completed=inserted,
        )

    def import_publications(self, paths: list[str], /) -> MediaDestinationOutcome | None:
        if not paths or self.is_closed:
            return None
        return self._controller.import_publications(paths, is_current=lambda: not self.is_closed)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        callbacks = tuple(self._closed_callbacks)
        self._closed_callbacks.clear()
        self._release(self)
        for callback in callbacks:
            callback()


@dataclass(frozen=True, slots=True)
class _MeetingIdentity:
    week: MeetingPreparationKey
    pub_type: str

    @classmethod
    def from_snapshot(cls, snapshot: MeetingTreeSnapshot) -> _MeetingIdentity:
        return cls(
            MeetingPreparationKey(snapshot.monday, snapshot.language, snapshot.is_sign_language),
            snapshot.pub_type,
        )


@dataclass(slots=True)
class _MeetingTree[Controller: MeetingDestinationController]:
    controller: Controller
    snapshot: MeetingTreeSnapshot
    detail_open: bool
    sessions: set[MeetingDestinationSession] = field(default_factory=set)
    preparing_snapshot: MeetingTreeSnapshot | None = None


class MeetingDestinationService[Controller: MeetingDestinationController](QObject):
    """Own destination sessions and share each weekly tree with its editor."""

    targets_changed = Signal(str)
    snapshots_changed = Signal(object)
    snapshot_applied = Signal(object)
    save_failed = Signal(str, str)
    context_changed = Signal()
    linked_folder_root_changed = Signal(str)
    linked_folder_changed = Signal()

    def __init__(
        self,
        preparation: MeetingPreparationService,
        publications: JwpubService,
        *,
        create_controller: Callable[[str, JWMediaLanguageContext, QObject], Controller],
        language_context: Callable[[], JWMediaLanguageContext],
        auto_download: Callable[[], bool],
        watched_folder: str,
        watched_folder_watcher_factory: Callable[[QObject], WatchedFolderWatcher] = WatchedFolderWatcher,
        today: Callable[[], date] = date.today,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.preparation = preparation
        self._publications = publications
        self._create_controller = create_controller
        self._language_context = language_context
        self._auto_download = auto_download
        self._watched_folder = watched_folder
        self._today = today
        self._context = language_context()
        self._snapshots: dict[MeetingPreparationKey, dict[str, MeetingTreeSnapshot]] = {}
        self._snapshot_generation = 0
        self._trees: dict[_MeetingIdentity, _MeetingTree[Controller]] = {}
        self._closing = False
        self._publications.set_lang(self._context.api_code)
        self._publications.set_sign_language(self._context.is_sign_language)

        preparation.reconciliation_ready.connect(self._queue_edits_for_reconciliation)
        preparation.tree_changed.connect(self._on_tree_changed)
        preparation.state_changed.connect(self._on_preparation_status)
        preparation.error.connect(self._on_preparation_status)
        self._expiry_timer = QTimer(self)
        self._expiry_timer.setInterval(6 * 60 * 60 * 1000)
        self._expiry_timer.timeout.connect(self.retire_expired_sessions)
        self._expiry_timer.start()
        self._folder_refresh = QTimer(self)
        self._folder_refresh.setSingleShot(True)
        self._folder_refresh.setInterval(600)
        self._folder_refresh.timeout.connect(self._refresh_linked_folder)
        self._folder_watcher = watched_folder_watcher_factory(self)
        self._folder_watcher.changed.connect(self._schedule_folder_refresh)
        self._folder_watcher.subfolder_changed.connect(self._schedule_folder_refresh)
        self._folder_watcher.set_root(watched_folder)

    @property
    def media_context(self) -> JWMediaLanguageContext:
        return self._context

    @property
    def watched_folder(self) -> str:
        return self._watched_folder

    def week_key(self, monday: date) -> MeetingPreparationKey:
        return MeetingPreparationKey.from_context(monday, self._context)

    @property
    def snapshot_generation(self) -> int:
        return self._snapshot_generation

    def read_snapshots(self, key: MeetingPreparationKey) -> dict[str, MeetingTreeSnapshot]:
        """Read persisted data in a worker for the page's asynchronous startup."""
        return self.preparation.snapshots(key)

    def accept_initial_snapshots(
        self,
        key: MeetingPreparationKey,
        generation: int,
        snapshots: dict[str, MeetingTreeSnapshot],
    ) -> None:
        if not self._closing and generation == self._snapshot_generation:
            self._snapshots.setdefault(key, snapshots)

    def saved_snapshots(
        self, monday: date, *, refresh: bool = False,
    ) -> dict[str, MeetingTreeSnapshot]:
        key = self.week_key(monday)
        if refresh or key not in self._snapshots:
            self._snapshots[key] = self.read_snapshots(key)
        return self._snapshots[key]

    def _invalidate_snapshots(self, key: MeetingPreparationKey) -> None:
        self._snapshot_generation += 1
        self._snapshots.pop(key, None)

    def refresh_week_content(self, monday: date) -> None:
        if self._closing:
            return
        key = self.week_key(monday)
        self.preparation.maintain_prepared(key)
        if self._auto_download():
            self.preparation.ensure_week(MeetingPreparationRequest(
                key=key, origin=MeetingRequestOrigin.AUTOMATIC,
            ))

    def request_assets_collection(self) -> None:
        self._publications.content_settled.emit()

    def request_destination_week(self, monday: date, /, *, force: bool = False) -> None:
        if not self._week_available(monday):
            return
        self.saved_snapshots(monday, refresh=True)
        self.targets_changed.emit(monday.isoformat())
        if force:
            self.preparation.ensure_week(MeetingPreparationRequest(
                key=self.week_key(monday), force_refresh=True, origin=MeetingRequestOrigin.MANUAL,
            ))
        else:
            self.refresh_week_content(monday)

    def prepare_destination_meeting(
        self, monday: date, pub_type: str, /, *, force: bool = False,
    ) -> None:
        if pub_type in _PUBLICATIONS and self._week_available(monday):
            self.preparation.prepare_meeting(self.week_key(monday), pub_type, force=force)

    def destination_targets(self, monday: date, /) -> list[MeetingDestinationAvailability]:
        if not self._week_available(monday):
            return []
        key = self.week_key(monday)
        week = self.preparation.week_data(key)
        subtitles = {
            "mwb": (week.mwb_date_label or week.mwb_week_title) if week else "",
            "wt": week.wt_study_title if week else "",
        }
        snapshots = self.saved_snapshots(monday)
        return [
            self._availability(key, pub_type, subtitles[pub_type], snapshots.get(pub_type))
            for pub_type in _PUBLICATIONS
        ]

    def _availability(
        self,
        key: MeetingPreparationKey,
        pub_type: str,
        subtitle: str,
        snapshot: MeetingTreeSnapshot | None,
    ) -> MeetingDestinationAvailability:
        if snapshot is not None:
            return MeetingDestinationAvailability(pub_type, snapshot.overview.title or subtitle, "ready")
        state = self.preparation.state(key, pub_type)
        if state.source_status == "empty":
            status = "unavailable"
        elif state.error:
            status = "error"
        elif state.phase == MeetingPreparationPhase.IDLE:
            status = "download"
        else:
            status = "loading"
        return MeetingDestinationAvailability(pub_type, subtitle, status)

    def open_destination_session(
        self, monday: date, pub_type: str, /,
    ) -> MeetingDestinationSession | None:
        if not self._week_available(monday) or pub_type not in _PUBLICATIONS:
            return None
        identity = _MeetingIdentity(self.week_key(monday), pub_type)
        tree = self._trees.get(identity)
        if tree is None and (snapshot := self.saved_snapshots(monday).get(pub_type)) is not None:
            tree = self._load_tree(identity, snapshot, owner=self)
        if tree is None:
            return None

        def release(session: MeetingDestinationSession) -> None:
            tree.sessions.discard(session)
            self._schedule_idle_release(identity, tree)

        session = MeetingDestinationSession(
            tree.controller,
            is_current=lambda: self._tree_available(identity),
            release=release,
        )
        tree.sessions.add(session)
        return session

    def attach_detail(
        self, snapshot: MeetingTreeSnapshot, owner: QObject,
    ) -> tuple[Controller, MeetingTreeSnapshot] | None:
        identity = _MeetingIdentity.from_snapshot(snapshot)
        if not self._week_available(snapshot.monday) or identity.week != self.week_key(snapshot.monday):
            return None
        tree = self._trees.get(identity)
        if tree is None:
            tree = self._load_tree(identity, snapshot, owner=owner)
        elif not tree.detail_open:
            tree.controller.setParent(owner)
            tree.detail_open = True
        else:
            return None
        return (tree.controller, tree.snapshot) if tree is not None else None

    def detach_detail(self, snapshot: MeetingTreeSnapshot) -> None:
        identity = _MeetingIdentity.from_snapshot(snapshot)
        tree = self._trees.get(identity)
        if tree is None or not tree.detail_open:
            return
        tree.detail_open = False
        tree.controller.setParent(self)
        try:
            tree.controller.queue_pending_edits()
        finally:
            self._schedule_idle_release(identity, tree)

    def _load_tree(
        self, identity: _MeetingIdentity, snapshot: MeetingTreeSnapshot, *, owner: QObject,
    ) -> _MeetingTree[Controller] | None:
        controller = self._create_controller(identity.pub_type, self._context, owner)
        succeeded = False
        try:
            controller.storageSaved.connect(self._on_storage_saved)
            controller.storageSaveFailed.connect(self._on_storage_save_failed)
            controller.canonicalMediaRecoveryRequested.connect(self._on_canonical_media_recovery_requested)
            controller.set_sync_root(self._watched_folder)
            detail_open = owner is not self
            loaded = controller.load_saved_tree(snapshot, start_media_requests=not detail_open)
            if loaded is None:
                return None
            tree = _MeetingTree(controller, loaded, detail_open)
            self._trees[identity] = tree
            succeeded = True
            return tree
        finally:
            if not succeeded:
                self._dispose_controller(controller)

    def _week_available(self, monday: date) -> bool:
        return not self._closing and is_selectable_meeting_week(monday, today=self._today())

    def _tree_available(self, identity: _MeetingIdentity) -> bool:
        return (
            self._week_available(identity.week.monday)
            and identity.week == self.week_key(identity.week.monday)
        )

    def _schedule_idle_release(self, identity: _MeetingIdentity, tree: _MeetingTree[Controller]) -> None:
        if not tree.detail_open and not tree.sessions:
            # Controller callbacks can still be settling their pending tree operation.
            QTimer.singleShot(0, self, lambda: self._release_if_idle(identity, tree))

    def _release_if_idle(self, identity: _MeetingIdentity, tree: _MeetingTree[Controller]) -> None:
        if (
            self._trees.get(identity) is tree and not tree.detail_open and not tree.sessions
            and not tree.controller.has_pending_snapshot_write()
        ):
            del self._trees[identity]
            self._dispose_controller(tree.controller)

    def _dispose_controller(self, controller: MeetingDestinationController) -> None:
        try:
            controller.storageSaved.disconnect(self._on_storage_saved)
            controller.storageSaveFailed.disconnect(self._on_storage_save_failed)
            controller.canonicalMediaRecoveryRequested.disconnect(self._on_canonical_media_recovery_requested)
            controller.cleanup(flush=self._closing)
        finally:
            controller.deleteLater()

    @Slot(str, str)
    def _on_storage_save_failed(self, tree_key: str, message: str) -> None:
        if not self._closing:
            self.save_failed.emit(tree_key, message)

    @Slot(str)
    def _on_storage_saved(self, tree_key: str) -> None:
        key = parse_meeting_tree_key(tree_key)
        if key is None or self._closing:
            return
        week = MeetingPreparationKey(key.monday, key.language, key.is_sign_language)
        self._invalidate_snapshots(week)
        identity = _MeetingIdentity(week, key.pub_type)
        if (tree := self._trees.get(identity)) is not None:
            if tree.detail_open or tree.sessions:
                if tree.preparing_snapshot is not None:
                    QTimer.singleShot(0, self, lambda: self._apply_waiting_snapshot(identity, tree))
                elif week == self.week_key(key.monday):
                    saved = self.saved_snapshots(key.monday).get(key.pub_type)
                    if saved is not None and saved.tree_key == tree.snapshot.tree_key:
                        tree.snapshot = saved
            else:
                self._schedule_idle_release(identity, tree)
        self.snapshots_changed.emit(week)
        self._on_preparation_status(week, key.pub_type, None)

    @Slot(str, str)
    def _on_canonical_media_recovery_requested(self, tree_key: str, source_path: str) -> None:
        key = parse_meeting_tree_key(tree_key)
        if key is not None and key.pub_type in _PUBLICATIONS and not self._closing:
            self.preparation.recover_missing_canonical_media(
                MeetingPreparationKey(key.monday, key.language, key.is_sign_language),
                key.pub_type,
                source_path,
            )

    @Slot(object, str)
    def _queue_edits_for_reconciliation(self, key: MeetingPreparationKey, pub_type: str) -> None:
        identity = _MeetingIdentity(key, pub_type)
        tree = self._trees.get(identity)
        if tree is not None and self._tree_available(identity) and (tree.detail_open or tree.sessions):
            tree.controller.queue_pending_edits()

    @Slot(object, str, object)
    def _on_tree_changed(
        self, key: MeetingPreparationKey, pub_type: str, snapshot: MeetingTreeSnapshot,
    ) -> None:
        identity = _MeetingIdentity(key, pub_type)
        if self._closing or _MeetingIdentity.from_snapshot(snapshot) != identity:
            return
        self._invalidate_snapshots(key)
        tree = self._trees.get(identity)
        if tree is not None and (tree.detail_open or tree.sessions):
            tree.preparing_snapshot = snapshot
            self._apply_waiting_snapshot(identity, tree)
        self.snapshots_changed.emit(key)
        self._on_preparation_status(key, pub_type, None)

    def _apply_waiting_snapshot(self, identity: _MeetingIdentity, tree: _MeetingTree[Controller]) -> None:
        if (
            self._trees.get(identity) is not tree or not self._tree_available(identity)
            or not (tree.detail_open or tree.sessions)
        ):
            return
        snapshot = tree.preparing_snapshot
        if snapshot is None or (
            snapshot.tree_key == tree.snapshot.tree_key and snapshot.revision <= tree.snapshot.revision
        ):
            tree.preparing_snapshot = None
            return
        # Debounced edits must enter the writer before a prepared tree can replace the live one.
        if not tree.controller.queue_pending_edits() or tree.controller.has_pending_snapshot_write():
            return
        tree.preparing_snapshot = None
        loaded = tree.controller.load_saved_tree(snapshot, start_media_requests=not tree.detail_open)
        if loaded is not None:
            tree.snapshot = loaded
            if tree.detail_open:
                self.snapshot_applied.emit(loaded)

    @Slot(object, str, object)
    @Slot(object, str, str)
    def _on_preparation_status(self, key: MeetingPreparationKey, _pub_type: str, _status: object) -> None:
        if not self._closing and key == self.week_key(key.monday):
            self.targets_changed.emit(key.monday.isoformat())

    @Slot(str)
    def update_language(self, _code: str) -> None:
        context = self._language_context()
        previous = self._context
        if self._closing or context == previous:
            return
        self._context = context
        self._publications.set_lang(context.api_code)
        self._publications.set_sign_language(context.is_sign_language)
        self.preparation.cancel_other_language_contexts(context)
        self._close_unavailable_sessions()
        self.context_changed.emit()
        for monday in selectable_meeting_weeks(self._today()):
            self.targets_changed.emit(monday.isoformat())

    @Slot(str)
    def set_watched_folder(self, path: str) -> None:
        if self._closing or path == self._watched_folder:
            return
        self._watched_folder = path
        self._folder_refresh.stop()
        self._folder_watcher.set_root(path)
        for tree in tuple(self._trees.values()):
            tree.controller.set_sync_root(path)
        self.linked_folder_root_changed.emit(path)

    @Slot()
    def _schedule_folder_refresh(self) -> None:
        if not self._closing:
            self._folder_refresh.start()

    @Slot()
    def _refresh_linked_folder(self) -> None:
        if self._closing or not self._watched_folder:
            return
        for tree in tuple(self._trees.values()):
            tree.controller.set_sync_root(self._watched_folder)
        self.linked_folder_changed.emit()

    @Slot()
    def retire_expired_sessions(self) -> None:
        self._close_unavailable_sessions()
        for key in tuple(self._snapshots):
            if not is_selectable_meeting_week(key.monday, today=self._today()):
                self._invalidate_snapshots(key)

    def _close_unavailable_sessions(self) -> None:
        for identity, tree in tuple(self._trees.items()):
            if not self._tree_available(identity):
                for session in tuple(tree.sessions):
                    session.close()
                self._schedule_idle_release(identity, tree)

    def close(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._expiry_timer.stop()
        self._folder_refresh.stop()
        self._folder_watcher.set_root("")
        self._close_unavailable_sessions()

    def shutdown(self) -> None:
        self.close()
        trees = tuple(self._trees.values())
        self._trees.clear()
        self._snapshots.clear()
        try:
            for tree in trees:
                try:
                    self._dispose_controller(tree.controller)
                except Exception:  # noqa: BLE001 - independent controller cleanup at shutdown
                    log_ignored_exception(__name__, "Could not shut down meeting tree")
        finally:
            self.preparation.shutdown()
