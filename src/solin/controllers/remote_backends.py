"""The remote controls' desktop side, shared by every way a remote reaches Solin.

The media catalog and playback, the scenes and recording, and the Timer are each exposed by
an adapter (:class:`RemoteMediaAdapter`, :class:`RemoteScenesAdapter`,
:class:`RemoteTimerAdapter`). The local-network remote (:class:`RemoteControlController`) and
the hosted meeting's remote-control page (``/<code>/r``, :class:`MeetingRemoteControl`) use the
same adapters, so a command does the same thing whichever page sent it, and the catalog is
built once.

Each user of the adapters is an *owner* that says which parts it needs now; an adapter is
active while at least one owner needs it. The scenes follow the media, as on the local remote.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QObject

from .remote_media_adapter import RemoteMediaAdapter, RemoteMediaAdapterDependencies
from .remote_scenes_adapter import RemoteScenesAdapter
from .remote_timer_adapter import RemoteTimerAdapter, RemoteTimerAdapterDependencies

if TYPE_CHECKING:
    from .remote_control_controller import RemoteControlDependencies


class RemoteBackends(QObject):
    def __init__(self, dependencies: RemoteControlDependencies, parent: QObject) -> None:
        super().__init__(parent)
        self._media = RemoteMediaAdapter(
            RemoteMediaAdapterDependencies(
                active_profile_id=dependencies.active_profile_id,
                active_profile_name=dependencies.active_profile_name,
                credentials=dependencies.media_credentials,
                playlist_repository=dependencies.playlist_repository,
                meeting_tree_store=dependencies.meeting_tree_store,
                watched_folder_settings=dependencies.watched_folder_settings,
                watched_folder_playlist_store=dependencies.watched_folder_playlist_store,
                playlist_thumbnail_store=dependencies.playlist_thumbnail_store,
                meeting_thumbnail_store=dependencies.meeting_thumbnail_store,
                media_thumbnail_extractor=dependencies.media_thumbnail_extractor,
                projection_session=dependencies.projection_session,
                projection_playback=dependencies.projection_playback,
                media_controller=dependencies.media_controller,
                media_projection=dependencies.media_projection,
                projection_stop=dependencies.projection_stop,
            ),
            self,
        )
        self._timer = RemoteTimerAdapter(
            RemoteTimerAdapterDependencies(
                active_profile_id=dependencies.active_profile_id,
                active_profile_name=dependencies.active_profile_name,
                credentials=dependencies.timer_credentials,
                timer_operations=dependencies.timer_operations,
                feature_flags=dependencies.timer_feature_flags,
            ),
            self,
        )
        scenes = dependencies.scenes
        self._scenes = (
            RemoteScenesAdapter(scenes, self) if scenes is not None and scenes.flags.allow_scenes else None
        )
        self._needs: dict[str, tuple[bool, bool]] = {}   # owner -> (media, timer)
        self._media_active = False
        self._timer_active = False
        self._stopped = False

    @property
    def media(self) -> RemoteMediaAdapter:
        return self._media

    @property
    def timer(self) -> RemoteTimerAdapter:
        return self._timer

    @property
    def scenes(self) -> RemoteScenesAdapter | None:
        return self._scenes

    @property
    def stopped(self) -> bool:
        return self._stopped

    def set_active(self, owner: str, *, media: bool, timer: bool) -> None:
        """What ``owner`` needs now; the adapters follow the union of every owner's needs."""

        if self._stopped:
            return
        if media or timer:
            self._needs[owner] = (bool(media), bool(timer))
        else:
            self._needs.pop(owner, None)
        media_active = any(needs[0] for needs in self._needs.values())
        timer_active = any(needs[1] for needs in self._needs.values())
        # The media and Timer adapters refresh on every activation (the local remote relies on
        # it when it reconfigures); deactivating twice is skipped.
        if media_active or media_active != self._media_active:
            self._media.set_active(media_active)
        if self._scenes is not None:
            self._scenes.set_active(media_active)
        if timer_active or timer_active != self._timer_active:
            self._timer.set_active(timer_active)
        self._media_active, self._timer_active = media_active, timer_active

    def used_by_others(self, owner: str) -> bool:
        return any(other != owner for other in self._needs)

    def abort_pending_commands(self, owner: str) -> None:
        """``owner`` stops taking commands: answer the ones waiting for Qt, unless another owner
        is still using the adapters (their commands share the same queues)."""

        if self.used_by_others(owner):
            return
        self._media.abort_pending_commands()
        if self._scenes is not None:
            self._scenes.abort_pending_commands()
        self._timer.abort_pending_commands()

    def clear_runtime_caches(self, owner: str) -> None:
        if not self.used_by_others(owner):
            self._media.clear_runtime_caches()

    def stop(self) -> None:
        """Solin is closing: stop every adapter for good."""

        if self._stopped:
            return
        self._stopped = True
        self._needs.clear()
        self._media.stop()
        if self._scenes is not None:
            self._scenes.set_active(False)
        self._timer.stop()
        self._media_active = self._timer_active = False
