"""Application operations for routing media to saved playlists."""

from __future__ import annotations

import copy
import logging
import uuid
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any, Protocol

from solin.core.foundation.exception_logging import log_ignored_exception
from solin.core.media.destinations import (
    MediaDestinationOutcome,
    PlaylistDestinationTarget,
    PlaylistInsertResult,
    PlaylistWriteProblem,
)
from solin.core.media.identity import MediaPartition, PLAYLIST_MEDIA_OCCURRENCES, partition_media_items
from solin.core.media.insertion import MediaInsertResult

from .items import distinct_playlist_item_ids
from .names import PlaylistNameConflictError, PlaylistNameError, ensure_unique_playlist_name
from .saved import PlaylistSnapshotReceipt, SavedPlaylists, WrittenPlaylistSnapshot
from .tree_editing import has_playlist_media_target, insert_playlist_media, remove_playlist_media_ids


log = logging.getLogger(__name__)
PlaylistInsertCallback = Callable[[PlaylistInsertResult], None]
PublicationInsert = Callable[[list[dict], str, int, Callable[[MediaInsertResult], None]], None]
_InsertionCompleted = Callable[[PlaylistInsertResult, dict | None], None]


def _snapshot_items(snapshot: WrittenPlaylistSnapshot, playlist_id: str) -> list[dict]:
    return next(
        (
            playlist.get("items", [])
            for playlist in snapshot.playlists
            if playlist["id"] == playlist_id
        ),
        [],
    )


def _confirm_duplicates(
    result: PlaylistInsertResult, stored_items: list[dict], partition: MediaPartition,
) -> PlaylistInsertResult:
    if not partition.duplicate_items:
        return result
    # A duplicate of another candidate is safe to acknowledge only if the
    # durable playlist still contains equivalent media.
    confirmed = partition_media_items(
        stored_items,
        partition.duplicate_items,
        occurrence_policy=PLAYLIST_MEDIA_OCCURRENCES,
        match_within_batch=False,
    )
    stored_urls = {str(item["url"]) for item in stored_items if item.get("url")}
    return replace(
        result,
        confirmed_item_indices=tuple(sorted((
            *result.confirmed_item_indices,
            *(partition.duplicate_indices[index] for index in confirmed.duplicate_indices),
        ))),
        existing_reference_urls=tuple(dict.fromkeys(
            url for item in confirmed.duplicate_items
            if (url := str(item.get("url") or "")) in stored_urls
        )),
    )


def _notify_insertion(
    completed: _InsertionCompleted, result: PlaylistInsertResult, playlist: dict | None,
) -> None:
    try:
        completed(result, playlist)
    except Exception:  # noqa: BLE001 - a consumer must not interrupt the destination queue
        log_ignored_exception(__name__, "Could not report playlist destination result")


class SelectPlaylistPublications(Protocol):
    def __call__(
        self,
        paths: list[str],
        *,
        language: str,
        scope_id: str,
        is_current: Callable[[], bool],
        placement_ref: Callable[[], Mapping[str, Any] | None],
        insert: PublicationInsert,
    ) -> None: ...


@dataclass(slots=True)
class _PendingInsertion:
    playlist: dict
    before: dict | None
    staged: dict | None
    result: PlaylistInsertResult
    partition: MediaPartition
    is_current: Callable[[], bool]
    completed: _InsertionCompleted
    receipt: PlaylistSnapshotReceipt = PlaylistSnapshotReceipt(0, 0)
    rollback: PlaylistSnapshotReceipt = PlaylistSnapshotReceipt(0, 0)
    rejection: PlaylistInsertResult | None = None
    restored: bool = False

    @property
    def generation(self) -> int:
        return self.rollback.generation or self.receipt.generation

    def written_items(self, stored_items: list[dict]) -> tuple[Mapping, ...]:
        by_id = {item["id"]: item for item in stored_items}
        return tuple(
            copy.deepcopy(by_id[item["id"]])
            for item in self.result.added_items
            if item["id"] in by_id
        )

    def confirmed_result(
        self, stored_items: list[dict], written_items: tuple[Mapping, ...],
    ) -> PlaylistInsertResult:
        written_ids = {item["id"] for item in written_items}
        inserted = (
            index
            for index, item in zip(self.partition.unique_indices, self.result.added_items, strict=True)
            if item["id"] in written_ids
        )
        result = replace(
            self.result,
            added_items=written_items,
            confirmed_item_indices=tuple(inserted),
        )
        return _confirm_duplicates(result, stored_items, self.partition)


