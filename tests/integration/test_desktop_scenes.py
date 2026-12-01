from __future__ import annotations

from concurrent.futures import Future
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QObject, QPointF, Qt
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtTest import QTest

from scripts.package_qml_runtime import build_qml_archive
from solin.bootstrap.qml_imports import configure_qml_import_root
from solin.core.foundation.runtime_paths import ProfilePaths
from solin.core.scenes.engine import SceneEngine
from solin.core.scenes.model import BusId
from solin.core.scenes.presets import SceneSeedNames
from solin.core.scenes.repository import SceneCollectionDocumentRepository
from solin.desktop.scenes import create_scenes_page_model
from solin.styles.themes.registry import DEFAULT_THEME_ID, get_theme
from tests._paths import REPO_ROOT
from tests._qt import wait_until

_NAMES = SceneSeedNames(
    content_source="Content",
    default_camera_source="Camera",
    no_signal_source="Color",
    content_scene="Media",
    camera_scene="Camera",
    content_camera_pip_scene="Picture in picture",
    no_signal_scene="No signal",
    content_layer="Content",
    camera_layer="Camera",
    background_layer="Background",
)


@pytest.fixture
def paths(tmp_path):
    return ProfilePaths.from_roots(data_dir=tmp_path, cache_dir=None, profile_id="scenes")


@pytest.fixture
def open_model(paths, qt_object_owner, request):
    def open_profile(*, engine=None):
        model = create_scenes_page_model(
            paths,
            seed_names=_NAMES,
            parent=qt_object_owner,
            engine=engine,
        )
        request.addfinalizer(model.close)
        return model

    return open_profile


def _rows(model):
    return [model.scenes.get(index) for index in range(model.scenes.rowCount())]


def test_scene_list_edits_are_persisted_and_can_run_without_obs(open_model):
    model = open_model()
    assert model.available and not model.obsAvailable and not model.obsReady and model.obsStatus
    assert model.takeOutputs == []
    original = _rows(model)
    assert model.createScene("  Presentation  ")
    created = model.selectedSceneId
    assert model.renameScene(created, "Talk")
    assert model.setMediaScene(created, True)
    assert not model.setSceneTransition(created, "dissolve", 1)
    assert model.setSceneTransition(created, "dissolve", 450)
    assert model.duplicateScene(original[0]["id"])
    duplicate = model.selectedSceneId
    assert duplicate not in {created, *(row["id"] for row in original)}
    runtime = model.runtime_controller
    source_layers = runtime.document.scene(original[0]["id"]).layers
    copied_layers = runtime.document.scene(duplicate).layers
    assert len(copied_layers) == len(source_layers) > 0
    assert copied_layers[0].source_id == source_layers[0].source_id
    assert copied_layers[0].id != source_layers[0].id

    assert model.moveScene(duplicate, -1)
    assert _rows(model)[-2]["id"] == duplicate
    assert model.undo() and _rows(model)[-1]["id"] == duplicate
    assert model.redo() and _rows(model)[-2]["id"] == duplicate

    assert not model.takeScene(created, BusId.MEDIA_WINDOWS.value)
    assert model.feedback and not any(row["live"] for row in _rows(model))
    assert model.deleteScene(duplicate, "")
    assert model.selectedSceneId == created
    committed = _rows(model)
    assert committed[-1]["name"] == "Talk" and committed[-1]["media"]
    model.close()
    reopened = open_model()
    assert _rows(reopened) == committed
    assert reopened.sceneTransition(created) == {"kind": "dissolve", "duration": 450}
    assert reopened.setSceneTransition(created, "", 0)
    assert reopened.sceneTransition(created)["kind"] == ""


def test_failed_edits_leave_the_list_and_persisted_document_intact(open_model, monkeypatch):
    model = open_model()
    original = _rows(model)
    selected = model.selectedSceneId
    assert not model.createScene("   ")
    assert not model.duplicateScene("deleted-scene")
    assert not model.moveScene(original[0]["id"], -1)

    def fail_write(*_args, **_kwargs):
        raise OSError("test write failure")

    with monkeypatch.context() as patch:
        patch.setattr(SceneCollectionDocumentRepository, "save", fail_write)
        assert not model.renameScene(selected, "Unsaved name")
        assert model.feedback
        assert _rows(model) == original and model.selectedSceneId == selected
        assert not model.canUndo
    model.close()
    assert _rows(open_model()) == original


def test_deleting_a_configured_output_scene_requires_an_explicit_replacement(open_model):
    model = open_model()
    runtime = model.runtime_controller
    bus = BusId.MEDIA_WINDOWS
    runtime.set_output_enabled(bus, True)
    live = runtime.desired_scene(bus)
    replacement = model.replacementScenes(live)[0]["id"]
    assert model.requiresReplacement(live)
    assert not model.deleteScene(live, "")
    assert not model.deleteScene(live, "missing-replacement")
    assert runtime.desired_scene(bus) == live
    assert model.deleteScene(live, replacement)
    assert runtime.desired_scene(bus) == replacement
    assert not model.deleteScene(replacement, "")
    model.close()

    reopened = open_model().runtime_controller
    assert [scene.id for scene in reopened.document.scenes] == [replacement]
    assert reopened.runtime.state.output(bus).base_scene_id == replacement


