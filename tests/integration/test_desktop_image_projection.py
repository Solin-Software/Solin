from __future__ import annotations

import subprocess
import sys
from concurrent.futures import Future
from contextlib import ExitStack
from pathlib import Path
from threading import Thread
from time import monotonic
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QBuffer, QCoreApplication, QIODevice, QObject, QRect, QTimer, QUrl, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest
from shiboken6 import delete

from solin.controllers.scene_runtime_controller import SceneRuntimeController
from solin.core.foundation.runtime_paths import ProfilePaths
from solin.core.foundation.settings_store import SettingsStore
from solin.core.projection.application import ProjectionSession
from solin.core.projection.result import ProjectionResultStatus
from solin.core.scenes.content_frame_channel import SharedFrameChannelReader
from solin.core.scenes.engine import SceneEngine
from solin.core.scenes.model import BusId
from solin.core.scenes.presets import CAMERA_SCENE_ID, SceneSeedNames
from solin.core.talk_theme.settings import TalkThemeOutputSettingsStore
from solin.desktop.browser_projection import BrowserProjection
from solin.desktop.image_projection import ImageProjection
from solin.desktop.outputs import create_desktop_outputs
from solin.desktop.theme import create_theme_session
from solin.styles.themes.registry import get_theme
from tests._paths import REPO_ROOT


def _paths(directory: Path) -> ProfilePaths:
    return ProfilePaths.from_roots(data_dir=directory, cache_dir=None, profile_id="generated-image")


def _seed_names() -> SceneSeedNames:
    return SceneSeedNames(
        "Content source", "Default camera", "No signal", "Content", "Camera",
        "Camera and content", "No signal scene", "Content", "Camera", "Background",
    )


def _wait(predicate, description, timeout=4):
    deadline = monotonic() + timeout
    while not predicate():
        if monotonic() >= deadline:
            detail = description() if callable(description) else description
            pytest.fail(f"Timed out waiting for {detail}")
        QTest.qWait(5)


def _image(color: str, secondary: str | None = None) -> QImage:
    image = QImage(320, 180, QImage.Format.Format_ARGB32)
    image.fill(QColor(color))
    if secondary is not None:
        painter = QPainter(image)
        painter.fillRect(QRect(160, 0, 160, 180), QColor(secondary))
        painter.end()
    return image


def _encode(image: QImage, format_name: str = "PNG") -> bytes:
    buffer = QBuffer()
    assert buffer.open(QIODevice.OpenModeFlag.WriteOnly) and image.save(buffer, format_name)
    return bytes(buffer.data())


def _theme_editor(cleanup, profile, command, *, settings):
    def project(title, data, metadata):
        theme.set_projection_command(command)
        return command.start(title, data, metadata)

    theme = create_theme_session(profile, output_settings=TalkThemeOutputSettingsStore(settings), project=project)
    qml = QQmlApplicationEngine(QCoreApplication.instance())
    cleanup.callback(delete, qml)
    qml.addImportPath(str(REPO_ROOT / "src/solin/qml"))
    qml.setInitialProperties({"editor": theme, "colors": get_theme("dark").qml_palette()})
    qml.loadData(b"""
        import QtQuick
        import Solin.Desktop.Theme
        Window {
            id: window
            required property var editor
            required property var colors
            width: 760; height: 600; visible: true
            ThemeHeader {
                width: parent.width
                height: 40
                session: window.editor
                theme: window.colors
                onProjectRequested: page.projectImage()
            }
            ThemePage {
                id: page
                anchors.fill: parent
                anchors.topMargin: 40
                session: window.editor
                theme: window.colors
            }
        }
    """, QUrl("file:///image-program-smoke.qml"))
    window, = qml.rootObjects()
    assert QTest.qWaitForWindowExposed(window, 5000)
    window.requestActivate()
    assert QTest.qWaitForWindowActive(window, 5000)
    return theme, window


def _click(window, button):
    assert button is not None and button.isEnabled()
    bounds = button.mapRectToScene(button.boundingRect())
    QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=bounds.center().toPoint())


