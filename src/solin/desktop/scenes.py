"""Qt Quick presentation for the active profile's scene list."""

from __future__ import annotations

import logging
from collections.abc import Callable

from PySide6.QtCore import QCoreApplication, QObject, Property, Signal, Slot

from solin.controllers.scene_runtime_controller import ProjectionStateSource, SceneRuntimeController
from solin.core.foundation.runtime_paths import ProfilePaths
from solin.core.projection.application import ProjectionSession
from solin.core.scenes.application import SceneOperationError
from solin.core.scenes.collections import SceneCollectionError
from solin.core.scenes.engine import SceneEngine
from solin.core.scenes.model import (
    DELIVERY_BUSES,
    BusId,
    SceneDefinition,
    SceneDocumentError,
    TransitionKind,
    TransitionSpec,
)
from solin.core.scenes.presets import SceneSeedNames
from solin.core.scenes.repository import SceneRepositoryError
from solin.core.scenes.workspace import SceneWorkspaceOperationError, SceneWorkspaceService
from solin.ui.qml.scenes_models import SceneListModel
from solin.ui.scene_engine_status import scene_engine_error_summary

log = logging.getLogger(__name__)

_SAVE_FAILED = "The scene configuration could not be saved."
_TAKE_FAILED = "The live scene state could not be saved."
_REPLACEMENT_REQUIRED = "Choose which scene should replace the live scene."
_UNAVAILABLE = "Scene engine unavailable"
_PREPARING = "Preparing scenes…"
_STARTING = "Starting scene engine…"
_TRANSITION_INVALID = "Choose a valid transition and duration."


def _translate(source: str) -> str:
    return QCoreApplication.translate("ScenesBridge", source)


def create_scenes_page_model(
    paths: ProfilePaths,
    *,
    seed_names: SceneSeedNames,
    parent: QObject,
    projection: ProjectionStateSource | None = None,
    engine: SceneEngine | None = None,
) -> ScenesPageModel:
    """Open profile storage and own its runtime. The host configures and starts outputs."""
    try:
        workspace = SceneWorkspaceService(paths, seed_names=seed_names)
    except (OSError, SceneDocumentError, SceneCollectionError, SceneRepositoryError):
        log.exception("Could not open the scene workspace")
        return ScenesPageModel(None, parent=parent)
    try:
        runtime = SceneRuntimeController(
            workspace,
            projection if projection is not None else ProjectionSession(),
            engine=engine,
        )
    except BaseException:  # noqa: BLE001 - release the opened workspace if startup is interrupted
        workspace.close()
        raise
    model = ScenesPageModel(runtime, parent=parent)
    runtime.setParent(model)
    return model


