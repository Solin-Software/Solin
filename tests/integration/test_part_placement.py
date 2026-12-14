"""Part shortcuts follow the shared placement policy in both media trees."""

from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtQuickWidgets import QQuickWidget

from solin.core.playlists.part_items import PartChoices, part_url
from solin.core.playlists.tree_editing import insert_playlist_media
from solin.ui.qml.host import configure_qml_host
from solin.ui.qml.media_tree.model import MediaTreeSource
from solin.ui.qml.media_tree.placement import MediaPlacementBridge
from solin.ui.qml.playlist.bridge import PlaylistEditBridge
from solin.ui.qml.playlist.visuals import PlaylistIconProvider, PlaylistThumbnailProvider
from solin.widgets.meetings.tree_controller import MeetingTreeController
from solin.widgets.playlist.dialogs import PartDialog
from solin.widgets.playlist.widget import PlaylistEditView
from tests._qt import dispose_widget, key_click, show_and_activate, wait_until


@pytest.mark.parametrize("hosting", [False, True])
def test_scene_shortcuts_are_available_with_both_providers(hosting):
    dialog = PartDialog(PartChoices((("stage", "Stage"),), include_participants=hosting))
    try:
        assert dialog.scene_combo.findData("stage") >= 0
        assert (dialog.scene_combo.findData("") >= 0) is hosting
        assert dialog.scene_id() == ("" if hosting else "stage")
    finally:
        dispose_widget(dialog)


@pytest.fixture
def playlist(monkeypatch):
    monkeypatch.setattr(PartDialog, "choose", lambda choices, parent: ("Reading", "stage"))
    data = {"id": "list", "items": [], "sections": [{"id": "a"}, {"id": "b"}]}
    saves = []
    view = SimpleNamespace(
        bridge=PlaylistEditBridge(), _pl=data,
        _media_tree_runtime=SimpleNamespace(part_choices=PartChoices),
        _tree_session=SimpleNamespace(
            generation=1, insert_media=lambda target, index, items: insert_playlist_media(data, target, index, items),
        ),
        _save=lambda: saves.append(True), _sync_playlist_chrome=lambda **kw: None,
    )
    return view, saves


def test_playlist_placement_cancels_and_inserts_once_in_the_chosen_section(playlist):
    view, saves = playlist
    picker = view.bridge.partPlacement
    PlaylistEditView._create_part(view)
    assert picker.showPlacement and not saves
    picker.cancelSelection()
    assert not view._pl["items"] and not saves
    PlaylistEditView._create_part(view)
    picker.confirmPlacement("section:b")
    picker.confirmPlacement("bottom")
    assert len(saves) == 1
    assert [(item["section_id"], item["url"]) for item in view._pl["items"]] == [("b", part_url("stage"))]


def test_part_never_moves_to_a_new_playlist_or_falls_back_from_a_deleted_section(playlist):
    view, saves = playlist
    PlaylistEditView._create_part(view)
    view._tree_session.generation += 1
    view.bridge.partPlacement.confirmPlacement("top")
    PlaylistEditView._create_part(view)
    view._pl["sections"].pop()
    view.bridge.partPlacement.confirmPlacement("section:b")
    assert not saves and not view._pl["items"]
    PlaylistEditView._create_part(view)
    assert not view.bridge.partPlacement.showPlacement and len(saves) == 1


def test_meeting_uses_the_same_position_picker(monkeypatch, qt_object_owner):
    monkeypatch.setattr(PartDialog, "choose", lambda choices, parent: ("Reading", "stage"))
    inserted = []
    controller = SimpleNamespace(
        _media_tree_runtime=SimpleNamespace(part_choices=PartChoices),
        parent=lambda: None, _tree_session=SimpleNamespace(generation=1),
        placement_playlist_ref=lambda: {"sections": [{"id": "a"}, {"id": "b"}]},
        partPlacement=MediaPlacementBridge(qt_object_owner), add_part=lambda *args: inserted.append(args),
    )
    MeetingTreeController.newPartClicked(controller)
    assert not inserted
    controller.partPlacement.confirmPlacement("section:a")
    assert inserted == [("Reading", "stage", "section:a", 0)]


def test_playlist_part_picker_opens_and_cancels_from_keyboard(playlist, request):
    view, saves = playlist
    widget = QQuickWidget()
    request.addfinalizer(lambda: dispose_widget(widget))
    widget.resize(640, 480)
    configure_qml_host(
        widget, type_name="PlaylistEditView", clear_color="#000000",
        image_providers={"playlisticons": PlaylistIconProvider(), "playlistthumbs": PlaylistThumbnailProvider({})},
        context_properties={"controller": view.bridge, "playlistTreeSource": MediaTreeSource("playlist:list", widget),
                            "playbackProtection": None},
    )
    show_and_activate(widget)
    PlaylistEditView._create_part(view)
    wait_until(lambda: widget.quickWindow().activeFocusItem() is not None and
               widget.quickWindow().activeFocusItem().objectName() == "mediaPlacementOption",
               description="Part placement keyboard focus")
    key_click(widget, Qt.Key.Key_Escape)
    wait_until(lambda: not view.bridge.partPlacement.showPlacement, description="Part placement cancelled")
    assert not saves and not view._pl["items"]
