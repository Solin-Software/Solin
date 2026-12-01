"""Compose the Qt Quick desktop's Program transport around its scene runtime."""

from __future__ import annotations

import logging
from collections.abc import Callable
from concurrent.futures import Future
from contextlib import ExitStack
from weakref import ref

from PySide6.QtCore import QMetaObject, QObject, Property, QSize, QThread, QTimer, Qt, Signal, Slot
from shiboken6 import isValid

from solin.controllers.content_frame_ingress_controller import ContentFrameIngressController
from solin.controllers.scene_runtime_controller import SceneRuntimeController
from solin.controllers.shared_memory_preview_egress import SharedMemoryPreviewEgressController
from solin.core.projection.application import ProjectionSession
from solin.core.scenes.composition import scene_uses_content_source
from solin.core.scenes.engine import DEFAULT_ENGINE_STARTUP_DEADLINE_MS, SceneEngineCapabilities
from solin.core.scenes.model import BusId
from solin.desktop.browser_projection import BrowserProjection
from solin.desktop.image_projection import ImageProjection


log = logging.getLogger(__name__)
_PROJECTION_START_TIMEOUT_MS = DEFAULT_ENGINE_STARTUP_DEADLINE_MS + 10_000


class BrowserProgramCommand(QObject):
    """Start the Program on demand and track the selected tab independently of its header."""

    stateChanged = Signal()
    _startup_finished = Signal(object)

    def __init__(
        self,
        session: ProjectionSession,
        runtime: SceneRuntimeController,
        ingress: ContentFrameIngressController,
        egress: SharedMemoryPreviewEgressController,
        projection: BrowserProjection,
        start_program: Callable[[], Future[SceneEngineCapabilities]],
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self._session = session
        self._runtime = runtime
        self._ingress = ingress
        self._egress = egress
        self._projection = projection
        self._start_program = start_program
        self._closed = False
        self._source: QObject | None = None
        self._source_destroyed: QMetaObject.Connection | None = None
        self._attaching = False
        self._attached = False
        self._received_program = False
        self._awaiting_readback = False
        self._startup: Future[SceneEngineCapabilities] | None = None
        self._state, self._error = "idle", ""
        self._deadline = QTimer(self, singleShot=True, interval=_PROJECTION_START_TIMEOUT_MS)
        self._deadline.timeout.connect(self._timed_out)
        self._connections = [
            runtime.operational_state_changed.connect(self._refresh),
            runtime.applied_scenes_changed.connect(self._refresh),
            runtime.document_changed.connect(self._refresh),
            egress.frame_ready.connect(self._program_frame),
            egress.descriptor_changed.connect(self._channel_changed),
            ingress.descriptor_changed.connect(self._refresh),
            projection.stateChanged.connect(self._refresh),
            projection.failed.connect(self._output_failed),
        ]
        self._startup_finished.connect(self._finish_startup, Qt.ConnectionType.QueuedConnection)

    @Property(str, notify=stateChanged)
    def state(self) -> str:
        return self._state

    @Property(str, notify=stateChanged)
    def errorCode(self) -> str:
        return self._error

    @Slot(QObject, result=bool)
    def start(self, browser: QObject | None) -> bool:
        """Queue a tab request. A true result acknowledges the request, not delivery."""
        if (
            self._closed
            or self._source is not None
            or self._projection.running
            or browser is None
            or not isValid(browser)
            or browser.thread() != self.thread()
        ):
            return False
        if self._session.has_active_projection():
            self._set_state("error", "busy")
            return False
        if self._ingress.descriptor is None or self._egress.descriptor is None:
            self._set_state("error", "unavailable")
            return False

        self._source = browser
        self._source_destroyed = browser.destroyed.connect(self.stop)
        self._deadline.start()
        self._set_state("starting")
        if self._source is not browser:
            return False
        try:
            startup = self._start_program()
        except (OSError, RuntimeError):
            log.warning("Could not start the Program engine", exc_info=True)
            self._fail("unavailable")
            return False
        if self._startup is not startup:
            self._startup = startup
            owner = ref(self)

            def completed(result: Future[SceneEngineCapabilities]) -> None:
                if (command := owner()) is not None and not command._closed:
                    command._startup_finished.emit(result)

            startup.add_done_callback(completed)
        self._refresh()
        return self._source is browser

    @Slot()
    def stop(self) -> None:
        """Cancel a pending request or retire its tab while keeping Program available."""
        self._clear_source()
        self._projection.stop()
        self._set_state("idle")

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for connection in self._connections:
            QObject.disconnect(connection)
        self.stop()

    def _set_state(self, state: str, error: str = "") -> None:
        if (self._state, self._error) != (state, error):
            self._state, self._error = state, error
            self.stateChanged.emit()

    def _clear_source(self) -> None:
        self._deadline.stop()
        self._source = None
        self._attached = False
        self._awaiting_readback = False
        if self._source_destroyed is not None:
            QObject.disconnect(self._source_destroyed)
            self._source_destroyed = None

    def _fail(self, error: str) -> None:
        self._clear_source()
        self._projection.stop()
        self._set_state("error", error)

    @Slot(object)
    def _finish_startup(self, result: Future[SceneEngineCapabilities]) -> None:
        if self._source is not None and result is self._startup and not self._runtime.engine_ready:
            if result.cancelled() or result.exception() is not None:
                self._fail("unavailable")

    @Slot(object)
    def _channel_changed(self, _descriptor: object) -> None:
        self._received_program = False
        self._refresh()

    @Slot(object)
    def _program_frame(self, _frame: object) -> None:
        if not self._received_program:
            self._received_program = True
            self._refresh()
        elif self._awaiting_readback:
            self._awaiting_readback = False
            self._deadline.stop()
            self._set_state("live")

    @Slot(str)
    def _output_failed(self, _details: str) -> None:
        if self._source is not None:
            self._fail("unavailable")

    @Slot()
    def _timed_out(self) -> None:
        if self._source is not None:
            self._fail("notReady")

    @Slot()
    def _refresh(self) -> None:
        runtime = self._runtime
        if not runtime.engine_ready:
            self._received_program = False
        if self._closed or self._source is None or self._attaching:
            return
        if self._egress.descriptor is None:
            self._fail("unavailable")
            return
        if self._projection.running:
            self._refresh_active()
            return
        if self._attached:
            self.stop()
            return
        if self._ingress.descriptor is None:
            self._fail("unavailable")
            return
        if self._startup is not None and self._startup.done():
            self._finish_startup(self._startup)
            if self._source is None:
                return
        if not runtime.native_window_routing_ready or not self._received_program:
            return
        if self._session.has_active_projection():
            self._fail("busy")
            return
        self._attaching = True
        try:
            attached = self._projection.start(self._source)
        finally:
            self._attaching = False
        if self._source is None:
            return
        if attached:
            self._attached = True
            self._refresh_active()
        else:
            self._fail("unavailable")

    def _refresh_active(self) -> None:
        runtime = self._runtime
        bus = BusId.VIRTUAL_CAMERA
        applied = runtime.applied_scene(bus)
        if (
            self._projection.projecting
            and self._received_program
            and self._ingress.descriptor is not None
            and applied == runtime.desired_scene(bus)
            and applied is not None
            and scene_uses_content_source(runtime.document, applied)
        ):
            if self._state != "live":
                self._awaiting_readback = True
                self._set_state("waiting")
        else:
            self._awaiting_readback = False
            self._set_state("waiting")


class DesktopOutputs:
    """Own the browser publisher and Program channels for one desktop profile."""

    def __init__(
        self,
        session: ProjectionSession,
        scene_runtime: SceneRuntimeController,
        *,
        parent: QObject,
        canvas: QSize,
        readback: QSize,
    ) -> None:
        self._scene_runtime = scene_runtime
        self._startup: Future[SceneEngineCapabilities] | None = None
        self._closed = False

        with ExitStack() as cleanup:
            self.content_ingress = ContentFrameIngressController(
                parent, canvas_width=canvas.width(), canvas_height=canvas.height()
            )
            cleanup.callback(self.content_ingress.close)
            content_descriptor = self.content_ingress.descriptor
            if content_descriptor is None:
                raise OSError("Could not allocate the Program content channel")
            self.program_egress = SharedMemoryPreviewEgressController(
                readback.width(), readback.height(), parent, channel_id="solin-program"
            )
            cleanup.callback(self.program_egress.close)
            program_descriptor = self.program_egress.descriptor
            if program_descriptor is None:
                raise OSError("Could not allocate the Program readback channel")

            cleanup.callback(scene_runtime.set_content_ingress, None)
            cleanup.callback(scene_runtime.set_program_egress, None)
            for signal, slot in (
                (self.content_ingress.descriptor_changed, scene_runtime.set_content_ingress),
                (self.program_egress.descriptor_changed, scene_runtime.set_program_egress),
                (scene_runtime.content_ingress_demand_changed, self.content_ingress.set_enabled),
            ):
                cleanup.callback(QObject.disconnect, signal.connect(slot))
            scene_runtime.set_content_ingress(content_descriptor)
            scene_runtime.set_program_egress(program_descriptor)
            self.content_ingress.set_enabled(scene_runtime.content_ingress_required)

            cleanup.callback(self._stop_engine)
            self.browser_projection = BrowserProjection(session, self.content_ingress, parent)
            cleanup.callback(self.browser_projection.close)
            self.browser_command = BrowserProgramCommand(
                session,
                scene_runtime,
                self.content_ingress,
                self.program_egress,
                self.browser_projection,
                self.start,
                parent,
            )
            cleanup.callback(self.browser_command.close)
            self.image = ImageProjection(
                session, scene_runtime, self.content_ingress, self.program_egress, self.start, parent,
            )
            cleanup.callback(self.image.close)
            self._cleanup = cleanup.pop_all()

    def start(self) -> Future[SceneEngineCapabilities]:
        """Start the configured engine once. Scene readiness comes from the runtime."""
        if self._closed:
            raise RuntimeError("Desktop outputs are closed")
        if self._startup is None:
            startup = self._scene_runtime.start_engine()
            assert startup is not None  # the factory requires a configured engine
            self._startup = startup
        return self._startup

    def close(self) -> None:
        """Stop the browser and engine before releasing their shared-memory channels."""
        if self._closed:
            return
        self._closed = True
        self._cleanup.close()

    def _stop_engine(self) -> None:
        if self._startup is not None:
            self._scene_runtime.stop_engine()


def create_desktop_outputs(
    session: ProjectionSession,
    scene_runtime: SceneRuntimeController,
    *,
    parent: QObject,
) -> DesktopOutputs:
    """Attach Program to the runtime configured with the same session and a scene engine.

    Create once on the GUI thread before starting the engine. Close the returned
    outputs before destroying the QML host or closing the scene runtime.
    Scene storage and the runtime itself remain owned by the composer.
    """
    if (
        not QThread.isMainThread()
        or parent.thread() != QThread.currentThread()
        or scene_runtime.thread() != parent.thread()
    ):
        raise RuntimeError("Desktop outputs require a scene runtime and owner on the GUI thread")
    if not scene_runtime.engine_configured:
        raise ValueError("Desktop outputs require a configured scene engine")

    video = scene_runtime.document.output(BusId.VIRTUAL_CAMERA).video_format
    canvas = QSize(video.width, video.height)
    # Program monitoring uses a bounded copy of the mix to keep CPU readback cheap.
    readback = canvas.scaled(
        min(640, canvas.width()), min(360, canvas.height()), Qt.AspectRatioMode.KeepAspectRatio
    )
    return DesktopOutputs(session, scene_runtime, parent=parent, canvas=canvas, readback=readback)
