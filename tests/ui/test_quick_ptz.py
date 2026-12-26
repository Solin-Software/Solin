"""Quick camera controls in a real QML view with a simulated transport."""

from concurrent.futures import Future
from copy import deepcopy
from unittest.mock import Mock, patch

from PySide6.QtCore import QEvent, QObject, Qt, QUrl
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickWindow
from PySide6.QtTest import QTest

from solin.bootstrap import UI
from solin.core.cameras.ptz.engine import PtzControlKind, PtzControlResult, PtzRecallResult, PtzRecallStatus
from solin.core.tasks import Tasks
from solin.features.scenes.ptz import PtzControls, PtzCoordinator
from tests.support.qml import qml, require_type
from tests.support.signals import wait_for_signal
from tests.support.window_case import WindowTestCase

_HARNESS = b"""
import QtQuick
import "scenes"
import "design"

InteractionWindow {
    id: host
    required property var service
    width: 480
    height: 520
    visible: true
    signal captured(string camera, string preset)
    QuickPtz {
        objectName: "quick"
        windowCommands: true
        anchors.centerIn: parent
        width: parent.width
        height: parent.height
        editor: model
        sceneId: "show"
    }
    QtObject {
        id: model
        property var ptzService: host.service
        property bool ready: true
        property bool busy: false
        property string error: ""
        property string sceneId: "elsewhere"
        property string layerId: ""
        property var pictures: ({})
        property var document: ({collectionId:"concert", revision:1, cameras:[]})
        function renderId(key) { return "render:" + key }
        function capturePreset(camera, preset) { host.captured(camera, preset) }
    }
}
"""


