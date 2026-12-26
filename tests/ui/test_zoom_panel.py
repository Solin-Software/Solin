"""Exercise the tool frame and Zoom controls without a meeting or worker."""

from PySide6.QtCore import QObject, QPointF, Qt, QUrl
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
import "zoom"

InteractionWindow {
    width: 360
    height: 630
    visible: true
    color: Theme.surface
    QtObject {
        id: model
        objectName: "model"
        property bool connected: true
        property bool busy: false
        property bool splitMeetingActions: false
        property string step
        property string issue
        property bool backgroundSongAvailable: false
        property bool backgroundSongLink: false
        property bool muteDuringPlayback: false
        property bool monitoring: true
        property bool timerIntegration: false
        property bool handTestAvailable: false
        property bool testingHands: false
        function setHandTest(active) { testingHands = active }
        property QtObject clock: QtObject {
            objectName: "clock"
            property bool handAlertsAvailable: false
            property bool manualHandRaised: false
            function setManualHand(value) { manualHandRaised = value }
        }
        property string handsStatus: "ready"
        property var hands: []
        property string feedback
        property bool acceptParticipant: true
        property list<string> availableCommands: ["zoom.start", "zoom.beforeAfter"]
        signal requested(string action, string reference)
        function execute(key) { requested(key, ""); return true }
        function participant(action, reference) { requested(action, reference); return acceptParticipant }
        function setBackgroundSongLink(value) { backgroundSongLink = value }
        function setMuteDuringPlayback(value) { muteDuringPlayback = value }
        function setMonitoring(value) { monitoring = value }
        function setTimerIntegration(value) { timerIntegration = value }
    }
    WorkspaceTool {
        id: tool
        key: "zoom"
        title: "Zoom"
        glyph: "camera"
        ZoomPanel { zoom: model }
    }
    ToolFrame {
        objectName: "frame"
        anchors.fill: parent
        tools: [tool]
        current: tool
        placement: WorkspaceTool.Right
    }
}
"""


def hand(reference: str, audio: str) -> dict[str, str]:
    return {"name": "Same name", "reference": reference, "audio": audio}


class ZoomPanelTests(WindowTestCase):
    def setUp(self):
        self.engine = QQmlApplicationEngine()
        self.addCleanup(self.dispose_engine, self.engine)
        self.engine.loadData(HARNESS, QUrl.fromLocalFile(UI.as_posix() + "/"))
        (root,) = self.engine.rootObjects()
        self.window = require_type(root, QQuickWindow)
        self.activate_window()
        self.model = qml(require_type(self.window.findChild(QObject, "model"), QObject))
        self.calls: list[tuple[str, str]] = []
        self.model.requested.connect(lambda action, ref: self.calls.append((action, ref)))
        self.item("frame").focusPanel()

    def item(self, name: str):
        return qml(next(i for i in self.visual_items(self.window.contentItem()) if i.objectName() == name))

    def show_hands(self):
        self.item("frame").focusPanel()
        self.key(Qt.Key.Key_Right)
        self.key(Qt.Key.Key_Return)
        self.assertEqual(self.item("zoomTabs").property("currentIndex"), 1)
        self.app.processEvents()
        self.engine.incubationController().incubateFor(1000)
        for item in self.visual_items(self.window.contentItem()):
            item.ensurePolished()

    def test_keyboard_entry_and_meeting_admission(self):
        self.assertIs(self.window.activeFocusItem(), self.item("zoomTabs").property("currentItem"))
        start = self.item("zoom.start")
        self.assertIs(self.key(Qt.Key.Key_Tab), start)
        self.key(Qt.Key.Key_Return)
        self.model.setProperty("availableCommands", ["zoom.beforeAfter"])
        self.assertFalse(start.isEnabled())
        self.item("zoom.beforeAfter").click()
        self.model.setProperty("busy", True)
        self.model.setProperty("availableCommands", ["zoom.cancel"])
        self.assertFalse(self.item("zoom.beforeAfter").isEnabled())
        self.assertIs(self.window.activeFocusItem(), self.item("zoom.cancel"))
        self.key(Qt.Key.Key_Return)
        self.model.setProperty("busy", False)
        self.model.setProperty("availableCommands", [])
        self.assertIs(self.window.activeFocusItem(), self.item("zoomTabs").property("currentItem"))
        self.assertEqual(self.calls, [("zoom.start", ""), ("zoom.beforeAfter", ""), ("zoom.cancel", "")])

    def test_separate_meeting_commands_follow_keyboard_order_and_recombine(self):
        self.model.setProperty("splitMeetingActions", True)
        self.model.setProperty("availableCommands", ["zoom.before", "zoom.start", "zoom.after"])
        for key in ("zoom.before", "zoom.start", "zoom.after"):
            self.assertIs(self.key(Qt.Key.Key_Tab), self.item(key))
            self.key(Qt.Key.Key_Return)
        self.assertEqual(self.calls, [("zoom.before", ""), ("zoom.start", ""), ("zoom.after", "")])
        self.model.setProperty("splitMeetingActions", False)
        self.model.setProperty("availableCommands", ["zoom.start", "zoom.beforeAfter"])
        self.assertTrue(self.item("zoom.beforeAfter").isVisible())

    def test_progress_and_failures_remain_visible_on_the_hands_tab(self):
        self.show_hands()
        status = self.item("zoomStatus")
        self.model.setProperty("busy", True)
        self.model.setProperty("step", "join_audio")
        first = status.property("text")
        self.model.setProperty("step", "mute_all")
        self.assertNotEqual(first, status.property("text"))
        self.assertTrue(self.item("zoom.cancel").isVisible())
        self.model.setProperty("busy", False)
        self.assertFalse(self.item("zoom.cancel").isVisible())
        connected = status.property("text")
        for issue in ("worker_failed", "partial_failure", "microphone_failed"):
            self.model.setProperty("issue", issue)
            self.assertTrue(status.isVisible())
            self.assertTrue(status.property("text"))
            self.assertNotEqual(connected, status.property("text"))

    def test_background_song_link_is_optional_and_keyboard_accessible(self):
        link = self.item("backgroundSongLink")
        self.assertFalse(link.isVisible())
        self.model.setProperty("backgroundSongAvailable", True)
        self.assertTrue(link.isVisible())
        self.assertFalse(link.property("checked"))
        self.item("zoom.beforeAfter").forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.assertIs(self.key(Qt.Key.Key_Tab), link)
        self.key(Qt.Key.Key_Space)
        self.assertTrue(self.model.property("backgroundSongLink"))
        self.assertIs(self.key(Qt.Key.Key_Tab), self.item("muteDuringPlayback"))
        self.model.setProperty("backgroundSongAvailable", False)
        self.assertFalse(link.isVisible())
        self.assertIs(self.key(Qt.Key.Key_Backtab), self.item("zoom.beforeAfter"))
        self.assertFalse(self.calls)

    def test_preferences_and_timer_controls_follow_the_model(self):
        self.item("muteDuringPlayback").click()
        self.assertTrue(self.model.property("muteDuringPlayback"))
        self.model.setProperty("muteDuringPlayback", False)
        self.assertFalse(self.item("muteDuringPlayback").property("checked"))
        self.show_hands()
        self.assertFalse(self.item("timerIntegration").isVisible())
        self.assertTrue(self.item("manualHand").isVisible())
        self.assertFalse(self.item("manualHand").isEnabled())
        clock = require_type(self.window.findChild(QObject, "clock"), QObject)
        clock.setProperty("handAlertsAvailable", True)
        self.item("monitoring").click()
        self.item("manualHand").click()
        self.assertFalse(self.model.property("monitoring"))
        self.assertTrue(clock.property("manualHandRaised"))
        clock.setProperty("manualHandRaised", False)
        self.assertFalse(self.item("manualHand").property("checked"))
        self.item("timerIntegration").click()
        self.assertTrue(self.model.property("timerIntegration"))

    def test_hand_button_is_shared_between_tabs_and_test_is_gated(self):
        clock = require_type(self.window.findChild(QObject, "clock"), QObject)
        clock.setProperty("handAlertsAvailable", True)
        button = self.item("manualHand")
        self.assertIs(self.key(Qt.Key.Key_Tab), button)
        self.key(Qt.Key.Key_Space)
        self.assertTrue(clock.property("manualHandRaised"))
        self.show_hands()
        self.assertTrue(button.property("checked"))
        test = self.item("testRaisedHands")
        self.assertFalse(test.isVisible())
        self.model.setProperty("handTestAvailable", True)
        self.assertTrue(test.isVisible())
        test.click()
        self.assertTrue(test.property("checked"))
        self.assertTrue(self.item("handsStatus").isVisible())
        self.item("zoomTabs").setCurrentIndex(0)
        self.assertTrue(test.isVisible())
        test.click()
        self.assertFalse(test.isVisible())
        self.assertTrue(button.property("checked"))
        self.assertFalse(self.calls)

    def test_audio_actions_and_read_only_rows(self):
        self.model.setProperty("hands", [hand("a", "muted"), hand("b", "unmuted"), hand("", "unknown")])
        self.show_hands()
        self.item("request_unmute_a").click()
        self.item("mute_and_lower_b").click()
        self.item("lower_hand_b").click()
        self.assertEqual(self.calls, [("request_unmute", "a"), ("mute_and_lower", "b"), ("lower_hand", "b")])
        self.assertFalse(self.item("lower_hand_").isEnabled())
        self.model.setProperty("busy", True)
        self.assertFalse(self.item("lower_hand_a").isEnabled())
        self.model.setProperty("busy", False)
        self.model.setProperty("handsStatus", "partial")
        self.assertFalse(self.item("lower_hand_b").isEnabled())
        self.model.setProperty("hands", [])
        self.model.setProperty("feedback", "mute_only")
        self.assertTrue(self.item("participantFeedback").isVisible())

    def test_keyboard_navigation_handles_rejection_and_an_empty_roster(self):
        self.model.setProperty("hands", [hand(str(i), "muted") for i in range(30)])
        self.show_hands()
        self.assertIs(self.key(Qt.Key.Key_Tab), self.item("monitoring"))
        self.assertIs(self.key(Qt.Key.Key_Tab), self.item("request_unmute_0"))
        self.key(Qt.Key.Key_End)
        self.key(Qt.Key.Key_Right)
        self.model.setProperty("acceptParticipant", False)
        self.key(Qt.Key.Key_Return)
        self.assertEqual(self.calls, [("lower_hand", "29")])
        self.assertTrue(self.item("participantFeedback").isVisible())
        self.model.setProperty("hands", [])
        self.assertIs(self.window.activeFocusItem(), self.item("zoomTabs").property("currentItem"))

    def test_snapshot_change_during_press_never_retargets_the_gesture(self):
        first = hand("a", "muted")
        second = hand("b", "muted")
        self.model.setProperty("hands", [first, second])
        self.show_hands()
        for ref, updated in (("a", [second, first]), ("b", [hand("b", "unmuted"), first])):
            button = self.item("request_unmute_" + ref)
            point = button.mapToScene(QPointF(button.width() / 2, button.height() / 2)).toPoint()
            QTest.mousePress(self.window, Qt.MouseButton.LeftButton, pos=point)
            self.assertTrue(button.property("pressed"))
            self.model.setProperty("hands", updated)
            QTest.mouseRelease(self.window, Qt.MouseButton.LeftButton, pos=point)
            self.assertFalse(self.calls)