class _BrowserOutput(QObject):
    frameChanged = Signal(QImage)

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self.source: QObject | None = None
        self.active = False


@pytest.fixture
def program(tmp_path, qt_object_owner, scene_workspace_factory):
    session = ProjectionSession()
    engine = Mock(spec=SceneEngine)
    startup = Future()
    engine.start.return_value = startup
    workspace = scene_workspace_factory(_paths(tmp_path), seed_names=_seed_names())
    runtime = SceneRuntimeController(workspace, session, parent=qt_object_owner, engine=engine)
    with ExitStack() as cleanup:
        cleanup.callback(runtime.close)
        outputs = create_desktop_outputs(session, runtime, parent=qt_object_owner)
        cleanup.callback(outputs.close)
        yield outputs.image, session, runtime, outputs, engine, startup


def test_png_validation_and_busy_slot_leave_existing_presentation_untouched(program):
    command, session, _, _, engine, _ = program
    for invalid in (b"", b"\x89PNG\r\n\x1a\n", _encode(_image("red"), "BMP")):
        assert command.start("Bad file", invalid).status is ProjectionResultStatus.INVALID
        assert (session.session_id, session.presentation_session_id) == (0, 0)
    for foreign in ({"type": "browser"}, {"type": "video", "is_audio": True}, {"type": "image"}):
        session.set_state(foreign)
        identity = (session.session_id, session.presentation_session_id)
        assert command.start("Theme", _encode(_image("red"))).status is ProjectionResultStatus.BLOCKED
        command.stop()
        assert session.state == foreign
        assert (session.session_id, session.presentation_session_id) == identity
    engine.start.assert_not_called()


def test_image_and_browser_share_session_ingress_and_retire_only_owned_epochs(program):
    command, session, runtime, outputs, engine, _ = program
    ingress = outputs.content_ingress
    descriptor = ingress.descriptor
    assert descriptor is not None and not ingress.enabled
    browser_outputs: list[_BrowserOutput] = []

    def browser_output(parent: QObject) -> _BrowserOutput:
        browser_outputs.append(_BrowserOutput(parent))
        return browser_outputs[-1]

    with ExitStack() as cleanup:
        reader = SharedFrameChannelReader(descriptor.handle_token, descriptor.width, descriptor.height)
        cleanup.callback(reader.close)
        browser_projection = BrowserProjection(session, ingress, frame_output_factory=browser_output)
        cleanup.callback(browser_projection.close)
        tab = QObject()

        def read_own_epoch(color: str):
            frame = reader.read_latest()
            expected = _image(color)
            pixel = bytes(expected.constBits()[:4])
            return frame is not None and frame.media_epoch == session.presentation_session_id and frame.data[:4] == pixel

        assert browser_projection.start(tab)
        browser_outputs[-1].frameChanged.emit(_image("blue"))
        _wait(lambda: read_own_epoch("blue"), "browser pixels on shared ingress")
        assert command.start("Blocked", _encode(_image("red"))).status is ProjectionResultStatus.BLOCKED
        browser_projection.stop()
        assert browser_projection.start(tab)
        pending_browser = browser_outputs[-1]

        data = _encode(_image("red"))
        metadata = {"generated_kind": "talk_theme", "fingerprint": "opaque-id", "type": "browser"}
        assert command.start("Theme", data, metadata).accepted
        first = session.presentation_session_id
        assert command.state == "starting"
        assert session.state == {
            "type": "image", "title": "Theme", "data": data,
            "generated_kind": "talk_theme", "fingerprint": "opaque-id",
        }
        assert ingress.enabled and runtime.content_ingress_required
        assert not browser_projection.start(tab)
        assert not pending_browser.active
        pending_browser.frameChanged.emit(_image("yellow"))
        _wait(lambda: read_own_epoch("red"), "theme pixels on shared ingress")

        assert not command.start("Invalid replacement", b"invalid").accepted
        assert session.presentation_session_id == first
        assert command.start("Updated theme", _encode(_image("lime"))).accepted
        assert session.presentation_session_id == first + 1
        _wait(lambda: read_own_epoch("lime"), "replacement pixels on shared ingress")
        engine.start.assert_called_once()

        # Global stop retires the retained still even without ingress demand.
        session.reset_state()
        assert command.state == "idle" and not ingress.enabled
        runtime.set_preview_scene(runtime.documents.program_media_scene_id)
        _wait(lambda: read_own_epoch("transparent"), "transparent frame after demand resumes")
        idle_epoch = session.presentation_session_id
        assert browser_projection.start(tab)
        browser_outputs[-1].frameChanged.emit(_image("blue"))
        command.close()
        assert session.state_type == "browser" and session.presentation_session_id == idle_epoch + 1
        _wait(lambda: read_own_epoch("blue"), "browser pixels after image command teardown")
        engine.stop.assert_not_called()


