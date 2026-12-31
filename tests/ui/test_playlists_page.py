"""Playlist catalog interactions independent of navigation and filesystem dialogs."""

from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QObject, QSize, Qt, QUrl
from PySide6.QtQml import QQmlApplicationEngine, QQmlComponent
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QSignalSpy, QTest

from solin.bootstrap import UI
from tests.support.qml import qml, require_type
from tests.support.qt import owned
from tests.support.signals import wait_until
from tests.support.window_case import WindowTestCase, create_component_window


class PlaylistPageTests(WindowTestCase):
    def setUp(self):
        self.engine = owned(self, QQmlApplicationEngine())
        component = QQmlComponent(self.engine, self.engine)
        component.setData(
            b"""
            import QtQuick
            import "design"
            import "playlists"
            InteractionWindow {
                id: window
                width: 960
                height: 520
                QtObject {
                    id: catalog
                    objectName: "catalog"
                    property bool busy: false
                    property string query
                    property var entries: [
                        { context: "one", name: "First", count: 1, thumbnail: "", kind: "", temporary: false },
                        { context: "two", name: "Second", count: 0, thumbnail: "", kind: "", temporary: true }
                    ].filter(item => item.name.includes(query))
                    signal failed(string reason)
                    signal imported(url file)
                    signal exported(string key, url file)
                    function importFiles(urls) { for (const url of urls) imported(url) }
                    function exportFile(key, url) { exported(key, url) }
                    signal opened(string key)
                    signal edit(string mode, string key, string name)
                    function open(key) { opened(key) }
                    function search(text) { query = text }
                    function change(mode, key, name) { busy = true; edit(mode, key, name) }
                }
                PlaylistsPage { anchors.fill: parent; catalog: catalog }
            }""",
            QUrl.fromLocalFile(UI.as_posix() + "/"),
        )
        self.window = create_component_window(self, component)
        self.catalog = self.control("catalog")
        self.opens = QSignalSpy(self.catalog.opened)
        self.edits = QSignalSpy(self.catalog.edit)
        self.grid = self.control("playlistGrid")
        self.polish()

    def control(self, name: str):
        return qml(require_type(self.window.findChild(QObject, name), QObject))

    def polish(self):
        self.app.processEvents()
        for item in self.visual_items(self.window.contentItem()):
            item.ensurePolished()

    def test_removed_overflow_item_is_destroyed_before_its_action(self):
        wide = self.window.size()
        self.resize_window(self.window, QSize(350, wide.height()))
        self.polish()
        action = self.control("createPlaylist")
        item = next(
            obj
            for obj in self.window.findChildren(QObject)
            if obj.inherits("QQuickMenuItem") and obj.property("text") == action.property("text")
        )
        destroyed = []
        item.destroyed.connect(lambda: destroyed.append("item"))
        action.destroyed.connect(lambda: destroyed.append("action"))

        # End the fixture before the event loop can delete the removed delegate.
        self.resize_window(self.window, wide)
        self.assertTrue(self.doCleanups())
        self.assertEqual(destroyed, ["item", "action"])

    def test_keyboard_and_search_keep_the_filtered_context(self):
        self.assertGreater(self.grid.property("columns"), 1)
        self.grid.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Right)
        self.key(Qt.Key.Key_Return)
        self.assertEqual(self.opens.count(), 1)
        self.assertEqual(self.opens.at(0), ["two"])
        self.resize_window(self.window, QSize(350, 520))
        self.control("playlistSearch").setProperty("text", "Second")
        self.polish()
        self.assertEqual(self.grid.property("columns"), 1)
        self.assertEqual(self.grid.property("count"), 1)
        self.grid.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_F10, Qt.KeyboardModifier.ShiftModifier)
        self.control("editPlaylist").click()
        self.control("playlistName").setProperty("text", "  Saved  ")
        self.control("playlistEditor").accept()
        self.assertEqual(self.edits.count(), 1)
        self.assertEqual(self.edits.at(0), ["save", "two", "Saved"])
        self.assertEqual(self.opens.count(), 1)

    def test_duplicate_keeps_draft_and_allows_retry(self):
        self.control("createPlaylist").trigger(None)
        editor = self.control("playlistEditor")
        field = self.control("playlistName")
        self.assertFalse(editor.property("canSave"))
        field.setProperty("text", "First")
        editor.accept()
        self.assertEqual(self.edits.count(), 1)
        self.assertEqual(self.edits.at(0), ["create", "", "First"])
        self.catalog.failed.emit("duplicate")
        self.catalog.setProperty("busy", False)
        self.assertTrue(wait_until(editor.visibleChanged, lambda: editor.property("visible")))
        self.assertEqual(field.property("text"), "First")
        self.assertFalse(editor.property("canSave"))
        field.setProperty("text", "Other")
        self.assertTrue(editor.property("canSave"))
        editor.accept()
        self.assertEqual(self.edits.count(), 2)
        self.assertEqual(self.edits.at(1), ["create", "", "Other"])

    def test_transfer_dialogs_pass_local_urls_and_preserve_the_export_context(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        source = root / "Import.jwlplaylist"
        source.touch()
        imported = QSignalSpy(self.catalog.imported)
        exported = QSignalSpy(self.catalog.exported)
        importer = self.control("playlistImport")
        self.assertTrue(importer.setProperty("selectedFile", QUrl.fromLocalFile(str(source))))
        importer.accepted.emit()
        self.assertEqual(imported.count(), 1)
        self.assertEqual(imported.at(0)[0], QUrl.fromLocalFile(str(source)))
        exporter = self.control("playlistExport")
        target = QUrl.fromLocalFile(str(root / "Export.solinplaylist"))
        self.assertTrue(exporter.setProperty("key", "two"))
        self.assertTrue(exporter.setProperty("selectedFile", target))
        exporter.accepted.emit()
        self.assertEqual(exported.count(), 1)
        self.assertEqual(exported.at(0), ["two", target])

    def test_touch_hold_can_rename_without_opening_the_playlist(self):
        card = require_type(self.grid.property("currentItem"), QQuickItem)
        self.hold_for_popup(card.mapToScene(card.boundingRect().center()).toPoint())
        self.assertTrue(self.control("playlistMenu").property("visible"))
        self.control("editPlaylist").click()
        field = self.control("playlistName")
        self.assertEqual(field.property("text"), "First")
        field.setProperty("text", "New")
        self.control("playlistEditor").accept()
        self.assertEqual(self.edits.count(), 1)
        self.assertEqual(self.edits.at(0), ["rename", "one", "New"])
        self.assertEqual(self.opens.count(), 0)

    def test_context_actions_never_open_or_delete_without_confirmation(self):
        card = require_type(self.grid.property("currentItem"), QQuickItem)
        point = card.mapToScene(card.boundingRect().center()).toPoint()
        QTest.mouseClick(self.window, Qt.MouseButton.RightButton, pos=point)
        self.assertTrue(self.control("playlistMenu").property("visible"))
        self.control("removePlaylist").click()
        removal = self.control("confirmPlaylistRemoval")
        self.assertTrue(removal.property("visible"))
        removal.reject()
        self.assertEqual(self.edits.count(), 0)
        self.grid.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Menu)
        self.control("removePlaylist").click()
        removal.accept()
        self.assertEqual(self.edits.count(), 1)
        self.assertEqual(self.edits.at(0), ["remove", "one", ""])
        self.assertFalse(self.opens.count())
