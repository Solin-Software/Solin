"""Drive the temporary song panel without starting playback or requesting a catalog."""

from PySide6.QtCore import QObject, QPointF, QSize, Qt, QUrl
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickWindow
from PySide6.QtTest import QTest

from solin.bootstrap import UI
from tests.support.qml import qml, require_type
from tests.support.window_case import WindowTestCase

HARNESS = b"""
import QtQuick
import "design"
import "shell"
import "background_songs"

InteractionWindow {
    width: 360
    height: 560
    visible: true
    color: Theme.surface
    QtObject {
        id: model
        objectName: "model"
        property bool requested: false
        property string trackTitle
        property string status: "ready"
        property string fallbackLanguage
        property string stopTime
        property int volume: 25
        property int stopBeforeSeconds: 50
        property int fadeSeconds: 5
        property list<string> availableCommands: ["background.start"]
        signal command(string key)
        function execute(key) { command(key); return true }
        function setVolume(value) { volume = value }
        function setStopBeforeSeconds(value) { stopBeforeSeconds = value }
        function setFadeSeconds(value) { fadeSeconds = value }
    }
    WorkspaceTool {
        id: tool
        key: "song"
        title: qsTranslate("SettingsPage", "Background song")
        glyph: "audio"
        BackgroundSongPanel { songs: model }
    }
    ToolFrame {
        objectName: "frame"
        anchors.fill: parent
        tools: [tool]
        current: tool
        placement: WorkspaceTool.Temporary
    }
}
"""


class BackgroundSongPanelTests(WindowTestCase):
    def setUp(self) -> None:
        self.engine = QQmlApplicationEngine()
        self.addCleanup(self.dispose_engine, self.engine)
        self.engine.loadData(HARNESS, QUrl.fromLocalFile(UI.as_posix() + "/"))
        (root,) = self.engine.rootObjects()
        self.window = require_type(root, QQuickWindow)
        self.activate_window()
        self.model = qml(require_type(self.window.findChild(QObject, "model"), QObject))
        self.calls: list[str] = []
        self.model.command.connect(self.calls.append)
        self.item("frame").focusPanel()

    def item(self, name: str):
        return qml(next(i for i in self.visual_items(self.window.contentItem()) if i.objectName() == name))

    def test_command_admission_tracks_requests_and_recovery(self) -> None:
        primary = self.item("backgroundPrimary")
        skip = self.item("backgroundSecondary")
        self.assertIs(self.window.activeFocusItem(), primary)
        self.assertFalse(skip.isEnabled())
        self.key(Qt.Key.Key_Return)
        self.model.setProperty("requested", True)
        self.model.setProperty("status", "loading")
        self.model.setProperty("availableCommands", ["background.stop"])
        self.key(Qt.Key.Key_Space)
        self.model.setProperty("requested", False)
        self.model.setProperty("status", "error")
        self.model.setProperty("availableCommands", ["background.retry"])
        self.item("frame").focusPanel()
        self.key(Qt.Key.Key_Return)
        self.model.setProperty("requested", True)
        self.model.setProperty("availableCommands", ["background.next", "background.stop"])
        self.item("frame").focusPanel()
        self.assertIs(self.key(Qt.Key.Key_Tab), skip)
        self.key(Qt.Key.Key_Return)
        self.assertEqual(
            self.calls, ["background.start", "background.stop", "background.retry", "background.next"]
        )
        self.model.setProperty("availableCommands", [])
        self.assertFalse(primary.isEnabled())
        self.assertFalse(skip.isEnabled())
        self.item("frame").focusPanel()
        self.assertIs(self.window.activeFocusItem(), self.item("backgroundVolume"))

    def test_retry_during_an_automatic_request_keeps_stop_available(self) -> None:
        self.model.setProperty("requested", True)
        self.model.setProperty("status", "error")
        self.model.setProperty("availableCommands", ["background.stop", "background.retry"])
        self.item("backgroundSecondary").click()
        self.item("backgroundPrimary").click()
        self.assertEqual(self.calls, ["background.retry", "background.stop"])

    def test_volume_changes_while_dragging_before_release(self) -> None:
        item = self.item("backgroundVolume")
        left = item.mapToScene(QPointF(item.width() * 0.25, item.height() / 2)).toPoint()
        right = item.mapToScene(QPointF(item.width() * 0.75, item.height() / 2)).toPoint()
        QTest.mousePress(self.window, Qt.MouseButton.LeftButton, pos=left)
        try:
            QTest.mouseMove(self.window, right)
            self.assertGreater(self.model.property("volume"), 50)
        finally:
            QTest.mouseRelease(self.window, Qt.MouseButton.LeftButton, pos=right)

    def test_volume_is_live_and_timing_controls_scroll_into_view(self) -> None:
        self.resize_window(self.window, QSize(360, 300))
        self.model.setProperty("trackTitle", "12. " + "Title " * 28)
        self.model.setProperty("fallbackLanguage", "Alternative language")
        self.model.setProperty("stopTime", "18:59:10")
        self.app.processEvents()
        volume = self.item("backgroundVolume")
        self.assertIs(self.key(Qt.Key.Key_Tab), volume)
        self.key(Qt.Key.Key_Right)
        self.assertEqual(self.model.property("volume"), 26)
        self.model.setProperty("volume", 90)
        self.assertEqual(volume.property("value"), 90)
        for field, initial in (("stopBeforeSeconds", 50), ("fadeSeconds", 5)):
            self.key(Qt.Key.Key_Tab)
            self.key(Qt.Key.Key_Up)
            self.assertEqual(self.model.property(field), initial + 1)
            control = self.window.activeFocusItem()
            self.assertLessEqual(control.mapToScene(QPointF(0, control.height())).y(), self.window.height())
