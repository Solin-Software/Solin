from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QMetaObject, QObject, QPointF, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtQuick import QQuickItem
from PySide6.QtQuickWidgets import QQuickWidget
from PySide6.QtTest import QTest

from solin.controllers.media_operation_coordinator import MediaOperationCoordinator
from solin.core.media.thumbnail_identity import thumbnail_source_fingerprint, thumbnail_storage_id
from solin.core.media.thumbnail_store import ThumbnailStore
from solin.ui.qml.playlist.covers import CatalogCover, resolve_cover_path
from solin.widgets.playlist.list_view import PlaylistListView
from tests._qt import dispose_widget, wait_until


def _visual_items(root: QQuickItem, name: str):
    if root.objectName() == name:
        yield root
    for child in root.childItems():
        yield from _visual_items(child, name)


@pytest.fixture
def catalog_page(tmp_path):
    image = QImage(80, 40, QImage.Format.Format_RGB32)
    image.fill(QColor("#305c94"))
    image_path = tmp_path / "cover.png"
    assert image.save(str(image_path))
    playlists = [
        {"id": "music", "name": "Músicas de abertura", "items": [
            {"id": "image", "url": str(image_path), "type": "image"},
        ]},
        {"id": "talk", "name": "Discurso público", "items": []},
    ]
    operations = MediaOperationCoordinator()
    view = PlaylistListView(
        playlists, None,
        persist_playlists=Mock(),
        watched_folder_file_store=None,
        watched_folder_playlist_store=None,
        media_tree_runtime=SimpleNamespace(operations=operations),
        media_cache_dir=tmp_path,
        schedule_cleanup=Mock(),
        defer_qml=True,
    )
    try:
        view.resize(920, 510)
        view.show()
        quick = view.findChild(QQuickWidget)
        wait_until(lambda: quick.rootObject() is not None, description="playlist catalog QML")
        yield view, quick.rootObject()
    finally:
        view.cleanup()
        assert not operations.shutdown(wait_ms=5000)
        dispose_widget(view)


def test_catalog_search_reuses_the_grid_and_opens_the_filtered_playlist(catalog_page):
    view, root = catalog_page
    grid = root.findChild(QObject, "playlistCatalogGrid")
    search = root.findChild(QObject, "playlistCatalogSearch")
    linked = root.findChild(QQuickItem, "linkedPlaylistsTab")
    assert not linked.isVisible()
    assert grid.property("count") == 2
    assert search.property("searchIcon")
    wait_until(
        lambda: any(item.property("entryKey") == "talk"
                    for item in _visual_items(grid, "playlistCatalogCard")),
        description="playlist without cover",
    )
    no_cover = next(item for item in _visual_items(grid, "playlistCatalogCard")
                    if item.property("entryKey") == "talk")
    assert next(_visual_items(no_cover, "playlistCoverPlaceholder")).isVisible()

    assert search.setProperty("text", "ABERTURA musicas")
    assert grid.property("count") == 1
    wait_until(
        lambda: any(item.property("entryKey") == "music"
                    for item in _visual_items(grid, "playlistCatalogCard")),
        description="matching card",
    )
    card = next(item for item in _visual_items(grid, "playlistCatalogCard")
                if item.property("entryKey") == "music")
    cover = next(_visual_items(card, "playlistCardCover"))
    wait_until(lambda: cover.implicitWidth() > 1, description="asynchronous playlist cover")
    assert cover.width() == cover.height()
    wait_until(
        lambda: not next(_visual_items(card, "playlistCoverPlaceholder")).isVisible(),
        description="placeholder disappears once the thumbnail is ready",
    )
    requested = Mock()
    view.open_playlist.connect(requested)
    assert QMetaObject.invokeMethod(next(_visual_items(card, "playlistCardOpen")), "click")
    requested.assert_called_once_with("music")

    assert search.setProperty("text", "does not match")
    assert grid.property("count") == 0
    assert search.setProperty("text", "")
    assert grid.property("count") == 2


