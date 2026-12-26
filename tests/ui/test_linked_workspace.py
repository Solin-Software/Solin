# pyright: strict
"""Linked playlists through the real workspace, profile database and temporary folders."""

from pathlib import Path

from PySide6.QtCore import QObject, Qt, QUrl
from PySide6.QtQuick import QQuickItem

from solin.features.ingest.controller import Ingest
from solin.features.media_tree.controller import MediaTree
from solin.features.playlists.presenter import PlaylistCatalog, Playlists
from solin.features.profiles.session import ProfileSession
from tests.support.playback import audio_file, simulate_playback
from tests.support.qml import QQmlListReference, qml, require_type
from tests.support.signals import wait_until
from tests.support.window_case import ShellCase


class LinkedWorkspaceTests(ShellCase):
    def setUp(self) -> None:
        simulate_playback(self)
        super().setUp()
        self.session = require_type(self.workspace.property("session"), ProfileSession)
        self.personal = require_type(self.session.property("playlists"), Playlists)
        self.linked = require_type(self.personal.property("linked"), PlaylistCatalog)
        self.root = self.database.with_name("Shared")
        self.folder = self.root / "Music #1"
        self.folder.mkdir(parents=True)

    def control(self, name: str):
        root = self.window if name.startswith("destination") else self.page
        return qml(require_type(root.findChild(QObject, name), QObject))

    def tab(self, name: str, index: int) -> None:
        tabs = QQmlListReference(self.control(name), "contentChildren")
        qml(tabs.at(index)).click()

    def link(self) -> None:
        self.session.settings.selectLinkedFolder(QUrl.fromLocalFile(str(self.root)))
        self.assertTrue(wait_until(self.linked.changed, lambda: self.ready() and bool(self.linked.items)))

    def ready(self) -> bool:
        return bool(
            self.linked.property("available") and not self.linked.busy and not self.linked.property("status")
        )

    def linked_grid(self) -> QQuickItem:
        self.open_section("playlists")
        self.page = require_type(self.stack().property("currentItem"), QQuickItem)
        self.tab("playlistTabs", 1)
        self.assertTrue(wait_until(self.linked.changed, self.ready))
        grid = require_type(self.control("playlistGrid"), QQuickItem)
        self.engine.incubationController().incubateFor(1000)
        qml(grid).forceLayout()
        self.assertEqual(grid.property("count"), 1)
        grid.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        return grid

    def test_open_discovered_playlist_and_return_to_its_catalog(self) -> None:
        source = self.folder / "Intro.wav"
        audio_file(source)
        (self.root / "2026-12-16 MW").mkdir()
        self.open_section("playlists")
        self.page = require_type(self.stack().property("currentItem"), QQuickItem)
        self.assertFalse(self.control("playlistTabs").property("visible"))
        self.link()
        self.linked_grid()
        self.key(Qt.Key.Key_Return)
        self.assertTrue(wait_until(self.linked.opened, lambda: self.linked.property("current") is not None))
        self.wait_for_stack(self.stack())
        detail = require_type(self.stack().property("currentItem"), QQuickItem)
        tree = require_type(detail.property("store"), MediaTree)
        self.assertIs(tree, self.linked.current)
        self.assertEqual(detail.property("title"), self.folder.name)
        self.assertTrue(wait_until(tree.stateChanged, lambda: bool(tree.ready)))
        self.assertEqual(tuple(map(Path, tree.tree.paths)), (source,))
        self.assertIsNone(self.personal.current)
        self.back(Qt.FocusReason.ShortcutFocusReason)
        self.wait_for_stack(self.stack())
        self.assertEqual(self.control("playlistTabs").property("currentIndex"), 1)
        self.session.settings.setLinkedFolderPath("")
        self.assertFalse(self.control("playlistTabs").property("visible"))
        self.assertTrue(source.is_file())

    def test_external_arrival_refreshes_open_tree_and_disconnect_closes_it(self) -> None:
        self.link()
        self.linked_grid()
        self.key(Qt.Key.Key_Return)
        self.assertTrue(wait_until(self.linked.opened, lambda: self.linked.property("current") is not None))
        self.wait_for_stack(self.stack())
        tree = require_type(self.linked.current, MediaTree)
        self.assertTrue(wait_until(tree.stateChanged, lambda: bool(tree.ready)))
        source = self.folder / "Arrival.wav"
        audio_file(source)
        self.assertTrue(wait_until(tree.stateChanged, lambda: str(source) in tree.tree.paths))
        self.session.settings.setLinkedFolderPath("")
        self.wait_for_stack(self.stack())
        self.assertIs(self.stack().property("currentItem"), self.page)
        self.assertTrue(source.exists())

    def test_destination_copies_into_only_the_confirmed_existing_folder(self) -> None:
        other = self.root / "Other"
        other.mkdir()
        self.link()
        ingest = require_type(self.session.property("ingest"), Ingest)
        source = self.database.with_name("Transfer.wav")
        audio_file(source)
        ingest.offer_file(source)
        dialog = self.control("destinationDialog")
        self.assertTrue(wait_until(dialog.opened, lambda: dialog.property("opened")))
        self.tab("destinationTabs", 2)
        choices = self.control("destinationLinkedFolders")
        self.assertEqual(choices.property("count"), 2)
        self.control("destinationLinkedSearch").setProperty("text", self.folder.name)
        self.engine.incubationController().incubateFor(1000)
        choices.forceLayout()
        self.assertEqual(choices.property("count"), 1)
        qml(require_type(choices.property("currentItem"), QObject)).click()
        self.assertTrue(dialog.property("canSave"))
        dialog.accept()
        target = self.folder / source.name
        self.assertTrue(wait_until(self.linked.changed, lambda: self.ready() and target.is_file()))
        self.assertEqual(target.read_bytes(), source.read_bytes())
        self.assertFalse((other / source.name).exists())
        self.assertFalse(self.personal.items)
        self.assertIsNone(self.linked.current)

    def test_duplicate_folder_keeps_the_draft_and_allows_creation_under_a_new_name(self) -> None:
        self.link()
        self.linked_grid()
        self.control("createPlaylist").trigger(None)
        editor = self.control("playlistEditor")
        field = self.control("playlistName")
        field.setProperty("text", self.folder.name)
        editor.accept()
        self.assertTrue(wait_until(self.linked.failed, None))
        self.assertTrue(wait_until(editor.opened, lambda: editor.property("opened")))
        self.assertFalse(editor.property("canSave"))
        self.assertEqual(field.property("text"), self.folder.name)
        field.setProperty("text", "Encore")
        editor.accept()
        self.assertTrue(wait_until(self.linked.changed, lambda: self.ready() and len(self.linked.items) == 2))
        self.assertTrue((self.root / "Encore").is_dir())
        self.assertFalse(self.personal.items)

    def test_deleting_a_linked_playlist_requires_confirmation_and_preserves_siblings(self) -> None:
        source = self.folder / "Intro.wav"
        audio_file(source)
        sibling = self.root / "Keep.txt"
        sibling.write_text("Keep", encoding="utf-8")
        self.link()
        grid = self.linked_grid()
        self.key(Qt.Key.Key_Menu)
        self.control("removePlaylist").click()
        confirm = self.control("confirmPlaylistRemoval")
        self.assertTrue(confirm.property("visible"))
        confirm.reject()
        self.assertTrue(source.is_file())
        grid.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Menu)
        self.control("removePlaylist").click()
        confirm.accept()
        self.assertTrue(wait_until(self.linked.changed, lambda: self.ready() and not self.linked.items))
        self.assertFalse(self.folder.exists())
        self.assertTrue(sibling.is_file())
        self.assertEqual(grid.property("count"), 0)
