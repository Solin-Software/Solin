from __future__ import annotations

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QMetaObject, QPointF, Qt, QTranslator, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickWindow
from PySide6.QtTest import QSignalSpy, QTest

from scripts.package_qml_runtime import build_qml_archive
from solin.bootstrap.qml_imports import configure_qml_import_root
from solin.core.playlists.storage import PlaylistRepository
from solin.desktop.playlists import create_playlists_page_model
from solin.styles.themes.registry import DEFAULT_THEME_ID, get_theme
from tests._paths import REPO_ROOT
from tests._qt import wait_until
from tests._quick import window_item


@pytest.fixture
def repository(tmp_path):
    return PlaylistRepository(tmp_path / "profile" / "playlists.json")


@pytest.fixture
def open_model(repository, qt_object_owner, request):
    def open_profile():
        model = create_playlists_page_model(repository, parent=qt_object_owner)
        request.addfinalizer(model.close)
        return model

    return open_profile


def test_playlist_edits_use_persisted_names_and_media_occurrence_policy(repository, open_model, tmp_path):
    model = open_model()
    assert model.available and not model.playlists
    assert model.createPlaylist("  Meeting  ")
    key = model.activePlaylistId
    assert key and model.activePlaylistName == "Meeting"
    assert not model.createPlaylist("ＭＥＥＴＩＮＧ")
    assert model.feedback and model.activePlaylistId == key
    assert model.renamePlaylist(key, "Talk")
    assert model.createSection(key, "Preparation")

    picture = tmp_path / "Áudio e imagem.png"
    video = tmp_path / "Video.mp4"
    for path in (picture, video):
        path.touch()
    image_url = QUrl.fromLocalFile(str(picture))
    video_url = QUrl.fromLocalFile(str(video))
    original = repository.path.read_bytes()
    assert not model.addMedia(key, [video_url, QUrl("https://example.invalid/audio.mp3")])
    assert repository.path.read_bytes() == original
    assert model.addMedia(key, [image_url, image_url, video_url, video_url])
    assert model.feedback and not model.feedbackIsError
    media = repository.load_strict()[0]["items"]
    assert [item["url"] for item in media] == [str(picture), str(video), str(video)]
    assert len({item["id"] for item in media}) == len(media)
    assert model.renameEntry(key, media[0]["id"], "<Talk image>")
    assert model.moveEntry(key, media[0]["id"], 1)
    assert not model.addMedia(key, [image_url])

    reopened = open_model()
    assert reopened.openPlaylist(key)
    assert reopened.activePlaylistName == "Talk"
    rows = reopened.treeRows
    assert [row["kind"] for row in rows] == ["section", "media", "media", "media"]
    assert rows[2]["entryId"] == media[0]["id"] and rows[2]["title"] == "<Talk image>"
    assert repository.load_strict()[0]["items"][1]["auto_title"] is False


def test_detail_uses_nested_tree_and_refreshes_after_an_external_write(repository, open_model):
    repository.save_strict([{
        "id": "playlist", "name": "Meeting",
        "items": [{"id": "file", "title": "Photo", "section_id": "part"}],
        "sections": [{"id": "section", "name": "Opening"}, {"id": "part", "name": "Part", "parent_id": "section"}],
        "markers": [{"id": "marker", "text": "Cue", "subsection_id": "part", "position": 0}],
    }])
    model = open_model()
    assert model.openPlaylist("playlist")
    assert [(row["entryId"], row["depth"]) for row in model.treeRows] == [
        ("section", 0), ("part", 1), ("marker", 2), ("file", 2),
    ]
    model.toggleSection("part")
    assert [row["entryId"] for row in model.treeRows] == ["section", "part"]

    with ThreadPoolExecutor(max_workers=1) as worker:
        worker.submit(repository.edit_strict, lambda rows: rows[0].update(name="Revised")).result(timeout=5)
    wait_until(lambda: model.activePlaylistName == "Revised", description="repository update in the detail")
    assert [row["entryId"] for row in model.treeRows] == ["section", "part"]
    model.toggleSection("part")
    assert model.moveEntry("playlist", "marker", 1)
    assert [row["entryId"] for row in model.treeRows[-2:]] == ["file", "marker"]
    assert repository.load_strict()[0]["markers"][0]["subsection_id"] == "part"


