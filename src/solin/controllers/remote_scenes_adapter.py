"""Qt adapter exposing the active scene profile through the Media remote."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import time
from typing import TYPE_CHECKING
from uuid import uuid4

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from ..core.remote_control.features import (
    DEFAULT_MEDIA_REMOTE_FEATURE_FLAGS,
    MediaRemoteFeatureFlags,
)
from ..core.remote_control.media.contracts import CommandError, CommandErrorCode
from ..core.remote_control.media.scenes import (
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
from ..core.remote_control.sanitization import public_title
from ..core.scenes.model import BusId
from ..core.scenes.recording import ProgramRecordingStatus
from .qt_command_bridge import QtCommandBridge

if TYPE_CHECKING:
    from .program_recording_controller import ProgramRecordingController
    from .remote_scene_previews import RemoteScenePreviewController
    from .scene_runtime_controller import SceneRuntimeController


_OUTPUT_BUSES = {
    SceneOutput.PROJECTION: BusId.MEDIA_WINDOWS,
    SceneOutput.VIRTUAL_CAMERA: BusId.VIRTUAL_CAMERA,
}
_RECORDING_TRANSITIONS = {ProgramRecordingStatus.STARTING, ProgramRecordingStatus.STOPPING}


@dataclass(frozen=True, slots=True)
class RemoteScenesDependencies:
    runtime: SceneRuntimeController
    recording: ProgramRecordingController
    flags: MediaRemoteFeatureFlags = DEFAULT_MEDIA_REMOTE_FEATURE_FLAGS


@dataclass(frozen=True, slots=True)
class _AuthorizedCommand:
    command: SceneCommand
    authorized: Callable[[], bool]


class RemoteScenesAdapter(QObject):
    """Snapshot and execute scene operations on the desktop owner thread."""

    snapshot_updated = Signal()

    def __init__(self, dependencies: RemoteScenesDependencies, parent: QObject) -> None:
        super().__init__(parent)
        self._runtime = dependencies.runtime
        self._recording = dependencies.recording
        self._preview: RemoteScenePreviewController | None = None
        if dependencies.flags.scene_previews:
            from .remote_scene_previews import RemoteScenePreviewController

            self._preview = RemoteScenePreviewController(self._runtime, self)
        self._active = False
        self._profile_id = self._runtime.workspace.active_collection.id
        self._context_id = str(uuid4())
        # Keep the clock anchor fixed across state updates and recording telemetry.
        self._epoch_offset_ms = (time.time() - time.monotonic()) * 1000
        self._state = RemoteScenesState(self._build_snapshot())
        self._bridge = QtCommandBridge(
            self._execute_command,
            lambda: CommandError(CommandErrorCode.FAILED, "The command could not be completed."),
            self,
        )
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.timeout.connect(self._refresh)
        for signal in (
            self._runtime.document_changed,
            self._runtime.desired_scenes_changed,
            self._runtime.applied_scenes_changed,
            self._runtime.runtime_changed,
            self._runtime.operational_state_changed,
            self._runtime.engine_capabilities_changed,
            self._runtime.output_health_changed,
            self._runtime.scene_profiles_changed,
            self._recording.state_changed,
        ):
            signal.connect(self._schedule_refresh)

    @property
    def operations(self) -> SceneRemoteOperations:
        return SceneRemoteOperations(
            self._state, self._execute, self._preview.hub if self._preview is not None else None
        )

    def set_active(self, active: bool) -> None:
        if self._active == active:
            return
        self._active = active
        if active:
            self._refresh()
        else:
            self._refresh_timer.stop()
            self.abort_pending_commands()
            if self._preview is not None:
                self._preview.stop()

    def abort_pending_commands(self) -> None:
        self._bridge.abort_pending()

    @Slot()
    def _schedule_refresh(self) -> None:
        if self._active and not self._refresh_timer.isActive():
            self._refresh_timer.start(0)

    @Slot()
    def _refresh(self) -> None:
        previous_profile_id = self._profile_id
        self._profile_id = self._runtime.workspace.active_collection.id
        if self._profile_id != previous_profile_id:
            self._context_id = str(uuid4())
        snapshot = self._build_snapshot()
        if self._preview is not None:
            self._preview.set_context(
                self._context_id,
                tuple(scene_id for scene_id, _ in snapshot.scenes),
                snapshot.engine_status == "ready",
            )
        if self._state.update(snapshot):
            self.snapshot_updated.emit()

    def _build_snapshot(self) -> RemoteScenesSnapshot:
        runtime = self._runtime
        recording = self._recording
        state = recording.state
        camera_enabled = runtime.program_output_enabled
        routing_ready = runtime.native_window_routing_ready and not runtime.hydration_in_progress
        engine_status = self._engine_status(routing_ready)
        camera_health = runtime.output_health(BusId.VIRTUAL_CAMERA).status
        can_toggle_camera = routing_ready and state.status not in _RECORDING_TRANSITIONS
        return RemoteScenesSnapshot(
            context_id=self._context_id,
            revision=0,
            engine_status=engine_status,
            preview_enabled=self._preview is not None,
            scenes=tuple(
                (scene.id, public_title(scene.name, scene.id)) for scene in runtime.document.scenes
            ),
            projection=self._output(BusId.MEDIA_WINDOWS, routing_ready),
            virtual_camera=VirtualCameraSnapshot(
                self._output(BusId.VIRTUAL_CAMERA, routing_ready and camera_enabled),
                camera_enabled,
                camera_health.value,
                can_toggle_camera,
            ),
            recording=SceneRecordingSnapshot(
                status=state.status.value,
                supported=recording.supported,
                can_start=(
                    routing_ready and camera_enabled and recording.supported and not state.busy
                ),
                can_stop=state.can_stop,
                started_at_epoch_ms=(
                    None
                    if state.started_at_monotonic is None or not state.busy
                    else int(self._epoch_offset_ms + state.started_at_monotonic * 1000)
                ),
                error_code="recording_failed"
                if state.status is ProgramRecordingStatus.FAILED
                else None,
                started_at_monotonic=state.started_at_monotonic if state.busy else None,
            ),
        )

    def _engine_status(self, routing_ready: bool) -> str:
        runtime = self._runtime
        if runtime.hydration_in_progress:
            return "preparing"
        if runtime.last_engine_error_code:
            return "failed"
        if routing_ready:
            return "ready"
        return "preparing" if runtime.engine_configured else "unavailable"

    def _output(self, bus_id: BusId, can_select: bool) -> SceneOutputSnapshot:
        return SceneOutputSnapshot(
            self._runtime.desired_scene(bus_id),
            self._runtime.applied_scene(bus_id),
            can_select,
        )

    async def _execute(
        self, command: SceneCommand, authorized: Callable[[], bool]
    ) -> CommandError | None:
        return await self._bridge.execute(_AuthorizedCommand(command, authorized))

    def _execute_command(self, request: _AuthorizedCommand) -> CommandError | None:
        if not self._active or not request.authorized():
            return CommandError(CommandErrorCode.UNAVAILABLE, "Scene controls are unavailable.")
        # Include local changes whose snapshot publication was coalesced.
        self._refresh()
        command = request.command
        stale = self._state.validate_preconditions(command)
        if stale is not None:
            return stale
        try:
            return self._apply(command, self._state.snapshot())
        finally:
            self._refresh()

    def _apply(self, command: SceneCommand, snapshot: RemoteScenesSnapshot) -> CommandError | None:
        if isinstance(command, SelectSceneCommand):
            return self._select_scene(command, snapshot)
        if isinstance(command, SetVirtualCameraCommand):
            return self._set_virtual_camera(command, snapshot)
        if command.type is SceneCommandType.START_RECORDING and snapshot.recording.can_start:
            if self._recording.start() is not None:
                return None
            return CommandError(CommandErrorCode.FAILED, "Recording could not be started.")
        if command.type is SceneCommandType.STOP_RECORDING and snapshot.recording.can_stop:
            if self._recording.stop() is not None:
                return None
            return CommandError(CommandErrorCode.FAILED, "Recording could not be stopped.")
        return CommandError(CommandErrorCode.BLOCKED, "The recording cannot be changed now.")

    def _select_scene(
        self, command: SelectSceneCommand, snapshot: RemoteScenesSnapshot
    ) -> CommandError | None:
        output = (
            snapshot.projection
            if command.output is SceneOutput.PROJECTION
            else snapshot.virtual_camera.output
        )
        if not output.can_select:
            return CommandError(CommandErrorCode.BLOCKED, "The scene output is unavailable.")
        if all(scene_id != command.scene_id for scene_id, _ in snapshot.scenes):
            return CommandError(CommandErrorCode.NOT_FOUND, "The scene is unavailable.")
        self._runtime.select_scene(_OUTPUT_BUSES[command.output], command.scene_id)
        return None

    def _set_virtual_camera(
        self, command: SetVirtualCameraCommand, snapshot: RemoteScenesSnapshot
    ) -> CommandError | None:
        if not snapshot.virtual_camera.can_toggle:
            return CommandError(
                CommandErrorCode.BLOCKED, "The virtual camera cannot be changed now."
            )
        if (
            not command.enabled
            and snapshot.recording.status == ProgramRecordingStatus.RECORDING.value
            and not command.confirm_stop
        ):
            return CommandError(CommandErrorCode.BLOCKED, "Confirm before stopping the recording.")
        self._runtime.set_output_enabled(BusId.VIRTUAL_CAMERA, command.enabled)
        return None
