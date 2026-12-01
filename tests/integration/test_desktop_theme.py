from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import pytest
from PIL import Image
from PySide6.QtCore import QUrl

from scripts.package_qml_runtime import build_qml_archive
from solin.core.foundation.runtime_paths import ProfilePaths
from solin.core.foundation.settings_store import SettingsStore
from solin.core.i18n.compiler import qt_tool_path
from solin.core.talk_theme.repository import TalkThemeAssetStore, TalkThemeRepository
from solin.core.talk_theme.settings import TalkThemeOutputSettingsStore, TalkThemeSettingsStore
from solin.desktop.theme import ThemeSession, create_theme_session
from tests._paths import REPO_ROOT


QML_ROOT = REPO_ROOT / "src" / "solin" / "qml"


@dataclass
class _OutputPreferences:
    enabled: bool = False

    def follow_output_aspect(self):
        return self.enabled

    def set_follow_output_aspect(self, enabled):
        self.enabled = enabled


def _paths(directory, profile="test"):
    return ProfilePaths.from_roots(data_dir=directory, cache_dir=None, profile_id=profile)


def test_saved_preset_round_trips_with_its_managed_background_and_history(tmp_path):
    paths = _paths(tmp_path)
    preferences = _OutputPreferences()
    session = create_theme_session(paths, output_settings=preferences)
    original = session.layers
    layer = session.addLayer()
    session.editLayerText(layer, "An")
    session.editLayerText(layer, "Announcement")
    session.finishTyping()
    session.undo()
    assert session.layers[0]["text"] == ""
    session.redo()
    assert session.layers[0]["text"] == "Announcement"
    session.moveLayer(layer, 1)
    assert session.layers[1]["id"] == layer
    session.editLayer(layer, {"alignment": "right", "x": 0.25, "visible": False})

    image = tmp_path / "background.png"
    Image.new("RGBA", (32, 20), (11, 22, 33, 155)).save(image)
    session.importImage(QUrl.fromLocalFile(str(image)))
    from tests._qt import wait_until

    wait_until(lambda: not session.importing, description="background import")
    managed_url = session.background["url"]
    assert Path(managed_url.toLocalFile()).is_relative_to(paths.talk_theme_assets_dir)
    session.editBackground({"fill_mode": "contain", "blur": 0.27, "norm_x": 0.15})
    session.setFollowOutputAspect(True)
    assert preferences.enabled
    assert not paths.talk_theme_file.exists()
    assert session.saveAs("Evening")
    active_preset = session.activePreset
    assert not session.saveAs("  evening ")

    image.unlink()
    loaded = create_theme_session(paths, output_settings=preferences)
    assert loaded.activePreset == active_preset
    assert loaded.followOutputAspect
    assert loaded.layers == session.layers
    assert loaded.background == session.background
    assert Path(managed_url.toLocalFile()).is_file()
    assert create_theme_session(_paths(tmp_path, "other"), output_settings=preferences).layers == original

    loaded.removeImage()
    assert loaded.save()
    assert Path(managed_url.toLocalFile()).is_file()  # Undo can still reference it.
    loaded.undo()
    assert loaded.background["url"] == managed_url
    assert loaded.deletePreset()
    assert not Path(managed_url.toLocalFile()).exists()
    assert not TalkThemeRepository(paths.talk_theme_file).load().user_presets


def test_failed_preset_write_or_image_import_keeps_the_active_composition(tmp_path, monkeypatch):
    paths = _paths(tmp_path)
    repository = TalkThemeRepository(paths.talk_theme_file)
    session = ThemeSession(repository, TalkThemeAssetStore(paths.talk_theme_assets_dir), _OutputPreferences())
    assert session.saveAs("Working")
    active = session.activePreset
    original_background = session.background
    session.editBackground({"base_color": "#123456"})
    working_background = session.background

    def fail_write(_candidate):
        raise OSError("read-only")

    monkeypatch.setattr(repository, "save", fail_write)
    assert not session.save()
    assert not session.deletePreset()
    assert session.activePreset == active
    assert session.dirty and session.background == working_background

    session.importImage(QUrl.fromLocalFile(str(tmp_path / "missing.jpg")))
    from tests._qt import wait_until

    wait_until(lambda: not session.importing, description="failed image import")
    assert session.status and session.background == working_background
    assert repository.load().document.background.base_color == original_background["base_color"]


