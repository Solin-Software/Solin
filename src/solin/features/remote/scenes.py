"""Profile-scoped authenticated scene controls on the desktop owner thread."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast
from uuid import uuid4

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from solin.core.remote_control.features import DEFAULT_MEDIA_REMOTE_FEATURE_FLAGS, MediaRemoteFeatureFlags
from solin.core.remote_control.media.contracts import CommandError, CommandErrorCode
from solin.core.remote_control.media.scenes import (
    RemoteScenesSnapshot,
    RemoteScenesState,
    SceneCommand,
    SceneCommandType,
    SceneOutput,
    SceneOutputSnapshot,
    SceneRecordingSnapshot,
    SceneRemoteOperations,
    SelectSceneCommand,
    SetVirtualCameraCommand,
    VirtualCameraSnapshot,
)
from solin.core.remote_control.sanitization import public_title

from ..scenes.presenter import Scenes
from .bridge import QtCommandBridge

if TYPE_CHECKING:
    from ..profiles.session import ProfileSession
    from .scenes_previews import ScenePreviews


@dataclass(frozen=True, slots=True)
class _Request:
    command: SceneCommand
    authorized: Callable[[], bool]


class RemoteScenesAdapter(QObject):
    snapshot_updated = Signal()
    idle = Signal()

    def __init__(
        self,
        session: ProfileSession,
        parent: QObject,
        *,
        flags: MediaRemoteFeatureFlags = DEFAULT_MEDIA_REMOTE_FEATURE_FLAGS,
    ):
        super().__init__(parent)
        self._scenes = cast(Scenes, session.scenes)
        self._recorder = self._scenes.recorder
        self._enabled = flags.allow_scenes
        self._active = False
        self._stopped = False
        self._disable: _Request | None = None
        self._collection = ""
        self._context_id = str(uuid4())
        self._epoch_offset_ms = (time.time() - time.monotonic()) * 1000
        self._preview: ScenePreviews | None = None
        if self._enabled and flags.scene_previews:
            from .scenes_previews import ScenePreviews

            self._preview = ScenePreviews(self._scenes, self)
            self._preview.tasks.idle.connect(self.idle)
        self._state = RemoteScenesState(self._snapshot())
        self._bridge = QtCommandBridge(
            self._execute_command,
            lambda: CommandError(CommandErrorCode.FAILED, "The command could not be completed."),
            self,
        )
        self._timer = QTimer(self, singleShot=True)
        self._timer.timeout.connect(self._refresh)

    @property
    def operations(self) -> SceneRemoteOperations:
        return SceneRemoteOperations(self._state, self._execute, self._preview.hub if self._preview else None)

    @property
    def running(self) -> bool:
        return self._preview is not None and self._preview.tasks.running

    def set_active(self, active: bool) -> None:
        if self._active == active or self._stopped or not self._enabled:
            return
        self._active = active
        scenes = self._scenes
        for signal in (scenes.documentChanged, scenes.statusChanged, self._recorder.changed):
            if active:
                signal.connect(self._schedule_refresh)
            else:
                signal.disconnect(self._schedule_refresh)
        if active:
            scenes.started.connect(scenes.ensureLoaded)
            scenes.ensureLoaded()
            self._refresh()
        else:
            scenes.started.disconnect(scenes.ensureLoaded)
            self._timer.stop()
            self.abort_pending_commands()
            if self._preview:
                self._preview.stop()

    def abort_pending_commands(self) -> None:
        self._disable = None
        self._bridge.abort_pending()

    def stop(self) -> None:
        self.set_active(False)
        self._stopped = True

    def shutdown(self) -> None:
        self.stop()
        if self._preview:
            self._preview.tasks.shutdown()

    @Slot()
    def _schedule_refresh(self) -> None:
        if not self._timer.isActive():
            self._timer.start(0)

    @Slot()
    def _refresh(self) -> None:
        self._timer.stop()
        if not self._active:
            return
        scenes = self._scenes
        collection = cast(dict, scenes.document).get("collectionId", "")
        if collection != self._collection:
            self._collection = collection
            self._context_id = str(uuid4())
            self._disable = None

        # Program must stay online until the recorder has finalized the file.
        if self._disable:
            if scenes.frozen or scenes.error == "conflict" or not scenes.programEnabled:
                self._disable = None
            elif not self._recorder.busy and not scenes.busy:
                request, self._disable = self._disable, None
                if scenes.accepts_commands and request.authorized():
                    scenes.enableProgram(False)

        snapshot = self._snapshot()
        if self._preview:
            self._preview.hub.set_context(
                self._context_id, tuple(key for key, _ in snapshot.scenes), snapshot.engine_status == "ready"
            )
        if self._state.update(snapshot):
            self.snapshot_updated.emit()

    def _snapshot(self) -> RemoteScenesSnapshot:
        scenes = self._scenes
        document = cast(dict, scenes.document)
        if not self._active or scenes.frozen:
            status = "unavailable"
        elif scenes.error in ("offline", "composition", "conflict") or (not document and scenes.error):
            status = "failed"
        else:
            status = "ready" if document else "preparing"
        ready = status == "ready" and scenes.accepts_commands
        enabled = bool(scenes.programEnabled)
        recording = self._recording(ready and enabled)
        return RemoteScenesSnapshot(
            context_id=self._context_id,
            revision=0,
            engine_status=status,
            preview_enabled=self._preview is not None,
            scenes=tuple((s["id"], public_title(s["name"], s["id"])) for s in document.get("scenes", ())),
            projection=SceneOutputSnapshot(
                cast(str, scenes.desiredProjection) or None, cast(str, scenes.liveId) or None, ready
            ),
            virtual_camera=VirtualCameraSnapshot(
                SceneOutputSnapshot(
                    cast(str, scenes.desiredProgram) or None,
                    cast(str, scenes.programId) or None,
                    ready and enabled,
                ),
                enabled,
                cast(str, scenes.programState) if enabled else "stopped",
                ready and recording.status not in ("starting", "stopping"),
            ),
            recording=recording,
        )

    def _recording(self, ready: bool) -> SceneRecordingSnapshot:
        recorder = self._recorder
        status = cast(str, recorder.state)
        if status in ("reserving", "opening"):
            status = "starting"
        elif status == "finalizing" or self._disable:
            status = "stopping"
        elif status == "idle" and recorder.error and recorder.error != "devices":
            status = "failed"
        started = recorder.started_at
        return SceneRecordingSnapshot(
            status=status,
            supported=True,
            can_start=ready and bool(recorder.canStart) and not self._disable,
            can_stop=not self._scenes.frozen and (status == "recording" or recorder.waiting_for_permission),
            started_at_epoch_ms=None if started is None else int(self._epoch_offset_ms + started * 1000),
            error_code="recording_failed" if status == "failed" else None,
            started_at_monotonic=started,
        )

    async def _execute(self, command: SceneCommand, authorized: Callable[[], bool]) -> CommandError | None:
        return await self._bridge.execute(_Request(command, authorized))

    def _execute_command(self, request: _Request) -> CommandError | None:
        if not self._active or not request.authorized():
            return CommandError(CommandErrorCode.UNAVAILABLE, "Scene controls are unavailable.")
        self._refresh()
        if stale := self._state.validate_preconditions(request.command):
            return stale
        try:
            return self._apply(request, self._state.snapshot())
        finally:
            self._refresh()

    def _apply(self, request: _Request, snapshot: RemoteScenesSnapshot) -> CommandError | None:
        command = request.command
        if isinstance(command, SelectSceneCommand):
            projection = command.output is SceneOutput.PROJECTION
            output = snapshot.projection if projection else snapshot.virtual_camera.output
            if not output.can_select:
                return CommandError(CommandErrorCode.BLOCKED, "The scene output is unavailable.")
            if not any(key == command.scene_id for key, _ in snapshot.scenes):
                return CommandError(CommandErrorCode.NOT_FOUND, "The scene is unavailable.")
            self._scenes.take("projection" if projection else "program", command.scene_id)
        elif isinstance(command, SetVirtualCameraCommand):
            if not snapshot.virtual_camera.can_toggle:
                return CommandError(CommandErrorCode.BLOCKED, "The virtual camera cannot be changed now.")
            if not command.enabled and snapshot.recording.status == "recording":
                if not command.confirm_stop:
                    return CommandError(CommandErrorCode.BLOCKED, "Confirm before stopping the recording.")
                self._disable = request
                self._recorder.stop()
            else:
                self._scenes.enableProgram(command.enabled)
        elif command.type is SceneCommandType.START_RECORDING and snapshot.recording.can_start:
            self._recorder.start()
        elif command.type is SceneCommandType.STOP_RECORDING and snapshot.recording.can_stop:
            self._recorder.stop()
        else:
            return CommandError(CommandErrorCode.BLOCKED, "The recording cannot be changed now.")
        return None
