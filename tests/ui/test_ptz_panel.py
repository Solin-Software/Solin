"""Real Qt input with an in-memory scene editor and no camera services."""

from PySide6.QtCore import QObject, QPoint, QPointF, QSize, Qt, QUrl
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtTest import QTest

from solin.bootstrap import UI
from tests.support.qml import qml, require_type
from tests.support.signals import wait_for_signal
from tests.support.window_case import WindowTestCase

HARNESS = b"""
import QtQuick
import QtQuick.Controls
import "scenes"
import "design"

InteractionWindow {
    id: host
    width: 1080
    height: 720
    visible: true
    property var panel: PtzPanel { editor: model; canvas: stage }
    Button {
        objectName: "launcher"
        anchors.right: parent.right
        text: "PTZ"
        onClicked: host.panel.popup()
    }
    Item { id: stage; objectName: "stage"; x: 350; y: 60; width: parent.width - 400; height: 500 }
    QtObject {
        id: model
        property var cameraDiagnostics: ({})
        property string sceneId: "show"
        property string layerId: "nested"
        property bool ready: true
        property bool busy: false
        property string error: ""
        property var document: ({collectionId: "concert", revision: 1, cameras: [
            {id: "a", name: "Front", ptz: {protocol: "onvif"}, presets: [
                {id: "p1", name: "Wide", remoteToken: "wide", position: null},
                {id: "p2", name: "Left", remoteToken: "", position: {pan:-0.4321, tilt:0, zoom:0.2}}
            ]},
            {id: "b", name: "Back", ptz: {protocol: "visca_ip"}, presets: [
                {id: "p3", name: "Center", remoteToken: "0", position: null}
            ]}
        ]})
        property var pictures: ({})
        property var entryCameras: document.cameras
        property var scene: ({name: "Show", entryActions: [
            {presetId:"p3", timeoutMs:2500, onTimeout:"take_anyway"}
        ]})
        signal submitted(string command, var args)
        function execute(command, args) { submitted(command, args) }
        property QtObject ptz: QtObject {
            property var cameras: model.document.cameras
            property var camera: cameras[0] ?? ({})
            property bool available: !!camera.id
            property bool live: false
            property bool unlocked: false
            property var confirmation: ({})
            property bool presetsFull: false
            property int speed: 50
            property string freeSlot: camera.ptz?.protocol === "visca_ip" ? "1" : ""
            function setSpeed(value) { speed = value }
            property bool moving: false
            property bool busy: false
            property string error: ""
            signal moved(real pan, real tilt, real zoom)
            signal stopped()
            signal recalled(string presetId)
            signal stored(string name, string token, string presetId)
            function selectCamera(id) { camera = cameras.find(c => c.id === id) }
            function move(x, y, z) { moving = true; moved(x, y, z) }
            function stop() { moving = false; stopped() }
            function recall(id) { recalled(id) }
            function store(name, token, id) { stored(name, token, id) }
            function dismissError() { error = "" }
        }
    }
}
"""