def test_workspace_preferences_and_custom_colors_survive_session_recreation(tmp_path):
    namespace = f"SolinThemeTest_{uuid4().hex}"
    global_store = SettingsStore.for_namespace(namespace, "Global")
    color_store = SettingsStore.for_namespace(namespace, "Profile")
    paths = _paths(tmp_path)
    try:
        before = create_theme_session(
            paths, output_settings=TalkThemeOutputSettingsStore(global_store),
            color_settings=TalkThemeSettingsStore(color_store),
        )
        assert before.followOutputAspect
        before.setFollowOutputAspect(False)
        before.rememberColor("#88123456")
        created = create_theme_session(
            paths, output_settings=TalkThemeOutputSettingsStore(global_store),
            color_settings=TalkThemeSettingsStore(color_store),
        )
        assert not created.followOutputAspect
        assert created.customColors == ["#123456"]
        assert not paths.talk_theme_file.exists()
    finally:
        global_store.clear()
        color_store.clear()


@pytest.mark.parametrize("resource", [False, True], ids=["source", "resource"])
def test_qml_editor_uses_real_png_projection_and_export_without_widgets(tmp_path, resource):
    module_path = QML_ROOT
    if resource:
        module_path = tmp_path / "theme.rcc"
        build_qml_archive(QML_ROOT, module_path)
        catalog = REPO_ROOT / "src" / "solin" / "resources" / "translations" / "solin_pt_BR.ts"
        subprocess.run(
            [str(qt_tool_path("lrelease")), "-nounfinished", str(catalog), "-qm", str(tmp_path / "pt_BR.qm")],
            check=True,
            capture_output=True,
            timeout=15,
        )
    result = subprocess.run(
        [
            sys.executable, "-c", """
import sys
from pathlib import Path
sys.modules["PySide6.QtWidgets"] = None
sys.modules["PySide6.QtQuickWidgets"] = None
from tests.integration.test_desktop_theme import _run_qml
_run_qml(Path(sys.argv[1]), Path(sys.argv[2]))
""",
            str(module_path), str(tmp_path),
        ],
        cwd=REPO_ROOT,
        env={**os.environ, "QT_SCALE_FACTOR": "1.5" if resource else "1"},
        capture_output=True,
        text=True,
        timeout=25,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _run_qml(module_path: Path, directory: Path) -> None:
    from time import monotonic

    from PySide6.QtCore import QCoreApplication, QObject, QPoint, QResource, QSize, Qt, QTranslator
    from PySide6.QtGui import QColor, QGuiApplication, QImage
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtQuick import QQuickItem, QQuickWindow
    from PySide6.QtTest import QTest
    from shiboken6 import delete

    from solin.core.projection.result import ProjectionResult, ProjectionResultStatus
    from solin.styles.themes.registry import get_theme

    def wait_for(predicate, label):
        deadline = monotonic() + 4
        while not predicate() and monotonic() < deadline:
            QTest.qWait(5)
        assert predicate(), label

    def click(item):
        bounds = item.mapRectToScene(item.boundingRect())
        QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=bounds.center().toPoint())

    app = QGuiApplication([])
    assert QGuiApplication.instance() is app
    translator = QTranslator(app)
    if module_path.is_file():
        assert translator.load(str(directory / "pt_BR.qm")) and app.installTranslator(translator)
    requests = []
    decision = ProjectionResultStatus.ACCEPTED

    def project(title, payload, metadata):
        requests.append((title, payload, metadata))
        return ProjectionResult(decision)

    paths = _paths(directory)
    session = create_theme_session(paths, output_settings=_OutputPreferences(), project=project)
    session.removeImage()
    background = QColor("#234967")
    session.editBackground({"base_color": background.name()})
    for layer in session.layers:
        session.deleteLayer(layer["id"])

    engine = QQmlApplicationEngine()
    if module_path.is_file():
        assert QResource.registerResource(str(module_path))
        engine.addImportPath("qrc:/qt/qml")
    else:
        engine.addImportPath(str(module_path))
    warnings = []
    engine.warnings.connect(warnings.extend)
    theme = "light" if module_path.is_file() else "dark"
    engine.setInitialProperties({"controller": session, "colors": get_theme(theme).qml_palette()})
    engine.loadData(
        b"""
        import QtQuick
        import Solin.Desktop.Theme
        Window {
            id: window
            required property var controller
            required property var colors
            width: 1060
            height: 690
            visible: true
            ThemeHeader {
                x: 52
                width: parent.width - x
                height: 40
                session: window.controller
                theme: window.colors
                onProjectRequested: page.projectImage()
                onSaveAsRequested: page.openSaveAs()
                onExportRequested: page.openExport()
            }
            ThemePage {
                id: page
                x: 52
                y: 40
                width: parent.width - x
                height: parent.height - y
                session: window.controller
                theme: window.colors
            }
        }
        """,
        QUrl("file:///desktop-theme-test.qml"),
    )
    try:
        window, = engine.rootObjects()
        assert isinstance(window, QQuickWindow)
        assert QTest.qWaitForWindowExposed(window, 3000)
        window.requestActivate()
        assert QTest.qWaitForWindowActive(window, 3000)
        canvas = window.findChild(QQuickItem, "desktopThemeCanvas")
        add_text = window.findChild(QQuickItem, "desktopThemeAddText")
        editor = window.findChild(QQuickItem, "desktopThemeText")
        assert canvas and add_text and editor
        if module_path.is_file():
            label = add_text.property("text")
            assert label == QCoreApplication.translate("TalkThemeEditorView", "Add text")
            assert label != "Add text"
        click(add_text)
        assert editor.hasActiveFocus()
        for letter in "An announcement":
            QTest.keyClick(window, letter)
        assert session.layers[0]["text"] == "An announcement"
        session.undo()
        assert session.layers[0]["text"] == ""
        session.redo()
        assert session.layers[0]["text"] == "An announcement"

        layer = session.layers[0]
        outline = window.findChild(QQuickItem, "desktopThemeOutline_" + layer["id"])
        if outline is None:
            siblings = [window.contentItem()]
            while siblings and outline is None:
                item = siblings.pop()
                if item.objectName() == "desktopThemeOutline_" + layer["id"]:
                    outline = item
                siblings.extend(item.childItems())
        assert outline
        wait_for(lambda: outline.isVisible() and outline.height() > 1, "text outline geometry")
        start = outline.mapRectToScene(outline.boundingRect()).center().toPoint()
        end = start + QPoint(32, 18)
        QTest.mousePress(window, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(window, start + QPoint(12, 8))
        QTest.mouseMove(window, end)
        assert canvas.property("movingLayer") == layer["id"], (start, end, outline.boundingRect())
        QTest.mouseRelease(window, Qt.MouseButton.LeftButton, pos=end)
        assert session.layers[0]["x"] > layer["x"]
        assert session.layers[0]["y"] > layer["y"]
        session.undo()
        assert session.layers[0] == layer

        # Test the real preview item, excluding selection chrome, with both consumers.
        page = window.findChild(QQuickItem, "desktopThemePage")
        page.projectImage()
        wait_for(lambda: not session.rendering and requests, "projection")
        title, data, metadata = requests[0]
        assert title and metadata["generated_kind"] == "talk_theme"
        assert metadata["fingerprint"]
        projected = QImage.fromData(data, "PNG")
        assert projected.size() == QSize(1920, 1080)
        assert projected.pixelColor(10, 10) == background

        output = directory / "export"
        session.exportImage(canvas, QUrl.fromLocalFile(str(output)))
        wait_for(lambda: not session.rendering and output.with_suffix(".png").is_file(), "PNG export")
        exported = QImage(str(output.with_suffix(".png")))
        assert exported == projected
        assert not paths.talk_theme_file.exists()

        session.exportImage(canvas, QUrl.fromLocalFile(str(directory / "cancelled.png")))
        session.cancelRender()
        QTest.qWait(60)
        assert not (directory / "cancelled.png").exists()

        session.exportImage(canvas, QUrl.fromLocalFile(str(directory / "missing" / "blocked.png")))
        wait_for(lambda: not session.rendering, "failed PNG export to finish")
        assert not (directory / "missing").exists()
        assert session.status

        imported = directory / "projection-image.png"
        artwork = Image.new("RGB", (320, 180), "#F03124")
        artwork.paste("#18AB70", (160, 0, 320, 180))
        artwork.save(imported)
        session.importImage(QUrl.fromLocalFile(str(imported)))
        wait_for(lambda: not session.importing and canvas.property("renderReady"), "imported image to render")
        decision = ProjectionResultStatus.BLOCKED
        page.projectImage()
        wait_for(lambda: not session.rendering and len(requests) == 2, "blocked projection to return")
        painted = QImage.fromData(requests[-1][1], "PNG")
        assert painted.pixelColor(200, 200).red() > 210
        assert painted.pixelColor(1200, 200).green() > 140
        assert session.status

        decision = ProjectionResultStatus.ACCEPTED
        session.editBackground({"blur": 0.85})
        page.projectImage()
        wait_for(lambda: not session.rendering and len(requests) == 3, "blurred projection")
        blurred = QImage.fromData(requests[-1][1], "PNG")
        assert blurred.pixelColor(200, 200).red() > 210
        assert blurred.pixelColor(1200, 200).green() > 140
        if canvas.property("supportsBlur"):
            assert blurred.pixelColor(953, 200).green() > painted.pixelColor(953, 200).green()
        else:
            assert blurred == painted

        window.setWidth(360)
        wait_for(lambda: page.property("singleColumn"), "the editor to switch to one column")
        wait_for(
            lambda: add_text.mapRectToScene(add_text.boundingRect()).right() <= window.width(),
            "the add-text button to fit after resize",
        )
        styles = window.findChild(QQuickItem, "desktopThemeStyles")
        switch = window.findChild(QObject, "desktopThemeSwitchPreset")
        cancel = window.findChild(QQuickItem, "desktopThemeCancelSwitch")
        save = window.findChild(QQuickItem, "desktopThemeSaveAndSwitch")
        discard = window.findChild(QQuickItem, "desktopThemeDiscardAndSwitch")
        preset_name = window.findChild(QQuickItem, "desktopThemePresetName")
        current, alternate = session.presets[:2]

        def request_switch(index):
            styles.setProperty("currentIndex", index)
            styles.activated.emit(index)
            wait_for(lambda: switch.property("opened"), "unsaved changes prompt")

        request_switch(1)
        click(cancel)
        wait_for(lambda: not switch.property("visible"), "cancel to close the prompt")
        assert session.activePreset == current["id"] and session.dirty
        assert styles.property("currentValue") == current["id"]

        request_switch(1)
        click(save)
        wait_for(preset_name.hasActiveFocus, "preset naming field to receive focus")
        for letter in "Saved":
            QTest.keyClick(window, letter)
        QTest.keyClick(window, Qt.Key.Key_Return)
        wait_for(lambda: session.activePreset == alternate["id"], "save as and switch")
        assert styles.property("currentValue") == alternate["id"]
        library = TalkThemeRepository(paths.talk_theme_file).load()
        assert len(library.user_presets) == 1
        assert library.user_presets[0].document.layers[0].text == "An announcement"

        session.editBackground({"base_color": "#abcdef"})
        request_switch(0)
        click(discard)
        wait_for(lambda: session.activePreset == current["id"], "discard and switch")
        assert not session.dirty
        assert TalkThemeRepository(paths.talk_theme_file).load() == library
    finally:
        delete(engine)
    assert not warnings, [warning.toString() for warning in warnings]