def test_invalid_profile_storage_leaves_model_unavailable(open_model, paths):
    paths.profile_dir.parent.mkdir(parents=True)
    paths.profile_dir.write_text("blocked", encoding="utf-8")
    model = open_model()
    assert not model.available and not _rows(model)
    assert not model.createScene("Unavailable")


def test_native_engine_failure_is_reported_while_edits_remain_available(open_model):
    startup = Future()
    engine = Mock(spec=SceneEngine)
    engine.start.return_value = startup
    model = open_model(engine=engine)
    assert model.obsAvailable and not model.obsReady
    starting = model.obsStatus
    model.runtime_controller.start_engine()
    startup.set_exception(RuntimeError("private engine failure details"))
    wait_until(lambda: model.obsStatus != starting, description="scene engine failure status")
    assert "private engine failure details" not in model.obsStatus
    assert not model.obsReady and not model.takeOutputs
    assert model.createScene("Editable after failure")


def _click(window, item):
    point = item.mapToScene(QPointF(item.width() / 2, item.height() / 2)).toPoint()
    QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=point)


def _visual_child(item, name):
    if item.objectName() == name:
        return item
    for child in item.childItems():
        found = _visual_child(child, name)
        if found is not None:
            return found
    return None


@pytest.mark.parametrize("packaged", [False, True], ids=["source", "archive"])
def test_quick_page_dialogs_use_the_profile_model(
    open_model,
    qt_object_owner,
    request,
    tmp_path,
    packaged,
):
    model = open_model()
    engine = QQmlApplicationEngine(qt_object_owner)
    request.addfinalizer(engine.deleteLater)
    module = "Solin.Desktop.Scenes"
    qml_root = REPO_ROOT / "src" / "solin" / "qml"
    if packaged:
        build_qml_archive(qml_root, tmp_path / "solin-qml.rcc")
        qml_root = tmp_path
    configure_qml_import_root(engine, qml_root, module)
    warnings = []
    engine.warnings.connect(warnings.extend)
    engine.setInitialProperties(
        {"scenes": model, "theme": get_theme(DEFAULT_THEME_ID).qml_palette()}
    )
    engine.loadData(b"""
        import QtQuick
        import Solin.Desktop.Scenes
        Window {
            id: root
            required property QtObject scenes
            required property var theme
            width: 580; height: 420; visible: true
            ScenesHeader {
                width: parent.width; height: 40
                page: scenePage; theme: root.theme
            }
            ScenesPage {
                id: scenePage
                y: 40; width: parent.width; height: parent.height - y
                sceneModel: root.scenes; theme: root.theme
            }
        }
    """)
    (window,) = engine.rootObjects()
    assert isinstance(window, QQuickWindow)
    request.addfinalizer(window.close)
    assert QTest.qWaitForWindowExposed(window, 3000)

    def click(name):
        def visible():
            item = _visual_child(window.contentItem(), name)
            return item is not None and item.isVisible()

        wait_until(visible, description=name)
        _click(window, _visual_child(window.contentItem(), name))

    click("desktopScenesNew")
    name = window.findChild(QQuickItem, "desktopSceneName")
    assert name is not None
    name.setProperty("text", "From Quick")
    click("desktopSceneSave")
    scene_id = model.selectedSceneId
    assert _rows(model)[-1]["name"] == "From Quick"

    click(f"desktopSceneOptions-{scene_id}")
    click("desktopSceneRenameAction")
    assert name.property("text") == "From Quick"
    name.setProperty("text", "Renamed in Quick")
    click("desktopSceneSave")
    assert _rows(model)[-1]["name"] == "Renamed in Quick"

    click(f"desktopSceneOptions-{scene_id}")
    click("desktopSceneTransitionAction")
    kind = window.findChild(QQuickItem, "desktopSceneTransitionKind")
    duration = window.findChild(QQuickItem, "desktopSceneTransitionDuration")
    assert kind is not None and duration is not None
    kind.setProperty("currentIndex", kind.indexOfValue("dissolve"))
    duration.setProperty("value", 550)
    click("desktopSceneTransitionSave")
    assert model.sceneTransition(scene_id)["duration"] == 550

    click(f"desktopSceneOptions-{scene_id}")
    click("desktopSceneDeleteAction")
    assert window.findChild(QObject, "desktopSceneDeleteDialog").property("visible")
    click("desktopSceneDelete")
    assert all(row["id"] != scene_id for row in _rows(model))
    assert not warnings, [warning.toString() for warning in warnings]
