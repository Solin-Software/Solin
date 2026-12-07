"""Wire contracts and state for the authenticated Solin Scenes controls."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from enum import StrEnum
from threading import Lock
import time
from typing import TYPE_CHECKING

from ..command_gate import CommandIdempotencyGate
from ..validation import (
    JsonObject,
    payload_bool,
    payload_int,
    payload_string,
    reject_unknown_fields,
    require_identifier,
    require_nonnegative_int,
    require_uuid,
)
from .contracts import CommandError, CommandErrorCode

if TYPE_CHECKING:
    from .scene_previews import RemoteScenePreviewHub


class SceneOutput(StrEnum):
    PROJECTION = "projection"
    VIRTUAL_CAMERA = "virtual_camera"


class SceneCommandType(StrEnum):
    SELECT_SCENE = "select_scene"
    SET_VIRTUAL_CAMERA = "set_virtual_camera"
    START_RECORDING = "start_recording"
    STOP_RECORDING = "stop_recording"


@dataclass(frozen=True, slots=True)
class SceneCommand:
    command_id: str
    context_id: str
    revision: int
    type: SceneCommandType

    def __post_init__(self) -> None:
        require_uuid(self.command_id, field_name="commandId")
        require_uuid(self.context_id, field_name="contextId")
        require_nonnegative_int(self.revision, field_name="revision")

    def to_dict(self) -> JsonObject:
        return {
            "commandId": self.command_id,
            "contextId": self.context_id,
            "revision": self.revision,
            "type": self.type.value,
        }


@dataclass(frozen=True, slots=True)
class SelectSceneCommand(SceneCommand):
    scene_id: str
    output: SceneOutput

    def to_dict(self) -> JsonObject:
        payload = super(SelectSceneCommand, self).to_dict()
        payload.update(sceneId=self.scene_id, output=self.output.value)
        return payload


@dataclass(frozen=True, slots=True)
class SetVirtualCameraCommand(SceneCommand):
    enabled: bool
    confirm_stop: bool

    def to_dict(self) -> JsonObject:
        payload = super(SetVirtualCameraCommand, self).to_dict()
        payload.update(enabled=self.enabled, confirmStop=self.confirm_stop)
        return payload


def parse_scene_command(payload: Mapping[str, object]) -> SceneCommand:
    command_id = payload_string(payload, "commandId").lower()
    context_id = payload_string(payload, "contextId").lower()
    revision = payload_int(payload, "revision")
    command_type = SceneCommandType(payload_string(payload, "type"))
    common_fields = {"commandId", "contextId", "revision", "type"}
    match command_type:
        case SceneCommandType.SELECT_SCENE:
            reject_unknown_fields(payload, common_fields | {"sceneId", "output"})
            scene_id = require_identifier(payload_string(payload, "sceneId"), field_name="sceneId")
            output = SceneOutput(payload_string(payload, "output"))
            return SelectSceneCommand(
                command_id, context_id, revision, command_type, scene_id, output
            )
        case SceneCommandType.SET_VIRTUAL_CAMERA:
            reject_unknown_fields(payload, common_fields | {"enabled", "confirmStop"})
            enabled = payload.get("enabled")
            if not isinstance(enabled, bool):
                raise TypeError("enabled must be a boolean")
            confirm_stop = payload_bool(payload, "confirmStop", default=False)
            return SetVirtualCameraCommand(
                command_id, context_id, revision, command_type, enabled, confirm_stop
            )
        case _:
            reject_unknown_fields(payload, common_fields)
            return SceneCommand(command_id, context_id, revision, command_type)


@dataclass(frozen=True, slots=True)
class SceneOutputSnapshot:
    desired_scene_id: str | None
    applied_scene_id: str | None
    can_select: bool

    def to_dict(self) -> JsonObject:
        return {
            "desiredSceneId": self.desired_scene_id,
            "appliedSceneId": self.applied_scene_id,
            "canSelect": self.can_select,
        }


@dataclass(frozen=True, slots=True)
class VirtualCameraSnapshot:
    output: SceneOutputSnapshot
    enabled: bool
    health: str
    can_toggle: bool

    def to_dict(self) -> JsonObject:
        return {
            **self.output.to_dict(),
            "enabled": self.enabled,
            "health": self.health,
            "canToggle": self.can_toggle,
        }


@dataclass(frozen=True, slots=True)
class SceneRecordingSnapshot:
    status: str
    supported: bool
    can_start: bool
    can_stop: bool
    started_at_epoch_ms: int | None
    error_code: str | None
    started_at_monotonic: float | None = None

    def to_dict(self) -> JsonObject:
        started = self.started_at_monotonic
        return {
            "status": self.status,
            "supported": self.supported,
            "canStart": self.can_start,
            "canStop": self.can_stop,
            "startedAtEpochMs": self.started_at_epoch_ms,
            "elapsedMs": None
            if started is None
            else max(0, int((time.monotonic() - started) * 1000)),
            "errorCode": self.error_code,
        }


@dataclass(frozen=True, slots=True)
class RemoteScenesSnapshot:
    context_id: str
    revision: int
    engine_status: str
    preview_enabled: bool
    scenes: tuple[tuple[str, str], ...]
    projection: SceneOutputSnapshot
    virtual_camera: VirtualCameraSnapshot
    recording: SceneRecordingSnapshot

    def to_dict(self) -> JsonObject:
        return {
            "contextId": self.context_id,
            "revision": self.revision,
            "engineStatus": self.engine_status,
            "previewEnabled": self.preview_enabled,
            "scenes": [{"id": scene_id, "name": name} for scene_id, name in self.scenes],
            "outputs": {
                "projection": self.projection.to_dict(),
                "virtualCamera": self.virtual_camera.to_dict(),
            },
            "recording": self.recording.to_dict(),
        }


class RemoteScenesState:
    """One immutable snapshot exchanged between Qt and the HTTPS host."""

    def __init__(self, snapshot: RemoteScenesSnapshot) -> None:
        self._lock = Lock()
        self._snapshot = snapshot

    def snapshot(self) -> RemoteScenesSnapshot:
        with self._lock:
            return self._snapshot

    def update(self, snapshot: RemoteScenesSnapshot) -> bool:
        with self._lock:
            current = self._snapshot
            if replace(snapshot, revision=current.revision) == current:
                return False
            self._snapshot = replace(snapshot, revision=current.revision + 1)
            return True

    def validate_preconditions(self, command: SceneCommand) -> CommandError | None:
        snapshot = self.snapshot()
        if (command.context_id, command.revision) != (snapshot.context_id, snapshot.revision):
            return CommandError(CommandErrorCode.SCENES_STALE, "The scenes state has changed.")
        return None


@dataclass(frozen=True, slots=True)
class SceneCommandResult:
    command_id: str
    error: CommandError | None = None

    def to_dict(self) -> JsonObject:
        result: JsonObject = {"commandId": self.command_id, "ok": self.error is None}
        if self.error is not None:
            result["error"] = self.error.to_dict()
        return result


class SceneCommandSession(CommandIdempotencyGate[SceneCommand, CommandError, SceneCommandResult]):
    def __init__(self, state: RemoteScenesState) -> None:
        super().__init__(
            command_base_type=SceneCommand,
            error_type=CommandError,
            validate_preconditions=state.validate_preconditions,
            build_success=lambda command: SceneCommandResult(command.command_id),
            build_failure=lambda command, error: SceneCommandResult(command.command_id, error),
            conflict_error=lambda: CommandError(
                CommandErrorCode.COMMAND_ID_CONFLICT,
                "This command ID was already used for a different command.",
            ),
            in_progress_error=lambda: CommandError(
                CommandErrorCode.COMMAND_IN_PROGRESS,
                "This command is still in progress.",
                retryable=True,
            ),
            queue_full_error=lambda: CommandError(
                CommandErrorCode.UNAVAILABLE,
                "The command queue is temporarily full.",
                retryable=True,
            ),
        )


@dataclass(frozen=True, slots=True)
class SceneRemoteOperations:
    state: RemoteScenesState
    execute: Callable[[SceneCommand, Callable[[], bool]], Awaitable[CommandError | None]]
    previews: RemoteScenePreviewHub | None = None