class SavedPlaylistDestinations:
    """Insert prepared media and acknowledge the items that reached the profile file."""

    def __init__(
        self,
        saved: SavedPlaylists,
        *,
        select_publications: SelectPlaylistPublications,
        media_language: Callable[[], str],
        cancel_publications: Callable[[str], None],
    ) -> None:
        self._saved = saved
        self._select_publications = select_publications
        self._media_language = media_language
        self._cancel_publications = cancel_publications
        self._scopes: set[str] = set()
        self._listeners: set[Callable[[str], None]] = set()
        self._queued: deque[Callable[[], None]] = deque()
        self._pending: _PendingInsertion | None = None
        self._draining = False
        self._closing = False
        self._closed = False
        self._disconnect_writes = saved.subscribe_writes(self._settle_write)

    def subscribe(self, listener: Callable[[str], None]) -> Callable[[], None]:
        """Notify views to reconcile a confirmed insertion or a restored playlist."""
        self._listeners.add(listener)
        return lambda: self._listeners.discard(listener)

    def get_playlist_names(self) -> list[tuple[str, str]]:
        return [(playlist["id"], playlist["name"]) for playlist in self._saved.playlists]

    def playlist_placement_ref(self, playlist_id: str, /) -> dict | None:
        return copy.deepcopy(self._saved.find(playlist_id))

    def open_playlist_destination(
        self, target: PlaylistDestinationTarget, /
    ) -> _PlaylistDestination | None:
        playlist = None if target.create_new else self._saved.find(target.playlist_id)
        if self._closing or (playlist is None and not target.create_new):
            return None
        return _PlaylistDestination(self, target, playlist)

    def close(self, flush_pending: Callable[[str], None]) -> None:
        if self._closing:
            return
        self._closing = True
        self._listeners.clear()
        was_draining = self._draining
        self._draining = True
        try:
            if self._pending is not None:
                flush_pending(self._saved.snapshot_key)
        finally:
            self._closed = True
            self._disconnect_writes()
            try:
                if self._pending is not None:
                    if self._pending.before is None and self._pending.rejection is None:
                        self._saved.finish_creation(publish=False)
                    # A writer outside the shutdown budget can still reference these files.
                    self._finish(PlaylistInsertResult(
                        target_valid=False,
                        problem=PlaylistWriteProblem.SAVE_FAILED,
                        retained_items=self._pending.result.added_items,
                    ))
            finally:
                try:
                    for scope_id in tuple(self._scopes):
                        self._cancel_publications(scope_id)
                finally:
                    self._draining = was_draining
                    self._drain()

    def _contains(self, playlist: dict) -> bool:
        return self._saved.find(playlist["id"]) is playlist

    def _enqueue(self, insert: Callable[[], None]) -> None:
        self._queued.append(insert)
        self._drain()

    def _drain(self) -> None:
        if self._draining:
            return
        self._draining = True
        try:
            while self._pending is None and self._queued:
                self._queued.popleft()()
        finally:
            self._draining = False

    def _insert(
        self,
        target: PlaylistDestinationTarget,
        playlist: dict | None,
        items: list[dict],
        is_current: Callable[[], bool],
        completed: _InsertionCompleted,
    ) -> None:
        if not is_current():
            _notify_insertion(completed, PlaylistInsertResult(target_valid=False), None)
            return
        try:
            prepared = self._stage_insertion(target, playlist, items)
        except PlaylistNameConflictError:
            prepared = PlaylistInsertResult(
                target_valid=False, problem=PlaylistWriteProblem.NAME_CONFLICT,
            )
        except PlaylistNameError:
            prepared = PlaylistInsertResult(
                target_valid=False, problem=PlaylistWriteProblem.INVALID_NAME,
            )
        except Exception:  # noqa: BLE001 - preparation must acknowledge the selector
            log_ignored_exception(__name__, "Could not stage playlist destination media")
            prepared = PlaylistInsertResult(
                target_valid=False, problem=PlaylistWriteProblem.SAVE_FAILED,
            )
        if isinstance(prepared, PlaylistInsertResult):
            _notify_insertion(completed, prepared, None)
            return
        staged, result, partition = prepared
        if playlist is None:
            pending = _PendingInsertion(staged, None, None, result, partition, is_current, completed)
            self._saved.stage_creation(staged)
        else:
            pending = _PendingInsertion(
                playlist, playlist.copy(), copy.deepcopy(staged), result, partition,
                is_current, completed,
            )
            playlist.update(staged)
        self._pending = pending
        pending.receipt = self._queue_write()
        if not pending.receipt.generation:
            self._reject_write(pending, (), problem=PlaylistWriteProblem.SAVE_FAILED)

    def _stage_insertion(
        self, target: PlaylistDestinationTarget, playlist: dict | None, items: list[dict]
    ) -> tuple[dict, PlaylistInsertResult, MediaPartition] | PlaylistInsertResult:
        staged = playlist if playlist is not None else {
            "id": str(uuid.uuid4()),
            "name": ensure_unique_playlist_name(target.playlist_name, self._saved.playlists),
            "items": [],
            "sections": [],
            "markers": [],
        }
        existing = staged.get("items", [])
        partition = partition_media_items(
            existing, items, occurrence_policy=PLAYLIST_MEDIA_OCCURRENCES
        )
        batch = distinct_playlist_item_ids(existing, partition.unique_items)
        result = PlaylistInsertResult(duplicate_items=partition.duplicate_items)
        if not batch:
            if not has_playlist_media_target(staged, target.list_id):
                return replace(result, target_valid=False)
            snapshot = self._saved.latest_written()
            if not snapshot.durable:
                return result
            stored = _snapshot_items(snapshot, staged["id"])
            return _confirm_duplicates(result, stored, partition)
        if playlist is not None:
            staged = copy.deepcopy(playlist)
        if not insert_playlist_media(staged, target.list_id, target.insert_index, batch):
            return replace(result, target_valid=False)
        return staged, replace(result, added_items=tuple(batch)), partition

    def _queue_write(self) -> PlaylistSnapshotReceipt:
        try:
            return self._saved.persist()
        except Exception:  # noqa: BLE001 - queue rejection must follow the same rollback path
            log_ignored_exception(__name__, "Could not queue playlist destination persistence")
            return PlaylistSnapshotReceipt(0, 0)

    def _settle_write(self, generation: int, error: str | None) -> bool:
        pending = self._pending
        if pending is None or generation < pending.generation:
            return False
        snapshot = self._saved.latest_written()
        stored_items = (
            _snapshot_items(snapshot, pending.playlist["id"])
            if snapshot.revision >= pending.receipt.revision else []
        )
        written_items = pending.written_items(stored_items)
        possibly_written = (
            pending.result.added_items
            if not snapshot.durable and snapshot.revision >= pending.receipt.revision
            else written_items
        )
        durable = error is None and snapshot.durable
        if pending.rejection is not None:
            if durable and not written_items:
                self._finish(pending.rejection, publish=pending.restored)
            else:
                log.error(
                    "Could not confirm playlist destination rollback: %s",
                    error or self._saved.snapshot_key,
                )
                self._finish(
                    replace(
                        pending.rejection,
                        problem=PlaylistWriteProblem.SAVE_FAILED,
                        retained_items=possibly_written,
                    ),
                    publish=pending.restored,
                )
            return True
        creating = pending.before is None
        name_conflict = creating and not self._saved.creation_name_available(pending.playlist)
        available = not name_conflict if creating else self._contains(pending.playlist)
        if durable and written_items and pending.is_current() and available:
            if creating:
                self._saved.finish_creation(publish=True)
            self._finish(pending.confirmed_result(stored_items, written_items), publish=True)
            return True
        if error is not None:
            log.error("Could not save playlist destination: %s", error)
            self._saved.discard_failed(generation)
        problem = None
        if not durable:
            problem = PlaylistWriteProblem.SAVE_FAILED
        elif name_conflict:
            problem = PlaylistWriteProblem.NAME_CONFLICT
        self._reject_write(pending, possibly_written, problem=problem)
        return True

    def _reject_write(
        self,
        pending: _PendingInsertion,
        possibly_written: tuple[Mapping, ...],
        *,
        problem: PlaylistWriteProblem | None,
    ) -> None:
        changed = False
        if pending.before is None:
            self._saved.finish_creation(publish=False)
        elif self._contains(pending.playlist):
            if pending.playlist == pending.staged:
                pending.playlist.clear()
                pending.playlist.update(pending.before)
                changed = True
            else:
                changed = remove_playlist_media_ids(
                    pending.playlist, {str(item["id"]) for item in pending.result.added_items}
                )
        pending.rejection = PlaylistInsertResult(target_valid=False, problem=problem)
        if pending.receipt.generation and (possibly_written or self._saved.has_unwritten_changes()):
            pending.rollback = self._queue_write()
        pending.restored = changed
        if possibly_written and pending.rollback.generation:
            return
        if possibly_written:
            log.warning("Could not queue playlist destination rollback; retaining persisted media")
            self._finish(
                replace(
                    pending.rejection, problem=PlaylistWriteProblem.SAVE_FAILED,
                    retained_items=possibly_written,
                ),
                publish=changed,
            )
        else:
            self._finish(pending.rejection, publish=changed)

    def _finish(self, result: PlaylistInsertResult, *, publish: bool = False) -> None:
        pending = self._pending
        assert pending is not None
        self._pending = None
        was_draining = self._draining
        self._draining = True
        try:
            if publish:
                self._publish_changed(pending.playlist["id"])
            _notify_insertion(pending.completed, result, pending.playlist)
        finally:
            self._draining = was_draining
            self._drain()

    def _publish_changed(self, playlist_id: str) -> None:
        for listener in tuple(self._listeners):
            try:
                listener(playlist_id)
            except Exception:  # noqa: BLE001 - a view must not prevent acknowledgement
                log_ignored_exception(__name__, "Could not refresh a saved playlist")


