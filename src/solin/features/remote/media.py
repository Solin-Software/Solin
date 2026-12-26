"""Session-thread coordinator for the authenticated media remote."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING, cast

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from solin.core.remote_control.media.catalog import CatalogBuild
from solin.core.remote_control.media.contracts import (
    CommandError,
    CommandErrorCode,
    PlayCommand,
    RemoteCommand,
)
from solin.core.remote_control.media.http import MediaRemoteDependencies, MediaRemoteHttpModule
from solin.core.remote_control.media.state import ProjectionCommandSession, RemoteControlStateStore
from solin.core.tasks import Tasks

from ..linked_folders.presenter import LinkedFolders
from ..playback.queue import Track
from ..playlists.presenter import Playlists
from .bridge import QtCommandBridge
from .media_catalog import CatalogRequest, build_catalog
from .media_playback import MediaPlayback

if TYPE_CHECKING:
    from solin.core.remote_control.media.scenes import SceneRemoteOperations
    from solin.core.remote_control.security import (
        InMemorySessionStore,
        LoginRateLimiter,
        RemoteControlCredentialsStore,
    )
    from solin.core.remote_control.server import LocalizationProvider

    from ..media_tree.operations import Receipt
    from ..meetings.storage import MeetingResult
    from ..profiles.session import ProfileSession


class RemoteMediaAdapter(QObject):
    snapshot_updated = Signal()
    catalog_became_ready = Signal()
    catalog_status_changed = Signal()
    idle = Signal()

    def __init__(self, session: ProfileSession, credentials: RemoteControlCredentialsStore, parent: QObject):
        super().__init__(parent)
        self._session = session
        self._credentials = credentials
        self._assets = session.assets
        self._playlists = cast(Playlists, session.playlists)
        self._folders = cast(LinkedFolders, self._playlists.folders)
        self._lock = RLock()
        self._state = RemoteControlStateStore(publication_lock=self._lock)
        self._catalog = CatalogBuild[Track]()
        self._playback = MediaPlayback(session)
        self._active = False
        self._stopped = False
        self._ready = False
        self.catalog_failed = False
        self._generation = 0
        self._artwork_generation = 0
        self._request: CatalogRequest | None = None
        self._folder_entries = self._folders.items
        self._tasks = Tasks(self, concurrency=1)
        self._tasks.idle.connect(self.idle)
        self._refresh = QTimer(self, singleShot=True, interval=250)
        self._refresh.timeout.connect(self._start_build)
        self._timeline = QTimer(self, singleShot=True, interval=160)
        self._timeline.timeout.connect(self._publish_playback)
        self._bridge = QtCommandBridge(
            self._execute,
            lambda: CommandError(CommandErrorCode.FAILED, "The command could not be completed."),
            self,
        )

    @property
    def state(self) -> RemoteControlStateStore:
        return self._state

    @property
    def is_ready(self) -> bool:
        return self._ready

    @property
    def running(self) -> bool:
        return self._tasks.running

    def build_http_module(
        self,
        *,
        sessions: InMemorySessionStore,
        rate_limiter: LoginRateLimiter,
        assets_directory: Path,
        shared_assets_directory: Path | None,
        localization_provider: LocalizationProvider,
        enabled_predicate: Callable[[], bool],
        theme_provider: Callable[[], str],
        scenes: SceneRemoteOperations | None = None,
    ) -> MediaRemoteHttpModule:
        instance = self._state.rotate_server_instance()

        def serving() -> bool:
            return self._active and self._state.server_instance_id == instance and enabled_predicate()

        async def execute(command: RemoteCommand) -> CommandError | None:
            return await self._bridge.execute((serving, command))

        thumbnail = partial(self._thumbnail, serving)

        return MediaRemoteHttpModule(
            MediaRemoteDependencies(
                state=self._state,
                command_session=ProjectionCommandSession(self._state),
                credentials=self._credentials,
                sessions=sessions,
                rate_limiter=rate_limiter,
                assets_directory=assets_directory,
                shared_assets_directory=shared_assets_directory,
                localization_provider=localization_provider,
                enabled_predicate=serving,
                theme_provider=theme_provider,
                profile_id=self._session.profile_id,
                profile_name=lambda: self._session.profile_name,
                command_handler=execute,
                thumbnail_handler=thumbnail,
                collection_thumbnail_handler=thumbnail,
                scenes=scenes,
            )
        )

    def set_active(self, active: bool) -> None:
        if self._stopped or self._active == active:
            return
        self._active = active
        session = self._session
        player = session.player.service
        for signal, callback in (
            (session.storage.treeCompleted, self._tree_changed),
            (session.storage.meetingCompleted, self._meeting_changed),
            (session.coordinator.cardsChanged, self._sources_changed),
            (self._playlists.changed, self._sources_changed),
            (self._folders.changed, self._sources_changed),
            (session.shared.batchRemoved, self.invalidate_catalog),
            (player.trackChanged, self._schedule_playback),
            (player.stateChanged, self._schedule_playback),
            (player.controlsChanged, self._schedule_playback),
            (player.timelineChanged, self._schedule_playback),
            (player.silenceChanged, self._schedule_playback),
        ):
            if active:
                signal.connect(callback)
            else:
                signal.disconnect(callback)
        if active:
            self._publish_playback()
            self._start_build()
        else:
            self._ready = False
            self.catalog_failed = False
            self._request = None
            self._refresh.stop()
            self._timeline.stop()
            self._tasks.close()
            self.abort_pending_commands()
            self.clear_runtime_caches()

    def clear_runtime_caches(self) -> None:
        # Artwork workers and caches belong to the profile. Retire only remote results.
        with self._lock:
            self._artwork_generation += 1

    def abort_pending_commands(self) -> None:
        self._bridge.abort_pending()

    def stop(self) -> None:
        self.set_active(False)
        self._stopped = True

    def shutdown(self) -> None:
        self.stop()
        self._tasks.shutdown()

    def on_language_changed(self) -> None:
        self.invalidate_catalog()

    def _sources(self) -> CatalogRequest:
        meetings = self._session.coordinator
        return CatalogRequest(
            self._session.storage.database,
            self._session.profile_id,
            tuple(self._playlists.items.values()),
            tuple(self._folders.items.values()) if self._folders.available else (),
            tuple(
                (week, key)
                for week, keys in reversed(meetings.destination_weeks().items())
                for key in keys
                if meetings.prepared(key.context)
            ),
        )

    @Slot()
    def _sources_changed(self) -> None:
        # Search, selection and preparation progress also notify the desktop views.
        # A completed folder scan replaces the index even if only file availability changed.
        if self._active and (
            self._folders.items is not self._folder_entries or self._sources() != self._request
        ):
            self.invalidate_catalog()

    @Slot(object)
    def _tree_changed(self, receipt: Receipt) -> None:
        if (
            receipt.request.writing
            and receipt.request.profile == self._session.profile_id
            and not receipt.error
        ):
            self.invalidate_catalog()

    @Slot(object)
    def _meeting_changed(self, result: MeetingResult) -> None:
        if (
            result.command.profile == self._session.profile_id
            and not result.error
            and result.command.action in ("publish", "bind", "resolve", "cover")
        ):
            self.invalidate_catalog()

    @Slot()
    def invalidate_catalog(self) -> None:
        if self._active:
            self._generation += 1
            self._ready = False
            self._refresh.start()

    def retry_failed_catalog(self) -> None:
        if self.catalog_failed and not self._refresh.isActive() and not self.running:
            self.invalidate_catalog()

    @Slot()
    def _start_build(self) -> None:
        if not self._active:
            return
        self._tasks.close()
        self._folder_entries = self._folders.items
        self._request = self._sources()
        self._tasks.start(
            partial(build_catalog, self._request), partial(self._publish_catalog, self._generation)
        )

    def _publish_catalog(self, generation: int, build: CatalogBuild[Track] | None) -> None:
        if not self._active or generation != self._generation:
            return
        failed = build is None
        if failed != self.catalog_failed:
            self.catalog_failed = failed
            self.catalog_status_changed.emit()
        if build is None:
            return
        with self._lock:
            previous = self._state.catalog_revision
            published = self._state.update_catalog(build.collections, change_token=build.revisions)
            changed = previous != published.catalog_revision
            if changed:
                self._catalog = build
            self._ready = True
        if changed:
            self._publish_playback(catalog_changed=True)
        if self._ready:
            self.catalog_became_ready.emit()

    @Slot()
    def _schedule_playback(self) -> None:
        if self._active and not self._timeline.isActive():
            self._timeline.start()

    @Slot()
    def _publish_playback(self, *, catalog_changed: bool = False) -> None:
        self._timeline.stop()
        previous = self._state.playback_revision
        snapshot = self._state.update_playback(self._playback.snapshot(self._catalog))
        if catalog_changed or snapshot.playback_revision != previous:
            self.snapshot_updated.emit()

    def _execute(self, request: tuple[Callable[[], bool], RemoteCommand]) -> CommandError | None:
        serving, command = request
        session = self._session
        if not serving() or session.settings.frozen or session.player.service.retiring:
            return CommandError(CommandErrorCode.BLOCKED, "The remote is inactive.")
        # Recheck on the owner thread. HTTP admission may have preceded a desktop edit.
        snapshot = self._playback.snapshot(self._catalog)
        previous = self._state.playback_revision
        self._state.update_playback(snapshot)
        error = self._state.validate_command_preconditions(command)
        if (
            not error
            and isinstance(command, PlayCommand)
            and (not self._ready or self._playlists.busy or self._folders.busy)
        ):
            error = CommandError(
                CommandErrorCode.CATALOG_STALE,
                "The catalog changed. Refresh it and try again.",
                retryable=True,
            )
        if not error:
            error = self._playback.execute(command, snapshot, self._catalog)
        self._state.update_playback(self._playback.snapshot(self._catalog))
        if previous != self._state.playback_revision:
            self.snapshot_updated.emit()
        return error

    async def _thumbnail(
        self, serving: Callable[[], bool], source: str, collection: str, node: str = ""
    ) -> bytes | None:
        with self._lock:
            catalog = self._catalog
            generation = self._artwork_generation
            target = catalog.thumbnails.get((source, collection, node))
            if not serving() or not target:
                return None
        data = await target.load(self._assets)
        with self._lock:
            if not serving() or generation != self._artwork_generation or self._catalog is not catalog:
                return None
            return data
