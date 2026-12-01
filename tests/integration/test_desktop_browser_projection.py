from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack
from threading import Thread
from time import monotonic, sleep

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QObject, QThread, Signal
from PySide6.QtGui import QColor, QImage
from shiboken6 import isValid

from solin.controllers.content_frame_ingress_controller import ContentFrameIngressController
from solin.core.projection.application import ProjectionSession
from solin.core.scenes.content_frame_channel import ContentFrame, SharedFrameChannelReader
from solin.desktop.browser_projection import BrowserProjection


class _Output(QObject):
    frameChanged = Signal(QImage)

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self.source: QObject | None = None
        self.active = False


class _ProgramInput:
    def __init__(self, cleanup: ExitStack) -> None:
        self.session = ProjectionSession()
        self.ingress = ContentFrameIngressController(canvas_width=4, canvas_height=4)
        cleanup.callback(self.ingress.close)
        descriptor = self.ingress.descriptor
        assert descriptor is not None
        self.reader = SharedFrameChannelReader(
            descriptor.handle_token,
            descriptor.width,
            descriptor.height,
        )
        cleanup.callback(self.reader.close)

    def wait_for_frame(self, color: str) -> ContentFrame:
        epoch = self.session.presentation_session_id
        expected = _image(color)
        deadline = monotonic() + 3
        while monotonic() < deadline:
            QCoreApplication.processEvents()
            frame = self.reader.read_latest()
            if frame is not None and frame.media_epoch == epoch:
                assert frame.data[:4] == bytes(expected.constBits())[:4]
                return frame
            sleep(0.005)
        pytest.fail(f"No {color} frame for presentation {epoch}")


@pytest.fixture
def program() -> Iterator[_ProgramInput]:
    with ExitStack() as cleanup:
        yield _ProgramInput(cleanup)


@pytest.fixture
def output_projection(program: _ProgramInput) -> Iterator[tuple[BrowserProjection, list[_Output]]]:
    outputs: list[_Output] = []

    def create_output(parent: QObject) -> _Output:
        output = _Output(parent)
        outputs.append(output)
        return output

    projection = BrowserProjection(
        program.session, program.ingress, frame_output_factory=create_output
    )
    try:
        yield projection, outputs
    finally:
        projection.close()


def _image(color: str) -> QImage:
    image = QImage(2, 2, QImage.Format.Format_ARGB32)
    image.fill(QColor(color))
    return image


def test_start_invalidate_resume_and_stop_publish_correct_program_frames(
    program, output_projection
):
    projection, outputs = output_projection
    browser = QObject()
    assert projection.start(browser)
    (output,) = outputs
    assert output.active and output.source is browser
    assert projection.running and not projection.projecting
    assert not projection.start(QObject())
    output.frameChanged.emit(QImage())
    assert program.session.state_type == "idle"
    assert program.reader.read_latest() is None

    output.frameChanged.emit(_image("red"))
    assert program.session.state_type == "browser" and projection.projecting
    first = program.wait_for_frame("red")
    assert (first.width, first.height) == (2, 2)

    output.frameChanged.emit(QImage())
    assert projection.running and not projection.projecting
    assert program.session.state_type == "browser"
    assert program.wait_for_frame("transparent").media_epoch == first.media_epoch
    output.frameChanged.emit(_image("green"))
    assert program.wait_for_frame("green").media_epoch == first.media_epoch
    assert projection.projecting

    projection.stop()
    assert not output.active and output.source is None
    assert program.session.state_type == "idle"
    assert not projection.running and not projection.projecting
    assert program.wait_for_frame("transparent").media_epoch > first.media_epoch
    assert projection.start(browser)
    output.frameChanged.emit(_image("yellow"))
    assert program.session.state_type == "idle"
    outputs[-1].frameChanged.emit(_image("blue"))
    assert program.wait_for_frame("blue").media_epoch > first.media_epoch


def test_stopping_pending_start_leaves_idle_untouched(program, output_projection):
    projection, outputs = output_projection
    idle_epoch = program.session.presentation_session_id
    browser = QObject()
    assert projection.start(browser)
    projection.stop()
    outputs[-1].frameChanged.emit(_image("red"))
    assert not projection.running
    assert program.session.state_type == "idle"
    assert program.session.presentation_session_id == idle_epoch
    assert program.reader.read_latest() is None


