"""Present a generated PNG through the Qt Quick desktop's shared Program."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from concurrent.futures import Future
from dataclasses import dataclass
from weakref import ref

from PySide6.QtCore import QCoreApplication, QMetaObject, QObject, Property, QThread, QTimer, Qt, Signal, Slot
from PySide6.QtGui import QImage

from solin.controllers.content_frame_ingress_controller import ContentFrameIngressController
from solin.controllers.scene_runtime_controller import SceneRuntimeController
from solin.controllers.shared_memory_preview_egress import SharedMemoryPreviewEgressController
from solin.core.projection.application import ProjectionSession
from solin.core.projection.result import ProjectionResult, ProjectionResultStatus
from solin.core.scenes.composition import scene_uses_content_source
from solin.core.scenes.engine import DEFAULT_ENGINE_STARTUP_DEADLINE_MS, SceneEngineCapabilities
from solin.core.scenes.model import BusId

log = logging.getLogger(__name__)
_ROUTING_TIMEOUT_MS = DEFAULT_ENGINE_STARTUP_DEADLINE_MS + 10_000


@dataclass(eq=False, slots=True)
class _Presentation:
    session_id: int
    epoch: int
    submitted: bool = False
    engine_was_ready: bool = False
    received_readback: bool = False


class ImageProjection(QObject):
    """Own one generated-image presentation on the shared GUI-thread session.

    Compose with the runtime, ingress, Program readback and idempotent starter
    already used by the Browser. The caller owns them and closes this command
    first. Acceptance means queued to ingress. ``routed`` requires the selected
    Content scene and a Program readback sample. Samples carry no content epoch.
    """

    stateChanged = Signal()
    _startup_finished = Signal(object)

    def __init__(
        self,
        session: ProjectionSession,
        runtime: SceneRuntimeController,
        ingress: ContentFrameIngressController,
        program_egress: SharedMemoryPreviewEgressController,
        start_program: Callable[[], Future[SceneEngineCapabilities]],
        parent: QObject | None = None,
    ) -> None:
        if not QThread.isMainThread() or any(
            member.thread() != QThread.currentThread() for member in (runtime, ingress, program_egress)
        ):
            raise RuntimeError("ImageProjection requires the Program services on the main Qt thread")
        super().__init__(parent)
        self._session = session
        self._runtime = runtime
        self._ingress = ingress
        self._program_egress = program_egress
        self._start_program = start_program
        self._presentation: _Presentation | None = None
        self._startup: Future[SceneEngineCapabilities] | None = None
        self._readback_connection: QMetaObject.Connection | None = None
        self._requesting = False
        self._request_cancelled = False
        self._closed = False
        self._state, self._error = "idle", ""
        self._blank = QImage(1, 1, QImage.Format.Format_ARGB32)
        self._blank.fill(Qt.GlobalColor.transparent)
        self._deadline = QTimer(self, singleShot=True, interval=_ROUTING_TIMEOUT_MS)
        self._deadline.timeout.connect(self._timed_out)
        self._startup_finished.connect(self._finish_startup, Qt.ConnectionType.QueuedConnection)
        self._unsubscribe = session.subscribe(self._session_changed)
        self._connections = [
            signal.connect(self._refresh)
            for signal in (
                runtime.operational_state_changed,
                runtime.desired_scenes_changed,
                runtime.applied_scenes_changed,
                runtime.document_changed,
                runtime.content_ingress_demand_changed,
                ingress.descriptor_changed,
            )
        ]
        self._connections.append(program_egress.descriptor_changed.connect(self._egress_changed))

    @Property(str, notify=stateChanged)
    def state(self) -> str:
        return self._state

    @Property(str, notify=stateChanged)
    def errorCode(self) -> str:
        return self._error

    @Property(bool, notify=stateChanged)
    def active(self) -> bool:
        return self._state in {"starting", "waiting", "hidden", "routed"}

    def start(
        self, title: str, data: bytes, metadata: Mapping[str, str] | None = None,
    ) -> ProjectionResult:
        """Accept one PNG for the idle slot, or replace this command's own still."""
        self._require_gui_thread()
        if self._closed or not self._channels_available():
            return self._reject("unavailable")
        if self._requesting or (self._session.has_active_projection() and not self._owns_presentation()):
            return self._reject("busy")
        image = QImage.fromData(data, "PNG")
        if image.isNull():
            return self._reject("invalid")

        self._requesting = True
        self._request_cancelled = False
        try:
            return self._submit(title, data, metadata or {}, image)
        finally:
            self._requesting = False

    @Slot()
    def stop(self) -> None:
        """Retire only this producer's epoch, keeping Program and its consumers alive."""
        self._require_gui_thread()
        if self._requesting:
            self._request_cancelled = True
        self._retire("idle")

    def close(self) -> None:
        self._require_gui_thread()
        if self._closed:
            return
        self._closed = True
        self._unsubscribe()
        for connection in self._connections:
            QObject.disconnect(connection)
        self.stop()

    def _submit(
        self, title: str, data: bytes, metadata: Mapping[str, str], image: QImage,
    ) -> ProjectionResult:
        session = self._session
        previous = self._presentation
        session_id, epoch = session.session_id, session.presentation_session_id
        try:
            startup = self._start_program()
        except (OSError, RuntimeError):
            log.warning("Could not start Program for generated image", exc_info=True)
            return self._reject("unavailable")
        if self._request_cancelled:
            return ProjectionResult(ProjectionResultStatus.FAILED)
        if self._closed or not self._channels_available() or _startup_failed(startup):
            return self._reject("unavailable")
        if (
            self._presentation is not previous
            or (session.session_id, session.presentation_session_id) != (session_id, epoch)
            or (session.has_active_projection() and not self._owns_presentation())
        ):
            return self._reject("busy")

        self._watch_startup(startup)
        self._deadline.stop()
        self._disconnect_readback()
        presentation = _Presentation(session_id + 1, epoch + 1)
        self._presentation = presentation
        state = {
            "type": "image", "title": title, "data": data,
            "generated_kind": metadata.get("generated_kind") or "generated",
        }
        if fingerprint := metadata.get("fingerprint"):
            state["fingerprint"] = fingerprint
        session.set_state(state)
        # Session observers run synchronously and can stop this request or claim
        # the slot themselves before we have submitted any pixels.
        if self._presentation is not presentation or not self._owns_presentation():
            return self._reject("busy" if session.has_active_projection() else "unavailable")
        if not self._channels_available():
            self._retire("error", "unavailable")
            return self._reject("unavailable")
        self._ingress.begin_presentation(presentation.epoch)
        self._ingress.submit_frame(image)
        presentation.submitted = True
        self._refresh()
        return ProjectionResult(ProjectionResultStatus.ACCEPTED)

    def _watch_startup(self, startup: Future[SceneEngineCapabilities]) -> None:
        if self._startup is startup:
            return
        self._startup = startup
        owner = ref(self)

        def finished(future: Future[SceneEngineCapabilities]) -> None:
            command = owner()
            if command is not None and not command._closed:
                try:
                    command._startup_finished.emit(future)
                except RuntimeError:
                    log.debug("Image projection was destroyed during Program startup")

        startup.add_done_callback(finished)

    @Slot(object)
    def _finish_startup(self, startup: Future[SceneEngineCapabilities]) -> None:
        if self._presentation is not None and startup is self._startup and _startup_failed(startup):
            self._retire("error", "unavailable")

    def _owns_presentation(self) -> bool:
        current = self._presentation
        session = self._session
        return bool(
            current is not None and session.state_type == "image"
            and current.session_id == session.session_id
            and current.epoch == session.presentation_session_id
        )

    def _session_changed(self) -> None:
        if self._presentation is not None and not self._owns_presentation():
            self._retire("idle")

    def _channels_available(self) -> bool:
        return self._ingress.descriptor is not None and self._program_egress.descriptor is not None

    @Slot()
    def _refresh(self) -> None:
        current = self._presentation
        if current is None or not current.submitted or not self._owns_presentation():
            return
        runtime = self._runtime
        if not self._channels_available() or (current.engine_was_ready and not runtime.engine_ready):
            self._retire("error", "unavailable")
            return
        current.engine_was_ready = runtime.engine_ready
        bus = BusId.VIRTUAL_CAMERA
        desired = runtime.desired_scene(bus)
        if not runtime.native_window_routing_ready:
            state = "starting"
        elif not scene_uses_content_source(runtime.document, desired):
            state = "hidden"
        elif runtime.applied_scene(bus) != desired or not self._ingress.enabled:
            state = "waiting"
        else:
            self._check_readback(current)
            return
        current.received_readback = False
        self._disconnect_readback()
        self._update_routing(state)

    def _check_readback(self, current: _Presentation) -> None:
        if current.received_readback:
            self._disconnect_readback()
            self._update_routing("routed")
            return
        if self._readback_connection is None:
            self._readback_connection = self._program_egress.frame_ready.connect(self._on_readback)
        self._update_routing("waiting")

    def _update_routing(self, state: str) -> None:
        if state in {"hidden", "routed"}:
            self._deadline.stop()
        elif not self._deadline.isActive():
            self._deadline.start()
        self._set_state(state)

    @Slot(object)
    def _on_readback(self, _image: object) -> None:
        current = self._presentation
        if current is not None and self._readback_connection is not None:
            current.received_readback = True
            self._refresh()

    @Slot(object)
    def _egress_changed(self, _descriptor: object) -> None:
        self._disconnect_readback()
        if self._presentation is not None:
            self._presentation.received_readback = False
        self._refresh()

    def _disconnect_readback(self) -> None:
        connection, self._readback_connection = self._readback_connection, None
        if connection is not None:
            QObject.disconnect(connection)

    @Slot()
    def _timed_out(self) -> None:
        if self._presentation is not None:
            self._retire("error", "notReady")

    def _retire(self, state: str, error: str = "") -> None:
        owns = self._owns_presentation()
        current, self._presentation = self._presentation, None
        self._deadline.stop()
        self._disconnect_readback()
        if current is not None:
            session = self._session
            idle_epoch = session.presentation_session_id + int(owns)
            if owns:
                session.reset_state()
            if (
                idle_epoch > current.epoch and idle_epoch == session.presentation_session_id
                and not session.has_active_projection()
            ):
                self._ingress.begin_presentation(idle_epoch)
                self._ingress.submit_frame(self._blank)
        if self._presentation is None:
            self._set_state(state, error)

    def _reject(self, error: str) -> ProjectionResult:
        if self._presentation is None and not self._closed:
            self._set_state("error", error)
        translate = QCoreApplication.translate
        if error == "busy":
            return ProjectionResult(ProjectionResultStatus.BLOCKED)
        if error == "invalid":
            return ProjectionResult(ProjectionResultStatus.INVALID)
        return ProjectionResult(
            ProjectionResultStatus.FAILED,
            translate("TalkThemeEditorWidget", "Projection is not ready yet."),
        )

    def _set_state(self, state: str, error: str = "") -> None:
        if (self._state, self._error) != (state, error):
            self._state, self._error = state, error
            self.stateChanged.emit()

    def _require_gui_thread(self) -> None:
        if self.thread() != QThread.currentThread():
            raise RuntimeError("ImageProjection requires the main Qt thread")


def _startup_failed(startup: Future[SceneEngineCapabilities]) -> bool:
    return startup.done() and (startup.cancelled() or startup.exception() is not None)