def test_media_can_be_added_inside_a_section_and_stale_targets_are_rejected(repository, open_model, tmp_path):
    model = open_model()
    assert model.createPlaylist("Meeting")
    key = model.activePlaylistId
    assert model.createSection(key, "Opening")
    section = model.treeRows[0]["entryId"]
    path = tmp_path / "clip.mp4"
    path.touch()
    url = QUrl.fromLocalFile(str(path))
    saved = repository.path.read_bytes()
    assert not model.addMedia(key, [url], "stale")
    assert repository.path.read_bytes() == saved
    assert model.addMedia(key, [url], section)
    assert model.treeRows[1]["depth"] == 1
    assert repository.load_strict()[0]["items"][0]["section_id"] == section


def test_failed_atomic_write_leaves_saved_rows_and_the_current_detail_intact(repository, open_model, monkeypatch):
    model = open_model()
    assert model.createPlaylist("Before")
    key = model.activePlaylistId
    saved = repository.path.read_bytes()

    def deny_replace(*_args):
        raise OSError("injected replacement failure")

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", deny_replace)
        assert not model.renamePlaylist(key, "Unsaved")
        assert not model.createSection(key, "Unsaved")

    assert model.feedback and model.feedbackIsError
    assert model.activePlaylistId == key
    assert model.activePlaylistName == model.playlists[0]["name"] == "Before"
    assert not model.treeRows and repository.path.read_bytes() == saved
    assert model.renamePlaylist(key, "Recovered")
    assert repository.load_strict()[0]["name"] == "Recovered"


def test_corrupt_document_and_orphaned_tree_are_never_overwritten(repository, open_model, tmp_path):
    repository.path.parent.mkdir()
    original = b'{"version":999,"playlists":[]}'
    repository.path.write_bytes(original)
    model = open_model()
    assert not model.available and model.feedback
    assert not model.createPlaylist("Unsafe")
    assert repository.path.read_bytes() == original

    repository.save_strict([{
        "id": "damaged", "name": "Damaged",
        "items": [{"id": "orphan", "section_id": "no-such-section"}],
    }])
    assert model.available and model.playlists
    assert not model.openPlaylist("damaged")
    recovered = repository.path.read_bytes()
    path = tmp_path / "image.png"
    path.touch()
    assert not model.addMedia("damaged", [QUrl.fromLocalFile(str(path))])
    assert not model.createSection("damaged", "Unsafe")
    assert model.feedback and repository.path.read_bytes() == recovered


def test_feedback_retranslates_and_formats_plural_counts(open_model, compiled_translation_catalogs, tmp_path):
    model = open_model()
    assert model.createPlaylist("Meeting")
    key = model.activePlaylistId
    path = tmp_path / "photo.png"
    path.touch()
    url = QUrl.fromLocalFile(str(path))
    assert model.addMedia(key, [url])
    assert not model.addMedia(key, [url, url])
    english = model.feedback
    assert "2" in english
    changed = QSignalSpy(model.feedbackChanged)
    translator = QTranslator()
    assert translator.load(str(compiled_translation_catalogs / "solin_pt_BR.qm"))
    assert QCoreApplication.installTranslator(translator)
    try:
        model.retranslate()
        assert changed.count() == 1
        assert model.feedback != english and "2" in model.feedback
        assert not model.renamePlaylist(key, " ")
        assert model.feedback != "Enter a name."
    finally:
        QCoreApplication.removeTranslator(translator)