def test_queued_frame_from_stopped_output_cannot_claim_the_new_stream(program, output_projection):
    projection, outputs = output_projection
    browser = QObject()
    assert projection.start(browser)
    (output,) = outputs
    producer = Thread(target=output.frameChanged.emit, args=(_image("red"),))
    producer.start()
    producer.join(2)
    assert not producer.is_alive()
    assert program.session.state_type == "idle"

    projection.stop()
    assert projection.start(browser)
    QCoreApplication.processEvents()
    assert program.session.state_type == "idle"
    assert program.reader.read_latest() is None
    outputs[-1].frameChanged.emit(_image("blue"))
    program.wait_for_frame("blue")


@pytest.mark.parametrize("first_frame", [False, True])
def test_foreign_presentation_retires_stream_without_overwriting_its_pixels(
    program,
    output_projection,
    first_frame,
):
    projection, outputs = output_projection
    browser = QObject()
    assert projection.start(browser)
    (output,) = outputs
    if first_frame:
        output.frameChanged.emit(_image("red"))
        program.wait_for_frame("red")

    program.session.set_state({"type": "image"})
    program.ingress.begin_presentation(program.session.presentation_session_id)
    program.ingress.submit_frame(_image("green"))
    assert not projection.running and not output.active and output.source is None
    assert not projection.start(browser)
    output.frameChanged.emit(_image("yellow"))
    projection.close()
    assert program.session.state_type == "image"
    program.wait_for_frame("green")


def test_session_listener_can_take_over_before_first_browser_frame(program, output_projection):
    projection, outputs = output_projection
    browser = QObject()

    def take_over() -> None:
        if program.session.state_type == "browser":
            program.session.set_state({"type": "image"})
            program.ingress.begin_presentation(program.session.presentation_session_id)
            program.ingress.submit_frame(_image("green"))

    unsubscribe = program.session.subscribe(take_over)
    try:
        assert projection.start(browser)
        outputs[0].frameChanged.emit(_image("red"))
        assert not projection.running and not outputs[0].active
        assert program.session.state_type == "image"
        program.wait_for_frame("green")
    finally:
        unsubscribe()


def test_tab_destruction_and_teardown_leave_shared_ingress_reusable(program, output_projection):
    projection, outputs = output_projection
    browser = QObject()
    assert projection.start(browser)
    outputs[0].frameChanged.emit(_image("red"))
    program.wait_for_frame("red")
    browser.deleteLater()
    QCoreApplication.sendPostedEvents(browser, QEvent.Type.DeferredDelete)
    assert not projection.running
    assert not outputs[0].active and outputs[0].source is None
    program.wait_for_frame("transparent")

    other_browser = QObject()
    assert projection.start(other_browser)
    outputs[-1].frameChanged.emit(_image("blue"))
    program.wait_for_frame("blue")
    projection.close()
    projection.close()
    assert not projection.start(other_browser)
    assert not projection.running
    assert not outputs[-1].active and outputs[-1].source is None
    program.wait_for_frame("transparent")
    program.session.set_state({"type": "image"})
    program.ingress.begin_presentation(program.session.presentation_session_id)
    program.ingress.submit_frame(_image("green"))
    program.wait_for_frame("green")


def test_projection_destruction_preserves_the_gui_thread(output_projection):
    gui_thread = QThread.currentThread()
    projection, _ = output_projection
    browser = QObject()
    assert projection.start(browser)
    projection.close()
    projection.deleteLater()
    QCoreApplication.sendPostedEvents(projection, QEvent.Type.DeferredDelete)

    assert isValid(gui_thread)


def test_activation_failure_detaches_source_and_keeps_program_idle(program):
    class BrokenOutput(_Output):
        @property
        def active(self) -> bool:
            return False

        @active.setter
        def active(self, value: bool) -> None:
            if value:
                raise RuntimeError("Native output refused activation")

    outputs: list[BrokenOutput] = []

    def create_output(parent: QObject) -> BrokenOutput:
        output = BrokenOutput(parent)
        outputs.append(output)
        return output

    projection = BrowserProjection(
        program.session, program.ingress, frame_output_factory=create_output
    )
    try:
        errors = []
        projection.failed.connect(errors.append)
        browser = QObject()
        assert not projection.start(browser)
        assert errors
        assert outputs[0].source is None
        assert not projection.running
        assert program.session.state_type == "idle"
        assert program.reader.read_latest() is None
    finally:
        projection.close()


def test_missing_sdk_output_leaves_program_idle(program, monkeypatch):
    from sideview import quick

    monkeypatch.setattr(quick, "SideViewFrameOutput", None, raising=False)
    projection = BrowserProjection(program.session, program.ingress)
    try:
        errors = []
        projection.failed.connect(errors.append)
        browser = QObject()
        assert not projection.start(browser)
        assert errors and "SideView" in errors[0]
        assert not projection.running
        assert program.session.state_type == "idle"
        assert program.reader.read_latest() is None
    finally:
        projection.close()