class PtzPanelTests(WindowTestCase):
    def setUp(self):
        self.engine = QQmlApplicationEngine()
        self.addCleanup(self.dispose_engine, self.engine)
        self.engine.loadData(HARNESS, QUrl.fromLocalFile(UI.as_posix() + "/"))
        (root,) = self.engine.rootObjects()
        self.window = require_type(root, QQuickWindow)
        self.activate_window()
        self.panel = qml(require_type(root.property("panel"), QObject))
        self.editor = qml(self.panel.property("editor"))
        self.ptz = qml(self.editor.property("ptz"))
        self.calls: list[tuple] = []
        self.ptz.moved.connect(lambda *args: self.calls.append(("move", *args)))
        self.ptz.stopped.connect(lambda: self.calls.append(("stop",)))
        self.ptz.recalled.connect(lambda key: self.calls.append(("recall", key)))
        self.ptz.stored.connect(lambda *args: self.calls.append(("store", *args)))
        self.editor.submitted.connect(lambda command, args: self.calls.append((command, args.toVariant())))
        self.item("launcher").forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.item("launcher").click()
        self.opened(self.panel)

    def opened(self, popup):
        if not popup.property("opened"):
            wait_for_signal(popup.opened)
        self.app.processEvents()

    def item(self, name: str):
        return qml(require_type(self.window.findChild(QObject, name), QObject))

    def choose(self, name: str, index: int):
        combo = self.item(name)
        combo.setProperty("currentIndex", index)
        combo.activated.emit(index)

    def test_hold_renews_until_release_and_tab_stops_zoom(self):
        self.assertTrue(self.item("ptzStop").hasActiveFocus())
        QTest.keyPress(self.window, Qt.Key.Key_Left)
        self.assertEqual(self.calls, [("move", -0.5, 0, 0)])
        wait_for_signal(self.ptz.moved)
        QTest.keyRelease(self.window, Qt.Key.Key_Left)
        self.assertEqual(self.calls[1:], [self.calls[0], ("stop",)])
        QTest.keyPress(self.window, Qt.Key.Key_Plus)
        self.assertEqual(self.calls[-1], ("move", 0, 0, 0.5))
        self.key(Qt.Key.Key_Tab)
        self.assertEqual(self.calls[-1], ("stop",))
        self.assertTrue(self.item("ptzSpeed").hasActiveFocus())
        QTest.keyRelease(self.window, Qt.Key.Key_Plus)
        self.key(Qt.Key.Key_Right)
        self.assertEqual(self.calls[-1], ("stop",))

    def test_zoom_stops_even_if_shift_released_first(self):
        QTest.keyPress(self.window, Qt.Key.Key_Plus, Qt.KeyboardModifier.ShiftModifier)
        QTest.keyRelease(self.window, Qt.Key.Key_Equal)
        self.assertEqual(self.calls, [("move", 0, 0, 0.5), ("stop",)])

    def test_pointer_release_and_cancel_outside_button(self):
        button = require_type(self.item("ptzLeft"), QQuickItem)
        center = button.mapToScene(button.boundingRect().center()).toPoint()
        for end in (center, QPoint(1, 1)):
            QTest.mousePress(self.window, Qt.MouseButton.LeftButton, pos=center)
            self.assertEqual(self.calls[-1], ("move", -0.5, 0, 0))
            QTest.mouseMove(self.window, end)
            QTest.mouseRelease(self.window, Qt.MouseButton.LeftButton, pos=end)
            self.assertEqual(self.calls[-1], ("stop",))

    def test_hide_canvas_interrupts_motion(self):
        QTest.keyPress(self.window, Qt.Key.Key_Up)
        self.item("stage").setVisible(False)
        self.assertEqual(self.calls, [("move", 0, 0.5, 0), ("stop",)])
        QTest.keyRelease(self.window, Qt.Key.Key_Up)

    def test_window_deactivation_stops_a_hold(self):
        QTest.keyPress(self.window, Qt.Key.Key_Up)
        other = QQuickWindow()
        self.addCleanup(other.close)
        other.show()
        other.requestActivate()
        self.assertTrue(QTest.qWaitForWindowActive(other))
        self.assertEqual(self.calls, [("move", 0, 0.5, 0), ("stop",)])
        QTest.keyRelease(self.window, Qt.Key.Key_Up)

    def test_outside_press_consumed(self):
        launcher = self.item("launcher")
        point = launcher.mapToScene(launcher.boundingRect().center()).toPoint()
        QTest.mouseClick(self.window, Qt.MouseButton.LeftButton, pos=point)
        if self.panel.property("visible"):
            wait_for_signal(self.panel.closed)
        self.assertFalse(self.window.property("popupBlocking"))
        self.assertFalse(self.calls)

    def test_escape_restores_focus_and_does_not_resume_motion(self):
        QTest.keyPress(self.window, Qt.Key.Key_Down)
        self.key(Qt.Key.Key_Escape)
        self.assertEqual(self.calls[-1], ("stop",))
        if self.panel.property("visible"):
            wait_for_signal(self.panel.closed)
        self.assertTrue(self.item("launcher").hasActiveFocus())
        QTest.keyRelease(self.window, Qt.Key.Key_Down)

    def test_output_usage_tracks_the_current_camera_and_both_outputs(self):
        self.ptz.setProperty("live", True)
        output = self.item("ptzOutput")
        labels = set()
        for projection, program in ((True, False), (False, True), (True, True)):
            self.editor.setProperty("cameraDiagnostics", {"a": dict(projection=projection, program=program)})
            self.assertTrue(output.isVisible())
            labels.add(output.property("text"))
        self.assertEqual(len(labels), 3)
        self.choose("ptzCamera", 1)
        self.assertNotIn(output.property("text"), labels)

    def test_camera_status_is_scoped_and_auth_failures_never_echo_backend_detail(self):
        self.editor.setProperty("cameraDiagnostics", {"a": {"error": "camera_no_frames"}})
        self.editor.setProperty("error", "camera")
        alert = self.item("ptzError")
        self.assertTrue(alert.isVisible())
        self.choose("ptzCamera", 1)
        self.assertFalse(alert.isVisible())
        messages = set()
        for code in ("ptz_authentication_failed", "ptz_authorization_failed", "private"):
            self.ptz.setProperty("error", code)
            self.assertTrue(alert.isVisible())
            self.assertNotIn("private", alert.property("text"))
            messages.add(alert.property("text"))
        self.assertEqual(len(messages), 3)

    def test_nested_selection_recall_busy_and_failure(self):
        self.choose("ptzPreset", 1)
        self.item("ptzRecall").click()
        self.choose("ptzCamera", 1)
        self.item("ptzRecall").click()
        self.ptz.setProperty("busy", True)
        self.assertFalse(self.item("ptzRecall").isEnabled())
        self.assertFalse(self.item("ptzNew").isEnabled())
        self.assertFalse(self.item("ptzSave").isEnabled())
        self.ptz.setProperty("busy", False)
        self.ptz.setProperty("error", "ptz_timeout")
        self.assertTrue(self.item("ptzError").isVisible())
        self.item("ptzDismiss").click()
        self.assertFalse(self.ptz.property("error"))
        self.assertEqual(self.calls, [("recall", "p2"), ("recall", "p3")])

    def test_switch_camera_interrupts_hold_and_discards_stale_preset_selection(self):
        self.choose("ptzPreset", 1)
        QTest.keyPress(self.window, Qt.Key.Key_Right)
        self.ptz.selectCamera("b")
        QTest.keyRelease(self.window, Qt.Key.Key_Right)
        self.assertEqual(self.calls, [("move", 0.5, 0, 0), ("stop",)])
        self.assertEqual(self.item("ptzCamera").property("currentValue"), "b")
        self.assertEqual(self.item("ptzPreset").property("currentValue"), "p3")

    def test_single_onvif_without_presets_can_store_current_view(self):
        self.ptz.setProperty("cameras", [dict(id="one", name="Solo", ptz=dict(protocol="onvif"))])
        self.assertFalse(self.item("ptzCamera").isVisible())
        self.assertFalse(self.item("ptzRecall").isVisible())
        self.item("ptzNew").click()
        dialog = self.item("ptzPresetDialog")
        self.opened(dialog)
        self.item("ptzPresetName").setProperty("text", "Wide")
        dialog.accept()
        self.assertEqual(self.calls, [("store", "Wide", "", "")])

    def test_existing_preset_can_be_overwritten_only_by_choosing_hardware(self):
        self.item("ptzEdit").click()
        dialog = self.item("ptzPresetDialog")
        self.opened(dialog)
        self.choose("ptzTarget", 0)
        dialog.accept()
        self.assertEqual(self.calls, [("store", "Wide", "wide", "p1")])

    def test_delete_is_local_and_requires_confirmation(self):
        self.item("ptzDelete").click()
        dialog = self.item("ptzDeleteDialog")
        self.opened(dialog)
        self.assertFalse(self.calls)
        dialog.accept()
        self.assertEqual(self.calls, [("deletePreset", dict(cameraId="a", presetId="p1"))])

    def test_revision_change_discards_stale_draft(self):
        self.item("ptzEdit").click()
        dialog = self.item("ptzPresetDialog")
        self.opened(dialog)
        doc = self.editor.property("document").toVariant()
        self.editor.setProperty("document", doc | {"revision": 2})
        if dialog.property("visible"):
            wait_for_signal(dialog.closed)
        self.assertFalse(self.calls)

    def test_store_visca_first_free_slot_and_reject_out_of_range(self):
        self.choose("ptzCamera", 1)
        self.item("ptzNew").click()
        dialog = self.item("ptzPresetDialog")
        self.opened(dialog)
        self.item("ptzPresetName").setProperty("text", "Center")
        token = self.item("ptzToken")
        self.assertEqual(token.property("text"), "1")
        token.setProperty("text", "128")
        self.assertFalse(dialog.property("canSave"))
        token.setProperty("text", "127")
        dialog.accept()
        self.assertEqual(self.calls, [("store", "Center", "127", "")])

    def test_edit_preserves_position_without_hardware_write(self):
        self.choose("ptzPreset", 1)
        self.item("ptzEdit").click()
        dialog = self.item("ptzPresetDialog")
        self.opened(dialog)
        self.item("ptzPresetName").setProperty("text", "Side")
        self.item("ptzZoom").setProperty("text", "-0.1")
        self.assertFalse(dialog.property("canSave"))
        self.item("ptzZoom").setProperty("text", "0.2")
        dialog.accept()
        preset = dict(id="p2", name="Side", remoteToken="", position=dict(pan=-0.4321, tilt=0, zoom=0.2))
        self.assertEqual(self.calls, [("savePreset", dict(cameraId="a", preset=preset))])

    def test_assign_action_keeps_other_camera_and_never_recalls(self):
        self.item("ptzEntry").click()
        dialog = self.item("ptzEntryDialog")
        self.opened(dialog)
        self.choose("ptzEntryPreset", 2)
        self.item("ptzTimeout").setProperty("text", "499")
        self.assertFalse(dialog.property("canSave"))
        self.item("ptzTimeout").setProperty("text", "500")
        dialog.accept()
        actions = [
            dict(presetId="p3", timeoutMs=2500, onTimeout="take_anyway"),
            dict(presetId="p2", timeoutMs=500, onTimeout="keep_current"),
        ]
        self.assertEqual(self.calls, [("setEntryActions", dict(id="show", entryActions=actions))])

    def test_detached_camera_allows_only_removal(self):
        self.editor.setProperty(
            "entryCameras", [dict(id="b", name="Back", detached=True, presets=[dict(id="p3", name="Center")])]
        )
        self.item("ptzEntry").click()
        dialog = self.item("ptzEntryDialog")
        self.opened(dialog)
        self.assertEqual(self.item("ptzEntryPreset").property("currentValue"), "p3")
        self.assertFalse(dialog.property("canSave"))
        self.choose("ptzEntryPreset", 0)
        self.assertTrue(dialog.property("canSave"))
        dialog.accept()
        self.assertEqual(self.calls, [("setEntryActions", dict(id="show", entryActions=[]))])

    def test_remove_entry_action(self):
        self.item("ptzEntry").click()
        dialog = self.item("ptzEntryDialog")
        self.opened(dialog)
        self.choose("ptzEntryCamera", 1)
        self.assertEqual(self.item("ptzEntryPreset").property("currentValue"), "p3")
        self.choose("ptzEntryPreset", 0)
        dialog.accept()
        self.assertEqual(self.calls, [("setEntryActions", dict(id="show", entryActions=[]))])

    def test_placement_and_compact_keyboard_reveal(self):
        self.assertLessEqual(self.panel.property("x") + self.panel.property("width"), self.item("stage").x())
        self.item("stage").setX(40)
        self.app.processEvents()
        self.assertGreaterEqual(self.panel.property("x"), self.item("stage").x() + self.item("stage").width())
        self.resize_window(self.window, QSize(520, 340))
        self.app.processEvents()
        entry = self.item("ptzEntry")
        entry.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.app.processEvents()
        self.assertLessEqual(entry.mapToScene(QPointF(0, entry.height())).y(), self.window.height())
