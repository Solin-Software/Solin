from __future__ import annotations

from concurrent.futures import Future
from threading import Thread
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QObject
from PySide6.QtGui import QColor

from solin.controllers import content_frame_ingress_controller
from solin.controllers.scene_runtime_controller import SceneRuntimeController
from solin.core.foundation.runtime_paths import ProfilePaths
from solin.core.projection.application import ProjectionSession
from solin.core.scenes.content_frame_channel import (
    SharedFrameChannelReader,
    SharedFrameChannelWriter,
)
from solin.core.scenes.engine import SceneEngine
from solin.core.scenes.model import BusId
from solin.core.scenes.presets import SceneSeedNames
from solin.desktop import outputs as output_module
from solin.desktop.outputs import create_desktop_outputs
from tests._qt import wait_until


@pytest.fixture
def make_runtime(tmp_path, request, qt_object_owner, scene_workspace_factory):
    paths = ProfilePaths.from_roots(data_dir=tmp_path, cache_dir=None, profile_id="outputs")
    names = SceneSeedNames(
        "Content source",
        "Default camera",
        "No signal",
        "Content",
        "Camera",
        "Camera and content",
        "No signal scene",
        "Content",
        "Camera",
        "Background",
    )

    def make(engine):
        session = ProjectionSession()
        workspace = scene_workspace_factory(paths, seed_names=names)
        runtime = SceneRuntimeController(workspace, session, parent=qt_object_owner, engine=engine)
        request.addfinalizer(runtime.close)
        return session, runtime

    return make


