"""Shared profile-local playlist state and ordered snapshot persistence."""

from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import dataclass
import logging
from threading import Lock
from typing import Protocol

from solin.core.foundation.resource_keys import file_resource_key
from solin.core.foundation.resource_lanes import ResourceLaneRegistry
from solin.core.storage.json_files import JsonDirectorySyncError

from .names import PlaylistNameConflictError, ensure_unique_playlist_name
from .storage import PlaylistRepository


log = logging.getLogger(__name__)


class PlaylistRollbackUnconfirmed(RuntimeError):
    """A failed strict save may still reference files created by the transfer."""

    def __init__(self, write_error: JsonDirectorySyncError, rollback_error: Exception) -> None:
        super().__init__("Could not confirm rollback of the saved playlist transfer.")
        self.write_error = write_error
        self.rollback_error = rollback_error


class QueueSnapshot(Protocol):
    """Queue an immutable snapshot and deliver its generation asynchronously."""

    def __call__(
        self, key: str, writer: Callable[[], None], *, conflict_key: str
    ) -> int: ...


@dataclass(frozen=True, slots=True)
class WrittenPlaylistSnapshot:
    revision: int
    playlists: list[dict]
    durable: bool


@dataclass(frozen=True, slots=True)
class PlaylistSnapshotReceipt:
    revision: int
    generation: int


class SavedPlaylists:
    """Own one live collection and order all its writes on the profile file lane."""

    def __init__(
        self,
        repository: PlaylistRepository,
        resource_lanes: ResourceLaneRegistry,
        queue_snapshot: QueueSnapshot,
        discard_failed_snapshot: Callable[[str, int], None],
    ) -> None:
        stored = repository.load()
        self.playlists: list[dict] = copy.deepcopy(stored)
        self.snapshot_key = f"playlists:{repository.path}"
        self._file_key = file_resource_key(repository.path)
        self._repository = repository
        self._lanes = resource_lanes
        self._queue_snapshot = queue_snapshot
        self._discard_failed_snapshot = discard_failed_snapshot
        self._revision = 0
        self._staged_creation: dict | None = None
        self._last_queued: PlaylistSnapshotReceipt | None = None
        self._strict_rollback_revision: int | None = None
        self._written = WrittenPlaylistSnapshot(0, stored, durable=True)
        self._written_lock = Lock()
        self._write_listeners: set[Callable[[int, str | None], bool]] = set()
        self._status_listeners: set[Callable[[str | None], None]] = set()

    def find(self, playlist_id: str) -> dict | None:
        return next((playlist for playlist in self.playlists if playlist["id"] == playlist_id), None)

    def stage_creation(self, playlist: dict) -> None:
        assert self._staged_creation is None
        self._staged_creation = playlist

    def creation_name_available(self, playlist: dict) -> bool:
        try:
            ensure_unique_playlist_name(playlist["name"], self.playlists)
        except PlaylistNameConflictError:
            return False
        return True

    def finish_creation(self, *, publish: bool) -> None:
        assert self._staged_creation is not None
        if publish:
            self.playlists.append(self._staged_creation)
        self._staged_creation = None

    def latest_written(self) -> WrittenPlaylistSnapshot:
        with self._written_lock:
            return self._written

    def has_unwritten_changes(self) -> bool:
        written = self.latest_written()
        return not written.durable or self.playlists != written.playlists

    def persist(self) -> PlaylistSnapshotReceipt:
        revision, writer = self._snapshot_writer()
        receipt = PlaylistSnapshotReceipt(
            revision, self._queue_snapshot(self.snapshot_key, writer, conflict_key=self._file_key),
        )
        if receipt.generation:
            self._last_queued = receipt
        return receipt

    def discard_failed(self, generation: int) -> None:
        self._discard_failed_snapshot(self.snapshot_key, generation)

    def _superseded_failure(self, generation: int) -> bool:
        request = self._last_queued
        written = self.latest_written()
        return (
            request is not None and request.generation == generation
            and written.durable and written.revision > request.revision
        )

    def save_now(self, *, rollback: Callable[[], None]) -> None:
        """Restore live state on error and prove it safe to discard transfer files."""
        try:
            _, writer = self._snapshot_writer()
            writer()
        except Exception as error:  # noqa: BLE001 - strict transfer rollback
            rollback()
            if isinstance(error, JsonDirectorySyncError):
                self._confirm_strict_rollback(error)
            raise

    def _confirm_strict_rollback(self, write_error: JsonDirectorySyncError) -> None:
        try:
            _, writer = self._snapshot_writer()
            writer()
        except Exception as rollback_error:  # noqa: BLE001 - strict transfer rollback did not persist
            self._strict_rollback_revision = self._revision
            try:
                self.persist()
            except Exception:  # noqa: BLE001 - retain transfer files even if queuing fails
                log.exception("Could not queue saved playlist rollback")
            raise PlaylistRollbackUnconfirmed(write_error, rollback_error) from rollback_error

    def flush_strict_rollback(self, flush_snapshot: Callable[[str], None]) -> None:
        """Try any outstanding transfer repair before closing the snapshot writer."""
        revision = self._strict_rollback_revision
        if revision is None:
            return
        # Any durable snapshot taken after the failed rollback contains the restored state.
        written = self.latest_written()
        if not written.durable or written.revision <= revision:
            if self._last_queued is None or self._last_queued.revision <= revision:
                self.persist()
            flush_snapshot(self.snapshot_key)
            written = self.latest_written()
            if not written.durable or written.revision <= revision:
                log.warning("Saved playlist transfer rollback remains unconfirmed: %s", self.snapshot_key)
                return
        self._strict_rollback_revision = None

    def subscribe_writes(
        self, listener: Callable[[int, str | None], bool],
    ) -> Callable[[], None]:
        self._write_listeners.add(listener)
        return lambda: self._write_listeners.discard(listener)

    def subscribe_save_status(self, listener: Callable[[str | None], None]) -> Callable[[], None]:
        self._status_listeners.add(listener)
        return lambda: self._status_listeners.discard(listener)

    def snapshot_written(self, key: str, generation: int) -> None:
        if key == self.snapshot_key:
            self._dispatch_write(generation, None)

    def snapshot_failed(self, key: str, generation: int, error: str) -> None:
        if key != self.snapshot_key:
            return
        if self._superseded_failure(generation):
            self.discard_failed(generation)
            self._dispatch_write(generation, None)
        else:
            self._dispatch_write(generation, error)

    def _dispatch_write(self, generation: int, error: str | None) -> None:
        handled = False
        for listener in tuple(self._write_listeners):
            handled = listener(generation, error) or handled
        if error is None or not handled:
            for listener in tuple(self._status_listeners):
                listener(error)

    def _snapshot_writer(self) -> tuple[int, Callable[[], None]]:
        playlists = self.playlists
        creation = self._staged_creation
        # A normal edit can claim the same name while the creation is still private.
        if creation is not None and self.creation_name_available(creation):
            playlists = [*playlists, creation]
        snapshot = copy.deepcopy(playlists)
        self._revision += 1
        revision = self._revision

        def write() -> None:
            last = self.latest_written()
            # A strict transfer can overtake a debounced snapshot.
            if last.revision > revision:
                return
            try:
                self._repository.save_strict(snapshot)
            except JsonDirectorySyncError:
                # The file already contains these references. Record them for compensation.
                with self._written_lock:
                    self._written = WrittenPlaylistSnapshot(revision, snapshot, durable=False)
                raise
            with self._written_lock:
                self._written = WrittenPlaylistSnapshot(revision, snapshot, durable=True)

        return revision, lambda: self._lanes.run(self._file_key, write)