class QuickPtzTests(WindowTestCase):
    def setUp(self):
        self.engine = QQmlApplicationEngine()
        self.addCleanup(self.dispose_engine, self.engine)
        self.executor = Mock()
        self.enterContext(patch("solin.features.scenes.ptz.create_executor", return_value=self.executor))
        tasks = Tasks(self.engine)
        self.service = PtzCoordinator("temporary", tasks, self.engine)
        self.addCleanup(tasks.shutdown, cancel_pending=False)
        self.addCleanup(self.service.close)
        # Keep the render key distinct from the editor key, as in a room collection.
        self.render_id = "render:show"
        self.doc: dict = dict(
            scenes=[dict(id=self.render_id, layers=[dict(kind="camera", sourceId="front")])],
            cameras=[
                dict(
                    id="front",
                    name="Front",
                    ptz=dict(
                        protocol="onvif",
                        endpoint="https://camera.invalid/ptz",
                        profileToken="hd",
                        credentialRef="",
                    ),
                    presets=[dict(id="p", name="Platform", remoteToken="1", position=None)],
                )
            ],
        )
        self.service.update(self.doc, [self.render_id])
        self.engine.setInitialProperties({"service": self.service})
        warnings = []
        self.engine.warnings.connect(lambda errors: warnings.extend(error.toString() for error in errors))
        self.engine.loadData(_HARNESS, QUrl.fromLocalFile(UI.as_posix() + "/"))
        self.assertTrue(self.engine.rootObjects(), warnings)
        self.assertFalse([warning for warning in warnings if "Binding loop" in warning])
        (root,) = self.engine.rootObjects()
        self.window = require_type(root, QQuickWindow)
        self.activate_window()
        self.panel = self.item("quick")
        self.controls = require_type(self.panel.property("ptz"), PtzControls)
        if self.controls.busy:
            wait_for_signal(self.controls.stateChanged)

    def item(self, name: str):
        found = self.window.findChild(QObject, name)
        if found is None:
            found = next(i for i in self.visual_items(self.window.contentItem()) if i.objectName() == name)
        return qml(found)

    def prompt(self):
        dialog = self.item("ptzConfirmation")
        if not dialog.property("opened"):
            wait_for_signal(dialog.opened)
        return dialog

    def test_acceptance_does_not_replay_a_released_key_and_hiding_stops_motion(self):
        self.item("ptzStop").forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Left)
        dialog = self.prompt()
        dialog.accept()
        if dialog.property("visible"):
            wait_for_signal(dialog.closed)
        self.executor.move.assert_not_called()
        self.executor.move.return_value = Future()
        self.executor.stop.return_value = Future()
        self.item("ptzStop").forceActiveFocus(Qt.FocusReason.TabFocusReason)
        QTest.keyPress(self.window, Qt.Key.Key_Left)
        self.executor.move.assert_called_once()
        self.panel.setVisible(False)
        self.executor.stop.assert_called_once()
        QTest.keyRelease(self.window, Qt.Key.Key_Left)

    def test_window_commands_respect_focus_dialogs_and_live_confirmation(self):
        self.item("quickPtzNew").forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_1, Qt.KeyboardModifier.ControlModifier)
        self.key(Qt.Key.Key_2)
        self.assertFalse(self.controls.property("confirmation"))
        self.key(Qt.Key.Key_1)
        self.assertEqual(self.controls.property("confirmation").get("id"), "p")
        dialog = self.prompt()
        self.executor.recall.assert_not_called()
        dialog.reject()
        if dialog.property("visible"):
            wait_for_signal(dialog.closed)
        self.item("quickPtzNew").click()
        self.key(Qt.Key.Key_1)
        self.assertFalse(self.controls.property("confirmation"))
        self.executor.recall.assert_not_called()

    def test_quick_save_waits_for_camera_token_and_blocks_reentry(self):
        self.executor.create_preset.return_value = pending = Future()
        saved = []
        self.service.stored.connect(saved.append)
        button = self.item("quickPtzSave")
        button.click()
        self.assertFalse(button.isEnabled())
        self.assertFalse(self.item("ptzPresetDialog").property("visible"))
        self.executor.create_preset.assert_called_once()
        label = self.executor.create_preset.call_args.kwargs["name"]
        self.assertIn("2", label)
        self.assertFalse(saved)
        pending.set_result(
            PtzControlResult(
                "request",
                "front",
                PtzControlKind.CREATE_PRESET,
                PtzRecallStatus.SUCCEEDED,
                preset_token="remote",
            )
        )
        self.app.sendPostedEvents(self.controls, QEvent.Type.MetaCall)
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["preset"]["name"], label)
        self.assertEqual(saved[0]["preset"]["remoteToken"], "remote")
        self.assertTrue(button.isEnabled())

    def add_second_camera(self):
        doc = deepcopy(self.doc)
        doc["cameras"].append(dict(doc["cameras"][0], id="other", name="Other", presets=[]))
        doc["scenes"][0]["layers"].append(dict(kind="camera", sourceId="other"))
        self.service.update(doc, [])

    def test_speed_follows_camera_across_views_and_scales_motion(self):
        self.add_second_camera()
        speed = self.item("ptzSpeed")
        speed.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Right)
        self.assertEqual(speed.property("value"), 55)
        self.controls.selectCamera("other")
        self.assertEqual(speed.property("value"), 50)
        self.controls.selectCamera("front")
        self.assertEqual(speed.property("value"), 55)
        peer = self.service.create(self.window)
        peer.bindScene(self.render_id)
        self.assertEqual(peer.property("speed"), 55)
        peer.setSpeed(80)
        self.assertEqual(speed.property("value"), 80)
        self.executor.move.return_value = Future()
        self.executor.stop.return_value = Future()
        self.item("ptzStop").forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Left)
        self.assertEqual(self.executor.move.call_args.kwargs["pan"], -0.8)

    def test_cycle_cameras_without_taking_tab_over(self):
        self.add_second_camera()
        camera = self.item("quickPtzCamera")
        camera.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Tab)
        self.assertFalse(camera.hasActiveFocus())
        self.assertEqual(self.controls.camera_id, "front")
        self.key(Qt.Key.Key_PageDown, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.controls.camera_id, "other")
        self.key(Qt.Key.Key_1)
        self.executor.recall.assert_not_called()
        self.key(Qt.Key.Key_PageUp, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.controls.camera_id, "front")

    def test_space_stops_motion_even_when_another_control_has_focus(self):
        self.service.update(self.doc, [])
        self.executor.move.return_value = Future()
        self.executor.stop.return_value = Future()
        self.item("quickPtzNew").forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.controls.move(-0.5, 0, 0)
        self.executor.move.assert_called_once()
        self.key(Qt.Key.Key_Space)
        self.assertFalse(self.controls.property("moving"))
        self.executor.stop.assert_called_once()

    def test_only_the_visible_detached_view_accepts_preset_keys(self):
        self.service.update(self.doc, [])
        self.executor.recall.return_value = Future()
        self.panel.setProperty("windowCommands", False)
        self.key(Qt.Key.Key_1)
        self.panel.setVisible(False)
        self.panel.setProperty("windowCommands", True)
        self.key(Qt.Key.Key_1)
        self.executor.recall.assert_not_called()
        self.panel.setVisible(True)
        self.key(Qt.Key.Key_1)
        self.executor.recall.assert_called_once()

    def test_holding_a_preset_offers_options_without_recalling(self):
        recall = self.item("quickPtzRecall")
        self.hold_for_popup(recall.mapToScene(recall.boundingRect().center()).toPoint())
        self.assertTrue(self.item("quickPtzCapture").isVisible())
        self.assertFalse(self.controls.property("confirmation"))
        self.executor.recall.assert_not_called()

    def test_confirm_recall_and_refresh_picture_without_moving(self):
        self.executor.recall.return_value = future = Future()
        self.item("quickPtzRecall").click()
        self.executor.recall.assert_not_called()
        dialog = self.prompt()
        dialog.accept()
        self.executor.recall.assert_called_once()
        future.set_result(PtzRecallResult("id", "front", "p", PtzRecallStatus.SUCCEEDED))
        self.app.sendPostedEvents(self.controls, QEvent.Type.MetaCall)
        if dialog.property("visible"):
            wait_for_signal(dialog.closed)
        captures = []
        qml(self.window).captured.connect(lambda *args: captures.append(args))
        self.item("quickPtzOptions").click()
        self.item("quickPtzCapture").click()
        self.assertEqual(captures, [("front", "p")])
        self.executor.recall.assert_called_once()
        self.executor.move.assert_not_called()

    def test_compact_dock_shows_presets_and_closes_motion_pad_on_resize(self):
        self.panel.setProperty("horizontal", True)
        self.panel.setProperty("width", 320)
        self.panel.setProperty("height", 110)
        for item in self.visual_items(self.panel):
            item.ensurePolished()
        move = self.item("quickPtzMove")
        self.assertTrue(move.isVisible())
        recall = self.item("quickPtzRecall")
        bottom = recall.mapToItem(self.panel, 0, recall.height()).y()
        self.assertGreater(bottom, 0)
        self.assertLessEqual(bottom, self.panel.height())
        move.click()
        popup = self.item("quickPtzPad")
        if not popup.property("opened"):
            wait_for_signal(popup.opened)
        self.assertTrue(self.item("ptzStop").hasActiveFocus())
        self.key(Qt.Key.Key_Right)
        dialog = self.prompt()
        dialog.reject()
        if dialog.property("visible"):
            wait_for_signal(dialog.closed)
        self.executor.move.assert_not_called()
        self.panel.setProperty("height", 400)
        if popup.property("visible"):
            wait_for_signal(popup.closed)
        self.assertTrue(self.item("ptzStop").isVisible())
        self.assertFalse(move.isVisible())