def test_async_start_failure_retires_only_the_current_owned_presentation(program):
    command, session, _, _, _, startup = program
    assert command.start("Pending theme", _encode(_image("red"))).accepted
    epoch = session.presentation_session_id
    assert command.start("Replacement while pending", _encode(_image("green"))).accepted
    assert session.presentation_session_id == epoch + 1
    thread = Thread(target=startup.set_exception, args=(RuntimeError("Program failed to start"),))
    thread.start()
    thread.join(timeout=2)
    assert not thread.is_alive()
    _wait(lambda: command.state == "error", "async Program failure")
    assert command.errorCode == "unavailable"
    assert session.state_type == "idle" and session.presentation_session_id == epoch + 2


def test_late_start_failure_and_stop_do_not_displace_foreign_owner(program):
    command, session, _, _, _, startup = program
    assert command.start("Pending theme", _encode(_image("red"))).accepted
    command.stop()
    session.set_state({"type": "browser"})
    identity = session.presentation_session_id
    startup.set_exception(RuntimeError("Stale startup completion"))
    QTest.qWait(10)
    command.close()
    assert command.state == "idle"
    assert session.state_type == "browser" and session.presentation_session_id == identity


def test_sync_start_failure_and_reentrant_takeover_do_not_send_theme_frame(program):
    command, session, runtime, outputs, engine, _ = program
    engine.start.side_effect = OSError("Cannot start")
    assert command.start("Failed", _encode(_image("red"))).status is ProjectionResultStatus.FAILED
    assert session.state_type == "idle"

    # Use a new starter to model a composer retry while a different observer claims the slot.
    second = ImageProjection(
        session, runtime, outputs.content_ingress, outputs.program_egress, Future,
    )

    def take_over():
        if session.state_type == "image":
            session.set_state({"type": "browser"})

    unsubscribe = session.subscribe(take_over)
    try:
        assert second.start("Replaced before submission", _encode(_image("red"))).status is ProjectionResultStatus.BLOCKED
        assert session.state_type == "browser"
        descriptor = outputs.content_ingress.descriptor
        assert descriptor is not None
        reader = SharedFrameChannelReader(descriptor.handle_token, descriptor.width, descriptor.height)
        try:
            assert reader.read_latest() is None
        finally:
            reader.close()
    finally:
        unsubscribe()
        second.close()


def test_start_timeout_releases_the_image_without_stopping_program(program):
    command, session, _, _, engine, _ = program
    deadline = command.findChild(QTimer)
    assert deadline is not None
    deadline.setInterval(20)
    assert command.start("Theme", _encode(_image("red"))).accepted
    _wait(lambda: command.state == "error", "Program startup timeout")
    assert command.errorCode == "notReady" and session.state_type == "idle"
    engine.stop.assert_not_called()


def test_stop_during_the_start_callback_does_not_claim_a_new_epoch(program):
    _, session, runtime, outputs, _, _ = program

    def start_and_cancel():
        command.stop()
        return outputs.start()

    command = ImageProjection(session, runtime, outputs.content_ingress, outputs.program_egress, start_and_cancel)
    try:
        assert not command.start("Cancelled", _encode(_image("red"))).accepted
        assert command.state == "idle" and session.presentation_session_id == 0
    finally:
        command.close()