class _PlaylistDestination:
    def __init__(
        self,
        owner: SavedPlaylistDestinations,
        target: PlaylistDestinationTarget,
        playlist: dict | None,
    ) -> None:
        self._owner = owner
        self._target = target
        self._playlist = playlist

    def _is_current(self) -> bool:
        return not self._owner._closed and (
            self._playlist is None or self._owner._contains(self._playlist)
        )

    def add_items(self, items: list[dict], completed: PlaylistInsertCallback, /) -> None:
        self._owner._enqueue(
            lambda: self._owner._insert(
                self._target, self._playlist, items, self._is_current,
                lambda result, _playlist: completed(result),
            ),
        )

    def import_publications(
        self, paths: list[str], report_error: PlaylistInsertCallback, /
    ) -> MediaDestinationOutcome | None:
        if not paths or not self._is_current():
            return None
        owner = self._owner
        language = owner._media_language()
        scope_id = f"playlist-destination:{uuid.uuid4().hex}"
        committed: list[Mapping] = []
        failed = False

        def is_current() -> bool:
            return not failed and self._is_current() and owner._media_language() == language

        def placement_ref() -> dict | None:
            if not is_current():
                return None
            if self._playlist is None:
                return {"items": [], "sections": [], "markers": []}
            return copy.deepcopy(self._playlist)

        def insert(
            items: list[dict], list_id: str, index: int,
            completed: Callable[[MediaInsertResult], None],
        ) -> None:
            target = replace(self._target, list_id=list_id, insert_index=index)

            def inserted(result: PlaylistInsertResult, playlist: dict | None) -> None:
                nonlocal failed
                if result.problem is not None:
                    failed = True
                if result.added_items:
                    committed.extend(result.added_items)
                    # The next publication targets the same list even after a rename.
                    self._playlist = playlist
                try:
                    if result.problem is not None:
                        report_error(result)
                finally:
                    completed(result)

            owner._enqueue(
                lambda: owner._insert(target, self._playlist, items, is_current, inserted),
            )

        owner._scopes.add(scope_id)
        try:
            owner._select_publications(
                paths, language=language, scope_id=scope_id, is_current=is_current,
                placement_ref=placement_ref, insert=insert,
            )
        finally:
            owner._scopes.discard(scope_id)

        if not committed:
            return None
        return MediaDestinationOutcome(
            len(committed), tuple(str(item["url"]) for item in committed if item.get("url"))
        )
