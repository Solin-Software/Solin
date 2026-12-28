"""Translate the session's playback service into remote snapshots and admitted commands."""

from typing import TYPE_CHECKING
from uuid import uuid4

from solin.core.remote_control.media.catalog import CatalogBuild
from solin.core.remote_control.media.contracts import (
    CommandError,
    CommandErrorCode,
    NextCommand,
    PauseCommand,
    PlaybackCapabilities,
    PlaybackState,
    PlayCommand,
    PreviousCommand,
    ProjectionError,
    ProjectionOrigin,
    ProjectionQueueItem,
    ProjectionSnapshot,
    ProjectionSource,
    RemoteCommand,
    RemoteMediaKind,
    ResumeCommand,
    SeekCommand,
    SetVolumeCommand,
    StopCommand,
)
from solin.core.remote_control.sanitization import public_title

from ..playback.queue import Track

if TYPE_CHECKING:
    from ..profiles.session import ProfileSession


class MediaPlayback:
    def __init__(self, session: "ProfileSession"):
        self._player = session.player.service
        self._commands = session.commands
        self._activation = uuid4().hex
        self._tracks: tuple[Track, ...] = ()
        self._queue: tuple[ProjectionQueueItem, ...] = ()
        self._catalog: CatalogBuild[Track] | None = None

    def snapshot(self, catalog: CatalogBuild[Track]) -> ProjectionSnapshot:
        player = self._player
        if self._tracks is not player.tracks or self._catalog is not catalog:
            self._tracks = player.tracks
            self._catalog = catalog
            self._queue = tuple(
                catalog.occurrences.get((track.context, track.key))
                or ProjectionQueueItem(
                    ProjectionOrigin(ProjectionSource.TEMPORARY, node_id=f"queue-{index}"),
                    public_title(track.title, "Media"),
                    RemoteMediaKind(track.media_type),
                )
                for index, track in enumerate(self._tracks)
            )
        if not player.has_session or player.state == "stopped":
            return ProjectionSnapshot.idle()
        index = player.index if self._queue else None
        if index is not None:
            item = self._queue[index]
            title, media, origin = item.title, item.media_kind, item.origin
        else:
            presentation = player.presentation
            assert presentation
            title = public_title(presentation.title, "Media")
            media = RemoteMediaKind.BROWSER if presentation.source == "browser" else RemoteMediaKind.SCREEN
            origin = None
        error = None
        if player.failed:
            state = PlaybackState.ERROR
            error = ProjectionError("media_error", "The media could not be played.")
        elif not player.timed or player.state in ("paused", "ended"):
            state = PlaybackState.PAUSED
        elif player.state in ("opening", "buffering"):
            state = PlaybackState.LOADING
        else:
            state = PlaybackState.PLAYING
        duration = max(0, int(player.duration)) or None
        position = max(0, int(player.position))
        toggle = self._commands.can_execute("toggle")
        capabilities = PlaybackCapabilities(
            can_pause=toggle and state is PlaybackState.PLAYING,
            can_resume=toggle and state is PlaybackState.PAUSED,
            can_seek=bool(duration and player.has_source and not player.seek_blocked),
            can_set_volume=player.timed,
            can_previous=self._commands.can_execute("previous"),
            can_next=self._commands.can_execute("next"),
            can_stop=self._commands.can_execute("stop"),
        )
        return ProjectionSnapshot(
            0,
            state,
            playback_session_id=f"{self._activation}-{player.epoch}",
            origin=origin,
            title=title,
            media_kind=media,
            queue=self._queue,
            current_index=index,
            position_ms=min(position, duration) if duration else position,
            duration_ms=duration,
            volume=0 if player.silent else round(player.volume * 100),
            capabilities=capabilities,
            error=error,
        )

    def execute(
        self, command: RemoteCommand, snapshot: ProjectionSnapshot, catalog: CatalogBuild[Track]
    ) -> CommandError | None:
        player = self._player
        controls = snapshot.capabilities
        if isinstance(command, PlayCommand):
            if not player.allow_manual_projection_change(notify=False):
                return CommandError(
                    CommandErrorCode.BLOCKED, "Pause the current playback before changing media."
                )
            if command.origin not in catalog.selections:
                return CommandError(CommandErrorCode.NOT_FOUND, "This item does not exist.")
            selection = catalog.selections[command.origin]
            if not selection:
                return CommandError(CommandErrorCode.UNAVAILABLE, "This item is unavailable.")
            player.request(selection.tracks, selection.key, start_paused=command.start_paused)
            return None

        if isinstance(command, StopCommand):
            self._commands.stop(close_session=True)
            return None
        if player.selecting:
            return CommandError(
                CommandErrorCode.PLAYBACK_STALE, "The active playback session changed.", retryable=True
            )
        if isinstance(command, PauseCommand):
            accepted = controls.can_pause and self._commands.execute("toggle")
        elif isinstance(command, ResumeCommand):
            accepted = controls.can_resume and self._commands.execute("toggle")
        elif isinstance(command, SeekCommand):
            if snapshot.duration_ms is not None and command.position_ms > snapshot.duration_ms:
                return CommandError(CommandErrorCode.INVALID, "Seek position is out of range.")
            accepted = controls.can_seek
            if accepted:
                player.seek(command.position_ms)
        elif isinstance(command, SetVolumeCommand):
            accepted = controls.can_set_volume and self._commands.adjustVolume(command.volume / 100)
        elif isinstance(command, PreviousCommand):
            accepted = controls.can_previous and self._commands.execute("previous")
        elif isinstance(command, NextCommand):
            accepted = controls.can_next and self._commands.execute("next")
        else:
            return CommandError(CommandErrorCode.INVALID, "Unknown command.")
        if not accepted:
            return CommandError(CommandErrorCode.BLOCKED, "This control is unavailable now.")
        return None