def test_ingress_failure_retires_image_and_keeps_program_readback(program, monkeypatch):
    command, session, _, outputs, engine, _ = program
    monkeypatch.setattr(outputs.content_ingress, "_publish", Mock(side_effect=OSError("Channel lost")))
    assert command.start("Theme", _encode(_image("red"))).accepted
    _wait(lambda: command.state == "error", "asynchronous content channel failure")
    assert command.errorCode == "unavailable" and session.state_type == "idle"
    assert outputs.program_egress.descriptor is not None
    engine.stop.assert_not_called()


def test_theme_controls_start_lazily_and_show_a_late_failure(tmp_path):
    _launch_quick_probe("_run_theme_late_failure", tmp_path)


def _run_theme_late_failure(directory):
    from PySide6.QtGui import QGuiApplication

    from solin.core.scenes.workspace import SceneWorkspaceService

    app = QGuiApplication([])
    profile = _paths(directory)
    session = ProjectionSession()
    engine = Mock(spec=SceneEngine)
    startup = Future()
    engine.start.return_value = startup
    preferences = Mock(spec=SettingsStore)
    preferences.value.return_value = False
    workspace = SceneWorkspaceService(profile, seed_names=_seed_names())
    runtime = SceneRuntimeController(workspace, session, parent=app, engine=engine)
    with ExitStack() as cleanup:
        cleanup.callback(runtime.close)
        outputs = create_desktop_outputs(session, runtime, parent=app)
        cleanup.callback(outputs.close)
        command = outputs.image
        theme, window = _theme_editor(cleanup, profile, command, settings=preferences)
        theme.removeImage()
        status = window.findChild(QQuickItem, "desktopThemeStatus")
        button = window.findChild(QQuickItem, "desktopThemeProjectionAction")
        assert status is not None and button is not None
        assert theme.projectionState == "idle" and session.state_type == "idle"
        engine.start.assert_not_called()

        theme.set_projection_command(command)
        assert command.start("Theme", _encode(_image("red"))).accepted
        assert theme.projectionActive
        assert button.property("text") == QCoreApplication.translate("ProjectionBar", "Stop projection")
        assert status.property("text")
        startup.set_exception(RuntimeError("Delayed Program start failure"))
        _wait(lambda: command.state == "error", "late Program failure to reach the editor")
        assert status.property("text") == QCoreApplication.translate("ScenesBridge", "Scene engine unavailable")
        assert button.property("text") == QCoreApplication.translate("TalkThemeEditorView", "Project")
        assert session.state_type == "idle"


def test_generated_image_reaches_real_libobs_program_without_widgets(tmp_path):
    if sys.platform not in {"win32", "linux", "darwin"}:
        pytest.skip("The libobs sidecar is unavailable on this platform")
    from importlib.util import find_spec

    if find_spec("pylibobs") is None:
        pytest.skip("The native libobs runtime is required")
    _launch_quick_probe("_run_real_program", tmp_path)


