# pyright: strict
"""Exercise folder interactions without opening files or mutating a shared directory."""

from PySide6.QtCore import QObject, QSize, Qt, QUrl
from PySide6.QtQml import QQmlApplicationEngine, QQmlComponent
from PySide6.QtQuick import QQuickWindow
from PySide6.QtTest import QSignalSpy

from solin.bootstrap import UI
from tests.support.qml import QQmlListReference, qml, require_type
from tests.support.qt import owned
from tests.support.signals import wait_until
from tests.support.window_case import WindowTestCase


class LinkedFolderControls(WindowTestCase):
    def load(self, body: bytes) -> None:
        self.engine = owned(self, QQmlApplicationEngine())
        component = QQmlComponent(self.engine, self.engine)
        component.setData(
            b"""
            import QtQuick
            import "design"
            import "meetings"
            import "playlists"
            import "ingest"
            InteractionWindow {
                width: 780
                height: 520
                QtObject {
                    id: shared
                    objectName: "shared"
                    property bool configured: true
                    property bool available: true
                    property bool exists: true
                    property bool active: false
                    property bool busy: false
                    property string status
                    property string path: "/shared/meeting"
                    signal perform(string action)
                    signal failed(string reason)
                    property string query
                    property var entries: [{context: "dir", name: "Folder", count: 2, kind: "",
                                            thumbnail: "", temporary: false}].filter(e => e.name.includes(query))
                    signal change(string mode, string key, string name)
                    signal resetSync(string key)
                    signal showFolder(string key)
                    signal open(string key)
                    signal refresh()
                    function search(text) { query = text }
                }
            """
            + body
            + b"}",
            QUrl.fromLocalFile(UI.as_posix() + "/"),
        )
        self.assertTrue(component.isReady(), component.errorString())
        self.window = owned(self, require_type(component.create(), QQuickWindow))
        self.shared = self.control("shared")
        self.polish()

    def control(self, name: str):
        return qml(require_type(self.window.findChild(QObject, name), QObject))

    def polish(self) -> None:
        self.app.processEvents()
        for item in self.visual_items(self.window.contentItem()):
            item.ensurePolished()

    def tab(self, name: str, index: int) -> None:
        tabs = QQmlListReference(self.control(name), "contentChildren")
        qml(tabs.at(index)).click()
        self.polish()

    def catalog(self) -> None:
        self.load(b"""
            PlaylistsPage {
                anchors.fill: parent
                catalog: QtObject {
                    property QtObject linked: shared
                    property bool busy: false
                    property var entries: []
                    signal failed(string reason)
                    function search(text) {}
                }
            }
        """)
        self.grid = self.control("playlistGrid")
        self.tab("playlistTabs", 1)

    def command(self, name: str) -> None:
        self.grid.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Menu)
        self.assertTrue(self.control("playlistMenu").property("visible"))
        self.control(name).click()

    def test_switching_to_folders_applies_the_current_search_and_refreshes(self):
        self.catalog()
        self.tab("playlistTabs", 0)
        self.control("playlistSearch").setProperty("text", "absent")
        refresh = QSignalSpy(self.shared.refresh)
        self.tab("playlistTabs", 1)
        self.assertEqual(refresh.count(), 1)
        self.assertEqual(self.grid.property("count"), 0)

    def test_catalog_filters_and_routes_to_the_active_provider(self):
        self.catalog()
        opened = QSignalSpy(self.shared.open)
        shown = QSignalSpy(self.shared.showFolder)
        edits = QSignalSpy(self.shared.change)
        search = self.control("playlistSearch")
        search.setProperty("text", "absent")
        self.assertEqual(self.grid.property("count"), 0)
        search.setProperty("text", "Fold")
        self.polish()
        self.assertEqual(self.grid.property("count"), 1)
        self.command("showPlaylistFolder")
        self.assertEqual(shown.at(0), ["dir"])
        self.grid.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        self.assertEqual(opened.at(0), ["dir"])
        self.shared.setProperty("available", False)
        self.assertFalse(self.control("createPlaylist").property("enabled"))
        self.shared.setProperty("available", True)
        self.command("editPlaylist")
        self.control("playlistName").setProperty("text", "Other")
        self.control("playlistEditor").accept()
        self.assertEqual(edits.at(0), ["rename", "dir", "Other"])
        self.shared.setProperty("configured", False)
        self.assertFalse(self.control("playlistTabs").property("visible"))
        self.assertEqual(self.grid.property("count"), 0)

    def test_reset_and_physical_removal_recheck_the_target(self):
        self.catalog()
        resets = QSignalSpy(self.shared.resetSync)
        edits = QSignalSpy(self.shared.change)
        self.command("resetPlaylistSync")
        self.control("confirmPlaylistReset").reject()
        self.assertEqual(resets.count(), 0)
        self.shared.setProperty("status", "error")
        self.command("resetPlaylistSync")
        self.control("confirmPlaylistReset").accept()
        self.assertEqual(resets.at(0), ["dir"])
        self.shared.setProperty("status", "")
        self.command("removePlaylist")
        confirm = self.control("confirmPlaylistRemoval")
        confirm.accept()
        self.assertEqual(edits.at(0), ["remove", "dir", ""])
        self.command("removePlaylist")
        self.shared.setProperty("entries", [])
        confirm.accept()
        self.assertEqual(edits.count(), 1)

    def meeting(self) -> QSignalSpy:
        self.load(b"""
            MeetingFolderControl { anchors.right: parent.right; folder: shared; ready: true }
        """)
        self.resize_window(self.window, QSize(360, 440))
        control = self.control("meetingFolderControl")
        control.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Space)
        panel = self.control("meetingFolderPopup")
        self.assertTrue(wait_until(panel.opened, lambda: panel.property("opened")))
        self.polish()
        return QSignalSpy(self.shared.perform)

    def test_meeting_folder_creation_is_independent_of_sync_and_unavailable_is_not_missing(self):
        requests = self.meeting()
        self.shared.setProperty("exists", False)
        self.shared.setProperty("available", False)
        create = self.control("meetingFolderCreate")
        sync = self.control("meetingFolderSync")
        self.assertFalse(create.property("visible"))
        self.assertFalse(sync.property("enabled"))
        self.control("meetingFolderRefresh").click()
        self.shared.setProperty("available", True)
        create.click()
        sync.click()
        self.assertEqual(
            [requests.at(i) for i in range(requests.count())], [["refresh"], ["create"], ["enable"]]
        )
        self.shared.setProperty("configured", False)
        panel = self.control("meetingFolderPopup")
        self.assertTrue(wait_until(panel.closed, lambda: not panel.property("visible")))

    def test_meeting_popup_keeps_a_long_path_selectable_and_returns_focus(self):
        self.meeting()
        folder = "/shared/" + "long directory/" * 12 + "meeting"
        self.shared.setProperty("path", folder)
        path = self.control("meetingFolderPath")
        path.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        path.selectAll()
        self.assertEqual(path.property("selectedText"), folder)
        self.key(Qt.Key.Key_Escape)
        panel = self.control("meetingFolderPopup")
        self.assertTrue(wait_until(panel.closed, lambda: not panel.property("visible")))
        self.assertTrue(self.control("meetingFolderControl").property("activeFocus"))

    def test_meeting_disable_and_delete_are_separate_and_revalidate_pending_work_and_path(self):
        requests = self.meeting()
        self.shared.setProperty("active", True)
        delete = self.control("meetingFolderDelete")
        self.assertFalse(delete.property("enabled"))
        sync = self.control("meetingFolderSync")
        confirm = self.control("confirmMeetingFolder")
        sync.click()
        confirm.reject()
        self.assertEqual(requests.count(), 0)
        sync.click()
        confirm.accept()
        self.assertEqual(requests.at(0), ["disable"])
        self.assertFalse(delete.property("enabled"))
        self.shared.setProperty("active", False)
        delete.click()
        self.shared.setProperty("status", "pending")
        confirm.accept()
        self.assertFalse(delete.property("enabled"))
        self.control("meetingFolderOpen").click()
        self.shared.setProperty("status", "")
        delete.click()
        self.shared.setProperty("path", "/shared/other")
        confirm.accept()
        self.assertEqual(requests.count(), 2)
        self.assertEqual(requests.at(1), ["open"])
        delete.click()
        confirm.accept()
        self.assertEqual(requests.at(2), ["remove"])

    def test_destination_ignores_personal_draft_and_invalidates_filtered_selection(self):
        self.load(b"""
            DestinationDialog {
                currentWeek: 0
                service: QtObject {
                    objectName: "service"
                    property bool linkedConfigured: true
                    function meetingDestinations() { return [] }
                    function playlistDestinations(query) { return [] }
                    function linkedDestinations(query) {
                        return [{key: "dir", name: "Folder"}].filter(e => e.name.includes(query))
                    }
                    signal send(string key, string name)
                    signal cancel()
                }
            }
        """)
        sent = QSignalSpy(self.control("service").send)
        dialog = self.control("destinationDialog")
        dialog.begin()
        self.control("destinationName").setProperty("text", "Draft")
        self.assertTrue(dialog.property("canSave"))
        self.tab("destinationTabs", 2)
        self.assertFalse(dialog.property("canSave"))
        choices = self.control("destinationLinkedFolders")
        choices.forceLayout()
        qml(require_type(choices.property("currentItem"), QObject)).click()
        self.assertTrue(dialog.property("canSave"))
        search = self.control("destinationLinkedSearch")
        search.setProperty("text", "absent")
        self.assertFalse(dialog.property("canSave"))
        search.setProperty("text", "Fold")
        choices.forceLayout()
        qml(require_type(choices.property("currentItem"), QObject)).click()
        dialog.accept()
        self.assertEqual(sent.at(0), ["dir", ""])
