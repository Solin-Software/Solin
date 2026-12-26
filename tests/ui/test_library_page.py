"""Library interactions with a private profile and no provider or player I/O."""

from unittest.mock import patch

from PySide6.QtCore import QObject, Qt
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QSignalSpy, QTest

from solin.core.jw import music
from solin.core.jw.music import MusicCollection, MusicKey, MusicTrack, MusicVariant
from solin.core.media.catalog import MediaCatalog, download_path
from solin.features.playback.queue import Order
from solin.features.profiles.session import ProfileSession
from tests.support.playback import simulate_playback
from tests.support.qml import QQmlListReference, qml, require_type
from tests.support.signals import wait_until
from tests.support.window_case import ShellCase


def collection(key: MusicKey) -> MusicCollection:
    tracks = tuple(
        MusicTrack(
            f"track-{number}",
            f"Title {number}",
            90000,
            number if key.kind == "songs" else None,
            "",
            (MusicVariant(720 if key.video else 0, f"https://example.invalid/{number}.mp4"),),
        )
        for number in range(1, 13)
    )
    return MusicCollection(key, "Album", tracks)


class LibraryPageTests(ShellCase):
    def setUp(self):
        simulate_playback(self)
        self.enterContext(patch.object(music, "fetch_music", side_effect=collection))
        super().setUp()
        self.session = require_type(self.workspace.property("session"), ProfileSession)
        self.request = self.enterContext(patch.object(self.session.player, "request"))
        self.open_section("library")
        self.catalog = qml(self.session.property("library"))
        self.offline = qml(self.session.property("offline"))
        self.assertTrue(
            wait_until(self.catalog.changed, lambda: self.catalog.count == 12 and not self.catalog.checking)
        )
        self.polish()

    def polish(self):
        self.app.processEvents()
        self.engine.incubationController().incubateFor(1000)
        for item in self.visual_items(self.window.contentItem()):
            item.ensurePolished()

    def item(self, name: str) -> QQuickItem:
        return next(
            i
            for i in self.visual_items(self.window.contentItem())
            if i.objectName() == name and i.isVisible()
        )

    def popup(self, name: str):
        self.panel = self.item("catalogList" if name == "confirmBatch" else "offlineList").parentItem()
        return qml(require_type(self.panel.findChild(QObject, name), QObject))

    def tab(self, index: int):
        tabs = QQmlListReference(self.item("libraryTabs"), "contentChildren")
        qml(tabs.at(index)).click()
        self.polish()

    def open_downloads(self):
        cat = MediaCatalog(self.database)
        cat.downloads.mkdir(exist_ok=True)
        for index in range(2):
            url = f"https://example.invalid/file-{index}.mp3"
            path = download_path(cat.downloads, url)
            path.write_bytes(b"media")
            cat.record_download(path, 5, url, title=f"File {index}")
        self.tab(2)
        self.assertTrue(
            wait_until(self.offline.changed, lambda: not self.offline.busy and self.offline.totalCount == 2)
        )
        self.polish()
        return require_type(self.item("offlineList").property("currentItem"), QQuickItem)

    def test_search_does_not_limit_playback_or_batch_and_tabs_keep_their_queries(self):
        search = self.item("librarySearch")
        search.setProperty("text", "2")
        self.polish()
        tracks = self.item("catalogList")
        self.assertEqual(tracks.property("count"), 1)
        tracks.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        args, kwargs = self.request.call_args
        self.assertEqual(len(tuple(args[0])), 12)
        self.assertEqual(args[1], "track-2")
        self.assertFalse(kwargs)
        for name, mode in (("playAll", Order.NEXT), ("shuffleAll", Order.RANDOM)):
            qml(self.item(name)).click()
            self.assertEqual(self.request.call_args.kwargs["order"], mode)
        qml(self.item("downloadAll")).click()
        confirm = self.popup("confirmBatch")
        self.assertTrue(confirm.property("visible"))
        self.assertEqual(confirm.property("count"), 12)
        confirm.reject()
        self.assertFalse(self.catalog.batchActive)
        self.tab(1)
        self.assertEqual(search.property("text"), "")
        self.tab(0)
        self.assertEqual(search.property("text"), "2")

    def test_transfer_actions_follow_the_row_and_retire_when_downloaded(self):
        tracks = self.item("catalogList")
        tracks.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        row = require_type(tracks.property("currentItem"), QQuickItem)
        play = self.window.activeFocusItem()
        more = require_type(row.findChild(QQuickItem, "fileActions"), QQuickItem)
        self.key(Qt.Key.Key_Right)
        self.assertTrue(self.item("trackDownload").hasActiveFocus())
        self.key(Qt.Key.Key_Right)
        self.assertTrue(more.hasActiveFocus())
        self.key(Qt.Key.Key_Left)
        self.assertTrue(self.item("trackDownload").hasActiveFocus())
        rows = self.catalog.rows
        url = rows.items[0].item.url
        rows.transfer(url, "ready", 1.0, str(self.database.with_name("song.mp4")))
        self.polish()
        self.assertIsNone(row.property("downloadButton"))
        self.assertIs(self.window.activeFocusItem(), play)
        self.key(Qt.Key.Key_Right)
        self.assertTrue(more.hasActiveFocus())
        self.request.assert_not_called()

    def test_add_to_from_catalog_and_downloads_requests_destination_without_playing(self):
        ingest = qml(self.session.property("ingest"))
        destinations = QSignalSpy(ingest.chooseDestination)
        self.item("catalogList").forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_F10, Qt.KeyboardModifier.ShiftModifier)
        self.polish()
        qml(self.item("sendMedia")).click()
        self.assertEqual(destinations.count(), 1)
        self.key(Qt.Key.Key_Escape)
        self.assertTrue(wait_until(ingest.changed, lambda: not ingest.busy))
        self.open_downloads()
        qml(self.item("fileActions")).click()
        self.polish()
        qml(self.item("sendMedia")).click()
        self.assertEqual(destinations.count(), 2)
        self.request.assert_not_called()
        self.key(Qt.Key.Key_Escape)

    def test_picker_selects_filtered_clip_without_changing_the_library(self):
        self.item("librarySearch").setProperty("text", "2")
        ingest = qml(self.session.property("ingest"))
        playlists = qml(self.session.property("playlists"))
        playlists.create("Music", ())
        self.assertTrue(wait_until(playlists.opened, lambda: playlists.current is not None))
        tree = playlists.current
        self.assertTrue(wait_until(tree.stateChanged, lambda: tree.ready))
        ingest.music(tree)
        self.polish()
        tabs = QQmlListReference(self.item("musicTabs"), "contentChildren")
        qml(tabs.at(1)).click()
        search = self.item("musicSearch")
        search.setProperty("text", "Title 12")
        self.polish()
        search.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Down)
        self.key(Qt.Key.Key_Return)
        self.assertTrue(wait_until(tree.stateChanged, lambda: bool(tree.tree.nodes) and tree.ready))
        self.assertEqual(tree.tree.nodes[-1].media_type, "audio")
        self.assertEqual(tree.tree.nodes[-1].path, "https://example.invalid/12.mp4")
        self.assertEqual((self.catalog.section, self.catalog.query), ("video", "2"))
        self.request.assert_not_called()

    def test_context_selection_and_escape_do_not_play_the_file(self):
        row = self.open_downloads()
        check = require_type(row.findChild(QQuickItem, "selectFile"), QQuickItem)
        self.assertFalse(check.isVisible())
        center = row.mapToScene(row.boundingRect().center()).toPoint()
        QTest.mouseClick(self.window, Qt.MouseButton.RightButton, Qt.KeyboardModifier.NoModifier, center)
        self.polish()
        qml(self.item("selectDownload")).click()
        self.polish()
        self.assertEqual(self.offline.selectedCount, 1)
        self.assertTrue(check.isVisible())
        files = self.item("offlineList")
        files.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.offline.selectedCount, 2)
        self.key(Qt.Key.Key_Escape)
        self.assertEqual(self.offline.selectedCount, 0)
        self.assertFalse(check.isVisible())
        self.request.assert_not_called()
        self.key(Qt.Key.Key_Return)
        self.request.assert_called_once()

    def test_holding_left_mouse_preserves_primary_action_without_a_context_menu(self):
        row = self.open_downloads()
        center = row.mapToScene(row.boundingRect().center()).toPoint()
        changed = QSignalSpy(self.popup("fileMenu").visibleChanged)
        QTest.mousePress(self.window, Qt.MouseButton.LeftButton, pos=center)
        try:
            self.assertFalse(changed.wait(self.app.styleHints().mousePressAndHoldInterval() + 200))
            self.request.assert_not_called()
        finally:
            QTest.mouseRelease(self.window, Qt.MouseButton.LeftButton, pos=center)
        self.assertEqual(changed.count(), 0)
        self.request.assert_called_once()

    def test_hold_and_keyboard_offer_the_same_file_commands_without_playback(self):
        row = self.open_downloads()
        center = row.mapToScene(row.boundingRect().center()).toPoint()
        menu = self.popup("fileMenu")
        self.hold_for_popup(center)
        self.assertTrue(menu.property("visible"))
        menu.close()
        self.item("offlineList").forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_F10, Qt.KeyboardModifier.ShiftModifier)
        self.assertTrue(menu.property("visible"))
        self.request.assert_not_called()
        self.key(Qt.Key.Key_Escape)
        self.assertTrue(wait_until(menu.visibleChanged, lambda: not menu.property("visible")))
        self.key(Qt.Key.Key_Return)
        self.request.assert_called_once()

    def test_sort_does_not_start_selection_and_single_delete_requires_confirmation(self):
        self.open_downloads()
        qml(self.item("sortDownloads")).click()
        self.polish()
        qml(self.item("sortByDate")).click()
        self.assertEqual(self.offline.sortOrder, "-date")
        self.polish()
        qml(self.item("fileActions")).click()
        self.polish()
        qml(self.item("deleteDownload")).click()
        confirm = self.popup("deleteDownloads")
        self.assertTrue(confirm.property("visible"))
        confirm.reject()
        self.assertEqual(self.offline.selectedCount, 0)
        self.assertEqual(self.offline.totalCount, 2)
        self.request.assert_not_called()