def test_card_menu_closes_when_the_catalog_is_hidden(catalog_page):
    view, root = catalog_page
    grid = root.findChild(QObject, "playlistCatalogGrid")
    wait_until(lambda: any(_visual_items(grid, "playlistCardActions")), description="card actions")
    actions = next(_visual_items(grid, "playlistCardActions"))
    menu = root.findChild(QObject, "playlistEntryMenu")
    assert QMetaObject.invokeMethod(actions, "click")
    wait_until(lambda: bool(menu.property("opened")), description="open card menu")
    view.hide()
    wait_until(lambda: not menu.property("visible"), description="hidden catalog menu")
    view.show()
    assert not menu.property("visible")


def test_search_wraps_below_the_tabs_before_they_overlap(catalog_page):
    view, root = catalog_page
    view.resize(1240, 510)
    view.catalog.set_status(True, "ready", True)
    personal = root.findChild(QQuickItem, "personalPlaylistsTab")
    linked = root.findChild(QQuickItem, "linkedPlaylistsTab")
    search = root.findChild(QQuickItem, "playlistCatalogSearch")
    # Exercise wider labels independently of the system language and font.
    assert personal.setProperty("text", "Minhas playlists pessoais")
    assert linked.setProperty("text", "Playlists da pasta vinculada")

    def tabs_and_search_are_inline():
        field, tab = search.mapToScene(QPointF()), linked.mapToScene(QPointF())
        return field.y() < tab.y() + linked.height() and field.x() >= tab.x() + linked.width()

    wait_until(tabs_and_search_are_inline, description="one-row playlist toolbar")
    assert search.setProperty("text", "músicas")
    view.findChild(QQuickWidget).setFocus()
    search.forceActiveFocus()
    view.resize(560, 510)
    wait_until(
        lambda: search.mapToScene(QPointF()).y() >= linked.mapToScene(QPointF()).y() + linked.height(),
        description="search wraps before reaching the tabs",
        timeout_ms=1000,
    )
    assert search.hasActiveFocus()
    assert search.property("text") == "músicas"

    view.resize(1240, 510)
    wait_until(tabs_and_search_are_inline, description="playlist toolbar rejoins one row")


def test_arrow_navigation_skips_disabled_cards(catalog_page):
    view, root = catalog_page
    view.resize(1020, 510)
    view._playlists.append({"id": "support", "name": "Support"})
    view.refresh()
    view.catalog.personal.set_enabled("talk", False)
    grid = root.findChild(QObject, "playlistCatalogGrid")
    wait_until(lambda: len(list(_visual_items(grid, "playlistCardOpen"))) == 3,
               description="three playlist cards")
    cards = {item.property("entryKey"): item for item in _visual_items(grid, "playlistCatalogCard")}
    first = next(_visual_items(cards["music"], "playlistCardOpen"))
    last = next(_visual_items(cards["support"], "playlistCardOpen"))
    quick = view.findChild(QQuickWidget)
    quick.setFocus()
    first.forceActiveFocus()
    QTest.keyClick(quick, Qt.Key.Key_Right)
    wait_until(last.hasActiveFocus, description="keyboard skips unavailable card")
    opened = Mock()
    view.open_playlist.connect(opened)
    QTest.keyClick(quick, Qt.Key.Key_Return)
    opened.assert_called_once_with("support")


def test_cover_provider_uses_source_bound_cache_and_falls_back_for_missing_art(tmp_path):
    store = ThumbnailStore(tmp_path / "thumbnails")
    source = "https://cdn.example/video.mp4"
    artwork = "https://cdn.example/cover.jpg"
    jpeg = QImage(120, 70, QImage.Format.Format_RGB32)
    jpeg.fill(QColor("#aa4433"))
    filename = tmp_path / "cover.jpg"
    assert jpeg.save(str(filename))
    cache_id = thumbnail_storage_id("video", source)
    store.copy_from(cache_id, filename, source_signature=thumbnail_source_fingerprint(artwork))
    valid = CatalogCover("video", source, "video", artwork)
    stale = CatalogCover("video", source, "video", "https://cdn.example/replacement.jpg")
    assert resolve_cover_path(valid, store, tmp_path / "media") == str(store.path(cache_id))
    assert not resolve_cover_path(stale, store, tmp_path / "media")