@pytest.mark.parametrize("packaged", [False, True], ids=["source", "resource"])
def test_quick_mount_create_rename_and_shell_back(packaged, tmp_path):
    qml_root = REPO_ROOT / "src" / "solin" / "qml"
    if packaged:
        archive = tmp_path / "solin-qml.rcc"
        build_qml_archive(qml_root, archive)
        qml_root = tmp_path

    # Start each format with its own Qt application, engine and resource registry.
    result = subprocess.run(
        [sys.executable, "-X", "faulthandler", "-m", "tests.integration.test_desktop_playlists",
         str(qml_root), str(tmp_path)],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _exercise_quick_mount(qml_root: Path, tmp_path: Path) -> None:
    app = QGuiApplication([])
    engine = QQmlApplicationEngine()
    model = create_playlists_page_model(PlaylistRepository(tmp_path / "playlists.json"), parent=app)
    configure_qml_import_root(engine, qml_root, "Solin.Desktop", "Solin.Desktop.Playlists")
    warnings = []
    engine.warnings.connect(warnings.extend)
    media = tmp_path / "clip.mp4"
    media.touch()
    engine.setInitialProperties({
        "playlistModel": model,
        "theme": get_theme(DEFAULT_THEME_ID).qml_palette(),
        "chosenFile": QUrl.fromLocalFile(str(media)),
    })
    engine.loadData(b"""
import QtQuick
import Solin.Desktop
import Solin.Desktop.Playlists

Main {
    id: root
    required property QtObject playlistModel
    property Item playlistsPage: null
    property url chosenFile
    property list<url> chosenMedia: [chosenFile]
    property bool mediaAdded: false
    selectedDestination: "playlists"
    extendedTitleBar: false
    pageCanGoBack: !!playlistsPage && playlistsPage.canGoBack
    onBackRequested: if (playlistsPage) playlistsPage.goBack()
    headerComponent: PlaylistsHeader { page: root.playlistsPage; theme: root.theme }
    pageComponent: PlaylistsPage {
        playlistModel: root.playlistModel
        theme: root.theme
        Component.onCompleted: root.playlistsPage = this
    }
    function addChosenMedia() {
        mediaAdded = playlistModel.addMedia(playlistModel.activePlaylistId, chosenMedia)
    }
}
""")
    assert engine.rootObjects(), [warning.toString() for warning in warnings]
    window, = engine.rootObjects()
    assert isinstance(window, QQuickWindow)

    def click(name):
        item = window_item(window, name)
        assert item.isVisible() and item.isEnabled()
        pos = item.mapToScene(QPointF(item.width() / 2, item.height() / 2)).toPoint()
        QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=pos)

    def submit(value):
        wait_until(lambda: window.activeFocusItem() is not None
                   and window.activeFocusItem().objectName() == "desktopPlaylistNameField",
                   description="playlist name input focus")
        field = window_item(window, "desktopPlaylistNameField")
        field.setProperty("text", value)
        click("desktopPlaylistNameSubmit")
        wait_until(lambda: field.window() != window or not field.isVisible(),
                   description="the playlist name dialog to close")

    try:
        assert QTest.qWaitForWindowExposed(window, 3000)
        assert not window.property("canGoBack")
        click("desktopPlaylistNew")
        submit("Talk")
        assert window.property("canGoBack")
        assert window_item(window, "desktopPlaylistTree").isVisible()
        click("desktopPlaylistRename")
        submit("Updated")
        assert model.activePlaylistName == "Updated"
        assert QMetaObject.invokeMethod(window, "addChosenMedia")
        assert window.property("mediaAdded"), (
            model.feedback, [warning.toString() for warning in warnings]
        )
        assert model.treeRows[0]["title"] == "clip"
        assert QMetaObject.invokeMethod(window, "goBack")
        assert not model.activePlaylistId and not window.property("canGoBack")
        assert window_item(window, "desktopPlaylistsList").isVisible()
        click("desktopPlaylistRow-" + model.playlists[0]["playlistId"])
        assert window.property("canGoBack") and model.activePlaylistName == "Updated"
    finally:
        window.close()
        engine.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        model.close()
    assert not warnings, [warning.toString() for warning in warnings]


if __name__ == "__main__":
    _exercise_quick_mount(Path(sys.argv[1]), Path(sys.argv[2]))