def test_factory_connects_ingress_demand_and_exposes_program_pixels(make_runtime, qt_object_owner):
    session, runtime = make_runtime(Mock(spec=SceneEngine))
    outputs = create_desktop_outputs(session, runtime, parent=qt_object_owner)
    try:
        assert not outputs.content_ingress.enabled
        session.set_state({"type": "browser"})
        assert (
            runtime.desired_scene(BusId.VIRTUAL_CAMERA) == runtime.documents.program_media_scene_id
        )
        assert runtime.content_ingress_required and outputs.content_ingress.enabled
        session.reset_state()
        assert not runtime.content_ingress_required and not outputs.content_ingress.enabled

        desc = outputs.program_egress.descriptor
        assert desc is not None
        assert desc.channel_id == "solin-program"
        frames = []
        outputs.program_egress.frame_ready.connect(frames.append)
        writer = SharedFrameChannelWriter(
            desc.width, desc.height, name=desc.handle_token, create=False
        )
        try:
            writer.write(b"\x20\x80\xe0\xff" * (desc.width * desc.height))
            wait_until(lambda: bool(frames), description="Program readback frame")
            assert frames[-1].pixelColor(desc.width // 2, desc.height // 2) == QColor(224, 128, 32)
        finally:
            writer.close()
    finally:
        outputs.close()


def test_factory_stops_engine_before_releasing_transports(make_runtime, qt_object_owner):
    engine = Mock(spec=SceneEngine)
    startup = Future()
    engine.start.return_value = startup
    session, runtime = make_runtime(engine)
    outputs = create_desktop_outputs(session, runtime, parent=qt_object_owner)
    descriptors = (outputs.content_ingress.descriptor, outputs.program_egress.descriptor)

    def verify_live_channels():
        for desc in descriptors:
            assert desc is not None
            reader = SharedFrameChannelReader(desc.handle_token, desc.width, desc.height)
            reader.close()

    engine.stop.side_effect = verify_live_channels
    try:
        assert outputs.start() is startup
        assert outputs.start() is startup
        engine.start.assert_called_once()
    finally:
        outputs.close()
    outputs.close()
    engine.stop.assert_called_once()
    assert not outputs.browser_projection.running
    for desc in descriptors:
        assert desc is not None
        with pytest.raises(FileNotFoundError):
            SharedFrameChannelReader(desc.handle_token, desc.width, desc.height)
    with pytest.raises(RuntimeError, match="closed"):
        outputs.start()


def test_factory_requires_an_engine(make_runtime, qt_object_owner):
    session, runtime = make_runtime(None)
    with pytest.raises(ValueError, match="configured scene engine"):
        create_desktop_outputs(session, runtime, parent=qt_object_owner)


def test_factory_can_retry_after_content_channel_allocation_fails(
    make_runtime,
    qt_object_owner,
    monkeypatch,
):
    engine = Mock(spec=SceneEngine)
    session, runtime = make_runtime(engine)
    with monkeypatch.context() as patch:
        patch.setattr(
            content_frame_ingress_controller,
            "SharedMemoryContentPublisher",
            Mock(side_effect=OSError("No shared memory")),
        )
        with pytest.raises(OSError, match="Program content channel"):
            create_desktop_outputs(session, runtime, parent=qt_object_owner)
    outputs = create_desktop_outputs(session, runtime, parent=qt_object_owner)
    try:
        assert outputs.content_ingress.descriptor is not None
        engine.start.assert_not_called()
    finally:
        outputs.close()


def test_command_starts_lazily_and_retires_destroyed_or_cancelled_requests(
    make_runtime,
    qt_object_owner,
):
    engine = Mock(spec=SceneEngine)
    startup = Future()
    engine.start.return_value = startup
    session, runtime = make_runtime(engine)
    outputs = create_desktop_outputs(session, runtime, parent=qt_object_owner)
    command = outputs.browser_command
    try:
        engine.start.assert_not_called()
        assert command.state == "idle"
        browser = QObject()
        assert command.start(browser)
        assert command.state == "starting" and not outputs.browser_projection.running
        assert session.state_type == "idle"
        browser.deleteLater()
        QCoreApplication.sendPostedEvents(browser, QEvent.Type.DeferredDelete)
        assert command.state == "idle"
        other_browser = QObject()
        assert command.start(other_browser)
        command.stop()
        startup.set_exception(RuntimeError("Delayed engine failure"))
        QCoreApplication.processEvents()
        assert command.state == "idle" and command.errorCode == ""
        engine.start.assert_called_once()
    finally:
        outputs.close()


def test_command_reports_busy_or_async_engine_failure_without_claiming_content(
    make_runtime,
    qt_object_owner,
):
    engine = Mock(spec=SceneEngine)
    startup = Future()
    engine.start.return_value = startup
    session, runtime = make_runtime(engine)
    outputs = create_desktop_outputs(session, runtime, parent=qt_object_owner)
    command = outputs.browser_command
    browser = QObject()
    try:
        session.set_state({"type": "image"})
        assert not command.start(browser)
        assert command.state == "error" and command.errorCode == "busy"
        engine.start.assert_not_called()
        assert session.state_type == "image"
        session.reset_state()

        assert command.start(browser)
        assert command.state == "starting"
        worker = Thread(target=startup.set_exception, args=(RuntimeError("engine unavailable"),))
        worker.start()
        worker.join(timeout=2)
        assert not worker.is_alive()
        wait_until(lambda: command.state == "error", description="asynchronous Program failure")
        assert command.errorCode == "unavailable"
        assert session.state_type == "idle" and not outputs.browser_projection.running
    finally:
        outputs.close()


def test_command_times_out_a_stalled_program_without_stopping_the_engine(
    make_runtime,
    qt_object_owner,
    monkeypatch,
):
    monkeypatch.setattr(output_module, "_PROJECTION_START_TIMEOUT_MS", 25)
    engine = Mock(spec=SceneEngine)
    engine.start.return_value = Future()
    session, runtime = make_runtime(engine)
    outputs = create_desktop_outputs(session, runtime, parent=qt_object_owner)
    browser = QObject()
    try:
        assert outputs.browser_command.start(browser)
        wait_until(
            lambda: outputs.browser_command.state == "error", description="Program start deadline"
        )
        assert outputs.browser_command.errorCode == "notReady"
        assert session.state_type == "idle" and not outputs.browser_projection.running
        engine.stop.assert_not_called()
    finally:
        outputs.close()