def _launch_quick_probe(entry_point, directory):
    result = subprocess.run(
        [sys.executable, "-c", """
import sys
from pathlib import Path
sys.modules['PySide6.QtWidgets'] = None
sys.modules['PySide6.QtQuickWidgets'] = None
from tests.integration import test_desktop_image_projection
getattr(test_desktop_image_projection, sys.argv[1])(Path(sys.argv[2]))
""", entry_point, str(directory)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _run_real_program(directory: Path) -> None:
    from PySide6.QtCore import QSettings
    from PySide6.QtGui import QGuiApplication

    from solin.core.scenes.libobs_engine import create_libobs_scene_engine
    from solin.core.scenes.workspace import SceneWorkspaceService

    app = QGuiApplication([])
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(directory / "settings"))
    session = ProjectionSession()
    profile = _paths(directory)
    workspace = SceneWorkspaceService(profile, seed_names=_seed_names())
    engine = create_libobs_scene_engine()
    runtime = SceneRuntimeController(workspace, session, parent=app, engine=engine)
    with ExitStack() as cleanup:
        cleanup.callback(runtime.close)
        outputs = create_desktop_outputs(session, runtime, parent=app)
        cleanup.callback(outputs.close)
        command = outputs.image
        bus = BusId.VIRTUAL_CAMERA
        empty_scene = CAMERA_SCENE_ID
        runtime.select_scene(bus, empty_scene)

        theme, window = _theme_editor(
            cleanup, profile, command, settings=SettingsStore.for_namespace("SolinTest", "ImageProjection"),
        )
        for layer in theme.layers:
            theme.deleteLayer(layer["id"])
        theme.removeImage()
        page = window.findChild(QQuickItem, "desktopThemePage")
        canvas = window.findChild(QQuickItem, "desktopThemeCanvas")
        assert page is not None and canvas is not None
        button = window.findChild(QQuickItem, "desktopThemeProjectionAction")
        assert button is not None
        assert not theme.projectionActive and not runtime.engine_ready
        program_colors: tuple[QColor, ...] = ()

        def readback(frame: QImage) -> None:
            nonlocal program_colors
            y = frame.height() // 2
            program_colors = tuple(frame.pixelColor(frame.width() * x // 4, y) for x in (1, 3))

        outputs.program_egress.frame_ready.connect(readback)
        assert not runtime.program_output_enabled  # Readback owns its own render demand.

        def present(filename, colors):
            pattern = directory / filename
            assert _image(*colors).save(str(pattern))
            theme.importImage(QUrl.fromLocalFile(str(pattern)))
            _wait(lambda: not theme.importing and canvas.property("renderReady"), "theme canvas to render")
            if command.active:
                page.projectImage()
            else:
                _click(window, button)
            _wait(lambda: not theme.rendering, "theme capture", 6)
            assert session.state_type == "image", (theme.status, command.state, command.errorCode)

        def matches(expected):
            # The native Program converts through the engine's video color space.
            return bool(program_colors) and all(
                max(abs(a - b) for a, b in zip(pixel.getRgb()[:3], QColor(color).getRgb()[:3], strict=True)) <= 10
                for pixel, color in zip(program_colors, expected, strict=True)
            )

        def diagnostics():
            colors = tuple(pixel.name() for pixel in program_colors)
            return f"Program output (state={command.state}, error={command.errorCode}, pixels={colors})"

        def routed_pixels(expected):
            assert command.state != "error", diagnostics()
            return command.state == "routed" and matches(expected)

        first_colors = ("#c02040", "#2070c0")
        present("first.png", first_colors)
        _wait(lambda: routed_pixels(first_colors), diagnostics, 25)
        assert runtime.applied_scene(bus) == runtime.documents.program_media_scene_id
        first_epoch = session.presentation_session_id
        runtime.take_scene(bus, empty_scene)
        _wait(
            lambda: command.state == "hidden" and runtime.applied_scene(bus) == empty_scene
            and matches(("#000000", "#000000")),
            "manually selected scene to obscure the theme",
            15,
        )
        assert session.presentation_session_id == first_epoch
        runtime.select_scene(bus, runtime.documents.program_media_scene_id)
        _wait(lambda: routed_pixels(first_colors), diagnostics, 15)
        assert session.presentation_session_id == first_epoch

        second_colors = ("#206080", "#c06020")
        present("second.png", second_colors)
        assert session.presentation_session_id == first_epoch + 1
        _wait(lambda: routed_pixels(second_colors), diagnostics, 15)
        page.projectImage()
        assert theme.rendering
        theme.stopProjection()
        assert not theme.rendering
        _wait(lambda: matches(("#000000", "#000000")), "Program to retire the pending replacement", 15)
        assert session.state_type == "idle" and session.presentation_session_id == first_epoch + 2

        present("third.png", first_colors)
        _wait(lambda: routed_pixels(first_colors), diagnostics, 15)
        assert button.property("text") == QCoreApplication.translate("ProjectionBar", "Stop projection")
        _click(window, button)
        assert session.state_type == "idle" and session.presentation_session_id == first_epoch + 4
        _wait(
            lambda: command.state == "idle" and matches(("#000000", "#000000")),
            "Program to retire the still without closing its readback",
            15,
        )
        assert runtime.engine_ready and outputs.program_egress.descriptor is not None
