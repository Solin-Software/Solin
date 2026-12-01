"""Feed a SideView Quick tab into the desktop's shared Program content channel."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from PySide6.QtCore import QMetaObject, QObject, Property, QThread, Qt, Signal, SignalInstance, Slot
from PySide6.QtGui import QImage
from shiboken6 import isValid

from solin.controllers.content_frame_ingress_controller import ContentFrameIngressController
from solin.core.projection.application import ProjectionSession


log = logging.getLogger(__name__)


class _FrameOutput(Protocol):
    """Public SideView output delivering QImages as a Qt signal."""

    frameChanged: SignalInstance
    source: QObject | None
    active: bool

    def deleteLater(self) -> None: ...


def _create_frame_output(parent: QObject) -> _FrameOutput:
    from sideview import quick

    output_type = getattr(quick, "SideViewFrameOutput", None)
    if output_type is None:
        raise RuntimeError("Installed SideView does not provide Quick frame output")
    return output_type(parent)


@dataclass(eq=False, slots=True)
class _Run:
    output: _FrameOutput
    session_id: int
    epoch: int | None = None
    connections: list[QMetaObject.Connection] = field(default_factory=list)


class BrowserProjection(QObject):
    """Own one tab's Program presentation on the GUI thread.

    The composer supplies the same session and ingress used by the scene
    runtime. Call close() before closing ingress or destroying the QML engine.
    The tab, session, and ingress remain owned by their respective composers.
    """

    stateChanged = Signal()
    failed = Signal(str)

    def __init__(
        self,
        session: ProjectionSession,
        ingress: ContentFrameIngressController,
        parent: QObject | None = None,
        *,
        frame_output_factory: Callable[[QObject], _FrameOutput] = _create_frame_output,
    ) -> None:
        if not QThread.isMainThread():
            raise RuntimeError("BrowserProjection must be created on the main Qt thread")
        super().__init__(parent)
        self._session = session
        self._ingress = ingress
        self._frame_output_factory = frame_output_factory
        self._run: _Run | None = None
        self._projecting = False
        self._closed = False
        self._unsubscribe = session.subscribe(self._session_changed)
        self._blank = QImage(1, 1, QImage.Format.Format_ARGB32)
        self._blank.fill(Qt.GlobalColor.transparent)

    @Property(bool, notify=stateChanged)
    def running(self) -> bool:
        """An output is attached, possibly waiting for its first/replacement frame."""
        return self._run is not None

    @Property(bool, notify=stateChanged)
    def projecting(self) -> bool:
        """A current browser frame has reached the Program ingress."""
        return self._projecting

    @Slot(QObject, result=bool)
    def start(self, browser: QObject | None) -> bool:
        """Attach a GUI-owned SideView item if Program's content slot is available."""
        # QObject.thread() in PySide6 6.11.1 ties the thread wrapper to the
        # queried object. Destroying that object can invalidate the GUI thread.
        if (
            not QThread.isMainThread()
            or self._closed
            or self._run is not None
            or browser is None
            or not isValid(browser)
            or self._session.has_active_projection()
        ):
            return False
        run = None
        try:
            output = self._frame_output_factory(self)
            run = _Run(output, self._session.session_id)
            self._run = run
            run.connections.append(output.frameChanged.connect(self._frame))
            run.connections.append(browser.destroyed.connect(lambda *_: self._stop_run(run)))
            self.stateChanged.emit()
            if self._run is run:
                output.source = browser
            if self._run is run:
                output.active = True
        except (ImportError, OSError, RuntimeError, TypeError, ValueError) as exc:
            if run is not None:
                self._stop_run(run)
            log.warning("Could not start Quick browser projection", exc_info=True)
            self.failed.emit(str(exc))
            return False
        return self._run is run

    @Slot()
    def stop(self) -> None:
        if self._run is not None:
            self._stop_run(self._run)

    def close(self) -> None:
        """Retire the output and release the shared session subscription."""
        if self._closed:
            return
        self._closed = True
        self._unsubscribe()
        self.stop()

    @Slot(QImage)
    def _frame(self, image: QImage) -> None:
        run = self._run
        if run is None or self.sender() is not run.output:
            return
        if image.isNull():
            if self._projecting:
                self._ingress.submit_frame(self._blank)
                self._projecting = False
                self.stateChanged.emit()
            return

        if run.epoch is None:
            # Session observers are synchronous and may displace the tab.
            run.session_id += 1
            run.epoch = self._session.presentation_session_id + 1
            self._session.set_state({"type": "browser"})
            if self._run is not run:
                return
            self._ingress.begin_presentation(run.epoch)
        self._ingress.submit_frame(image)
        if not self._projecting:
            self._projecting = True
            self.stateChanged.emit()

    def _session_changed(self) -> None:
        run = self._run
        if run is None:
            return
        owns_slot = (
            not self._session.has_active_projection()
            if run.epoch is None
            else self._owns_presentation(run)
        )
        if run.session_id != self._session.session_id or not owns_slot:
            self._stop_run(run)

    def _owns_presentation(self, run: _Run) -> bool:
        return (
            run.session_id == self._session.session_id
            and run.epoch == self._session.presentation_session_id
            and self._session.state_type == "browser"
        )

    def _stop_run(self, run: _Run) -> None:
        if self._run is not run:
            return
        self._run = None
        self._projecting = False
        for connection in run.connections:
            QObject.disconnect(connection)
        try:
            run.output.active = False
        except (RuntimeError, TypeError, ValueError):
            log.warning("Could not deactivate Quick browser frame output", exc_info=True)
        try:
            run.output.source = None
        except (RuntimeError, TypeError, ValueError):
            log.warning("Could not detach Quick browser frame output", exc_info=True)
        run.output.deleteLater()

        if self._owns_presentation(run):
            idle_epoch = self._session.presentation_session_id + 1
            self._session.reset_state()
            if (
                self._session.state_type == "idle"
                and self._session.presentation_session_id == idle_epoch
            ):
                self._ingress.begin_presentation(idle_epoch)
                self._ingress.submit_frame(self._blank)
        self.stateChanged.emit()