class ScenesPageModel(QObject):
    listChanged = Signal()
    selectionChanged = Signal()
    obsChanged = Signal()
    feedbackChanged = Signal()

    def __init__(self, runtime: SceneRuntimeController | None, *, parent: QObject) -> None:
        super().__init__(parent)
        self._runtime = runtime
        self._rows = SceneListModel(self)
        self._selected_id = ""
        self._feedback = ""
        if runtime is not None:
            runtime.document_changed.connect(self._refresh_list)
            runtime.applied_scenes_changed.connect(self._refresh_list)
            runtime.runtime_changed.connect(self._refresh_list)
            runtime.operational_state_changed.connect(self.obsChanged)
        self._refresh_list()

    @property
    def runtime_controller(self) -> SceneRuntimeController | None:
        return self._runtime

    def close(self) -> None:
        """Stop an owned runtime and flush its profile storage on the GUI thread."""
        if self._runtime is not None and self._runtime.parent() is self:
            self._runtime.close()

    @Property(QObject, constant=True)
    def scenes(self) -> SceneListModel:
        return self._rows

    @Property(bool, constant=True)
    def available(self) -> bool:
        return self._runtime is not None

    @Property(str, notify=selectionChanged)
    def selectedSceneId(self) -> str:
        return self._selected_id

    @Property(bool, notify=listChanged)
    def canUndo(self) -> bool:
        return self._runtime is not None and self._runtime.documents.can_undo

    @Property(bool, notify=listChanged)
    def canRedo(self) -> bool:
        return self._runtime is not None and self._runtime.documents.can_redo

    @Property(bool, constant=True)
    def obsAvailable(self) -> bool:
        return self._runtime is not None and self._runtime.engine_configured

    @Property(bool, notify=obsChanged)
    def obsReady(self) -> bool:
        runtime = self._runtime
        return (
            runtime is not None
            and runtime.native_window_routing_ready
            and not runtime.hydration_in_progress
        )

    @Property(str, notify=obsChanged)
    def obsStatus(self) -> str:
        runtime = self._runtime
        if runtime is None or not runtime.engine_configured:
            return _translate(_UNAVAILABLE)
        if runtime.last_engine_error_code:
            return scene_engine_error_summary(runtime.last_engine_error_code)
        if runtime.hydration_in_progress:
            return _translate(_PREPARING)
        return "" if self.obsReady else _translate(_STARTING)

    @Property(str, notify=feedbackChanged)
    def feedback(self) -> str:
        return _translate(self._feedback) if self._feedback else ""

    @Slot()
    def retranslate(self) -> None:
        self.feedbackChanged.emit()
        self.obsChanged.emit()

    @Slot()
    def clearFeedback(self) -> None:
        self._set_feedback("")

    @Slot(str)
    def selectScene(self, scene_id: str) -> None:
        if self._runtime is not None and self._scene_index(scene_id) >= 0:
            self._select(scene_id)

    @Slot(str, result=bool)
    def createScene(self, name: str) -> bool:
        def create(runtime: SceneRuntimeController) -> None:
            document = runtime.documents.create_scene(name.strip())
            self._select(document.scenes[-1].id)

        return self._apply(create)

    @Slot(str, str, result=bool)
    def renameScene(self, scene_id: str, name: str) -> bool:
        return self._apply(lambda runtime: runtime.documents.rename_scene(scene_id, name.strip()))

    @Slot(str, result=bool)
    def duplicateScene(self, scene_id: str) -> bool:
        def duplicate(runtime: SceneRuntimeController) -> None:
            name = self._require_scene(runtime, scene_id).name
            document = runtime.documents.duplicate_scene(
                scene_id,
                name=_translate("%1 copy").replace("%1", name),
            )
            self._select(document.scenes[-1].id)

        return self._apply(duplicate)

    @Slot(str, int, result=bool)
    def moveScene(self, scene_id: str, direction: int) -> bool:
        def move(runtime: SceneRuntimeController) -> None:
            index = self._scene_index(scene_id)
            if direction not in (-1, 1) or index < 0:
                raise IndexError("Invalid scene move")
            runtime.documents.reorder_scene(scene_id, index + direction)

        return self._apply(move)

    @Slot(str, str, result=bool)
    def deleteScene(self, scene_id: str, replacement_id: str) -> bool:
        runtime = self._runtime
        index = self._scene_index(scene_id)
        if runtime is None or index < 0 or len(runtime.document.scenes) <= 1:
            self._set_feedback(_SAVE_FAILED)
            return False
        live = runtime.program_scene_is_live(scene_id)
        if live and not replacement_id:
            self._set_feedback(_REPLACEMENT_REQUIRED)
            return False

        def delete(controller: SceneRuntimeController) -> None:
            if live:
                self._require_scene(controller, replacement_id)
            document = controller.delete_scene(
                scene_id,
                live_replacement_scene_id=(replacement_id or None) if live else None,
            )
            if deleting_selection:
                fallback = document.scenes[min(index, len(document.scenes) - 1)].id
                self._select(replacement_id if live else fallback)

        deleting_selection = self._selected_id == scene_id
        return self._apply(delete)

    @Slot(str, result=bool)
    def requiresReplacement(self, scene_id: str) -> bool:
        runtime = self._runtime
        return (
            runtime is not None
            and self._scene_index(scene_id) >= 0
            and runtime.program_scene_is_live(scene_id)
        )

    @Slot(str, result="QVariantList")
    def replacementScenes(self, scene_id: str) -> list[dict[str, str]]:
        if self._runtime is None:
            return []
        return [
            {"id": scene.id, "name": scene.name}
            for scene in self._runtime.document.scenes
            if scene.id != scene_id
        ]

    @Slot(str, bool, result=bool)
    def setMediaScene(self, scene_id: str, enabled: bool) -> bool:
        def set_media(runtime: SceneRuntimeController) -> None:
            self._require_scene(runtime, scene_id)
            if enabled or runtime.documents.program_media_scene_id == scene_id:
                runtime.documents.set_program_media_scene(scene_id if enabled else None)

        return self._apply(set_media)

    @Slot(str, result="QVariantMap")
    def sceneTransition(self, scene_id: str) -> dict[str, str | int]:
        runtime = self._runtime
        if runtime is None or self._scene_index(scene_id) < 0:
            return {}
        policy = runtime.document.transition_policy
        override = policy.override_for(scene_id)
        return {
            "kind": override.kind.value if override is not None else "",
            "duration": (override or policy.default).duration_ms
            or policy.default.duration_ms
            or 350,
        }

    @Slot(str, str, int, result=bool)
    def setSceneTransition(self, scene_id: str, kind: str, duration: int) -> bool:
        spec = None
        if kind:
            try:
                transition = TransitionKind(kind)
                spec = TransitionSpec(
                    transition, 0 if transition is TransitionKind.CUT else duration
                )
            except ValueError:
                self._set_feedback(_TRANSITION_INVALID)
                return False
        return self._apply(
            lambda runtime: runtime.documents.set_scene_transition_override(scene_id, spec)
        )

    @Slot(result=bool)
    def undo(self) -> bool:
        return self._apply(lambda runtime: runtime.documents.undo())

    @Slot(result=bool)
    def redo(self) -> bool:
        return self._apply(lambda runtime: runtime.documents.redo())

    @Property("QVariantList", notify=obsChanged)
    def takeOutputs(self) -> list[str]:
        runtime = self._runtime
        if runtime is None or not self.obsReady:
            return []
        return [bus.value for bus in DELIVERY_BUSES if runtime.runtime.state.output(bus).enabled]

    @Slot(str, str, result=bool)
    def takeScene(self, scene_id: str, output_id: str) -> bool:
        if output_id not in self.takeOutputs:
            self._set_feedback(
                (_TAKE_FAILED if self.obsReady else _PREPARING)
                if self.obsAvailable
                else _UNAVAILABLE
            )
            return False

        def take(runtime: SceneRuntimeController) -> None:
            self._require_scene(runtime, scene_id)
            runtime.select_scene(BusId(output_id), scene_id)

        return self._apply(take, failure=_TAKE_FAILED)

    def _apply(
        self,
        operation: Callable[[SceneRuntimeController], object],
        *,
        failure: str = _SAVE_FAILED,
    ) -> bool:
        if self._runtime is None:
            return False
        try:
            operation(self._runtime)
        except (IndexError, SceneDocumentError, SceneOperationError):
            self._set_feedback(failure)
            return False
        except (OSError, SceneRepositoryError, SceneWorkspaceOperationError):
            log.exception("Could not update the scene workspace")
            self._set_feedback(failure)
            return False
        self.clearFeedback()
        return True

    def _scene_index(self, scene_id: str) -> int:
        if self._runtime is None:
            return -1
        return next(
            (
                index
                for index, scene in enumerate(self._runtime.document.scenes)
                if scene.id == scene_id
            ),
            -1,
        )

    @staticmethod
    def _require_scene(runtime: SceneRuntimeController, scene_id: str) -> SceneDefinition:
        try:
            return runtime.document.scene(scene_id)
        except StopIteration as error:
            raise SceneOperationError("Scene no longer exists") from error

    def _select(self, scene_id: str) -> None:
        if self._selected_id != scene_id:
            self._selected_id = scene_id
            self.selectionChanged.emit()

    def _set_feedback(self, source: str) -> None:
        if self._feedback != source:
            self._feedback = source
            self.feedbackChanged.emit()

    @Slot()
    def _refresh_list(self) -> None:
        runtime = self._runtime
        if runtime is not None:
            scenes = runtime.document.scenes
            applied = {
                runtime.applied_scene(bus)
                for bus in DELIVERY_BUSES
                if runtime.runtime.state.output(bus).enabled
            }
            media_id = runtime.documents.program_media_scene_id
            self._rows.replace_items(
                [
                    {
                        "id": scene.id,
                        "name": scene.name,
                        "media": media_id == scene.id,
                        "live": scene.id in applied,
                    }
                    for scene in scenes
                ]
            )
            if self._scene_index(self._selected_id) < 0:
                self._select(scenes[0].id)
        self.listChanged.emit()
        self.obsChanged.emit()
