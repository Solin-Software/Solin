"""Exercise both visual orders with a declarative editor and real Qt input."""

from PySide6.QtCore import QPoint, QPointF, QSize, Qt, QUrl
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtTest import QSignalSpy, QTest

from solin.bootstrap import UI
from tests.support.qml import qml, require_type
from tests.support.signals import wait_for_signal
from tests.support.window_case import WindowTestCase

HARNESS = b"""
import QtQuick
import "design"
import "scenes"

InteractionWindow {
    id: host
    width: 232
    height: 240
    property bool sources: false
    property int rows: 4
    QtObject {
        id: model
        property string sceneId: "0"
        property string layerId: ""
        property bool busy: false
        property var cameraDiagnostics: ({})
        property var missingWindowLayerIds: []
        property bool projecting: true
        property string liveId: "0"
        property string programState: "off"
        property string programId: ""
        readonly property var entries: Array.from({length: host.rows}, (_, i) => ({
            id: String(i), name: "Camera " + i + " with a very long name", visible: true, locked: false
        }))
        readonly property var document: ({scenes: entries, mediaId: "0"})
        property var scene: ({layers: entries})
        function selectScene(key) { sceneId = key }
        function selectLayer(key) {
            layerId = key
            scene = {layers: entries.slice()}
        }
        signal execute(string action, var args)
    }
    AppMenu { id: menu }
    SceneListPane {
        objectName: "pane"
        anchors.fill: parent
        enabled: !model.busy
        editor: model
        sources: host.sources
        options: menu
    }
}
"""


class SceneListTests(WindowTestCase):
    def setUp(self):
        self.engine = QQmlApplicationEngine()
        self.addCleanup(self.dispose_engine, self.engine)
        self.engine.loadData(HARNESS, QUrl.fromLocalFile(UI.as_posix() + "/"))
        (root,) = self.engine.rootObjects()
        self.window = require_type(root, QQuickWindow)
        self.resize_window(self.window, QSize(232, 240))
        self.pane = qml(require_type(root.findChild(QQuickItem, "pane"), QQuickItem))
        self.editor = qml(self.pane.property("editor"))
        self.commands = QSignalSpy(self.editor.execute)
        self.polish()

    def polish(self):
        self.engine.incubationController().incubateFor(1000)
        for item in self.visual_items(self.pane):
            item.ensurePolished()

    def item(self, name: str) -> QQuickItem:
        return next(item for item in self.visual_items(self.pane) if item.objectName() == name)

    def center(self, name: str) -> QPoint:
        item = self.item(name)
        return item.mapToScene(QPointF(item.width() / 2, item.height() / 2)).toPoint()

    def press(self, start: QPoint):
        QTest.mousePress(self.window, Qt.MouseButton.LeftButton, pos=start)

    def release(self, end: QPoint):
        QTest.mouseRelease(self.window, Qt.MouseButton.LeftButton, pos=end)

    def assert_move(self, action: str, key: str, index: int):
        self.assertEqual(self.commands.count(), 1)
        actual, args = self.commands.at(0)
        self.assertEqual(actual, action)
        self.assertEqual(args.toVariant(), {"id": key, "index": index})

    def test_hover_covers_names_but_leaves_row_controls_independent(self):
        for kind in ("scene", "source"):
            with self.subTest(kind=kind):
                self.window.setProperty("sources", kind == "source")
                self.polish()
                row = self.item(f"{kind}Row_2")
                background = require_type(row.property("background"), QQuickItem)
                title = next(
                    item
                    for item in self.visual_items(row)
                    if item is not row and item.property("text") == row.property("text")
                )
                center = title.mapToScene(title.boundingRect().center()).toPoint()
                edge = QPoint(center.x(), row.mapToScene(QPointF(0, 2)).toPoint().y())
                for point in (edge, center):
                    QTest.mouseMove(self.window, point)
                    self.assertTrue(background.property("hovered"))
                for control in ("Grip", "Options"):
                    QTest.mouseMove(self.window, self.center(f"{kind}{control}_2"))
                    self.assertFalse(background.property("hovered"))

    def test_touch_hold_selects_scene_and_keeps_options_open_on_release(self):
        self.hold_for_popup(self.center("sceneRow_2"))
        self.assertEqual(self.editor.property("sceneId"), "2")
        self.assertEqual(self.commands.count(), 0)

    def test_source_controls_keep_their_actions_and_keyboard_targets_the_selection(self):
        self.window.setProperty("sources", True)
        self.polish()
        lock = self.center("lock_2")
        QTest.mouseClick(self.window, Qt.MouseButton.RightButton, pos=lock)
        self.assertFalse(self.window.property("popupBlocking"))
        QTest.mouseClick(self.window, Qt.MouseButton.LeftButton, pos=lock)
        self.assertEqual(self.commands.count(), 1)
        self.assertEqual(self.commands.at(0)[1].toVariant(), {"id": "2", "locked": True})
        self.item("sourceList").forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Home)
        self.key(Qt.Key.Key_Menu)
        self.assertTrue(self.window.property("popupBlocking"))
        self.assertEqual(self.editor.property("layerId"), "3")
        self.assertEqual(self.commands.count(), 1)

    def test_scrolling_cancels_a_pending_hold_without_selecting(self):
        self.window.setProperty("rows", 40)
        self.polish()
        view = self.item("sceneList")
        self.window.show()
        self.assertTrue(QTest.qWaitForWindowExposed(self.window))
        start = self.center("sceneRow_3")
        touch = QTest.touchEvent(self.window, QTest.createTouchDevice(), False)
        changed = QSignalSpy(qml(self.window).popupBlockingChanged)
        end = start - QPoint(0, 90)
        touch.press(0, start, self.window).commit()
        try:
            # Qt Quick coalesces touch updates until the next frame.
            for distance in (20, 45, 65, 90):
                touch.move(0, start - QPoint(0, distance), self.window).commit()
                self.window.update()
                wait_for_signal(self.window.frameSwapped)
            self.assertGreater(view.property("contentY"), view.property("originY"))
            self.assertFalse(changed.wait(self.app.styleHints().mousePressAndHoldInterval() + 200))
        finally:
            touch.release(0, end, self.window).commit()
        self.assertEqual(changed.count(), 0)
        self.assertEqual(self.editor.property("sceneId"), "0")
        self.assertFalse(self.pane.property("dragging"))
        self.assertEqual(self.commands.count(), 0)

    def test_only_grip_lifts_the_whole_row_and_displaces_neighbors_until_release(self):
        start, end = self.center("sceneGrip_0"), self.center("sceneGrip_2")
        body = start + QPoint(42, 0)
        self.press(body)
        QTest.mouseMove(self.window, end)
        self.release(end)
        self.assertFalse(self.pane.property("dragging"))
        row = self.item("sceneRow_0")
        self.press(start)
        QTest.mouseMove(self.window, start + QPoint(0, 1))
        self.assertFalse(self.pane.property("moving"))
        QTest.mouseMove(self.window, end)
        self.assertTrue(self.pane.property("moving"))
        self.assertEqual(self.center("sceneGrip_0"), end)
        self.assertLess(self.center("sceneGrip_2").y(), end.y())
        self.assertTrue(self.item("mediaRole_0").isVisible())
        self.assertTrue(self.item("liveRole_0").isVisible())
        self.assertEqual(self.commands.count(), 0)
        self.release(end)
        self.assert_move("moveScene", "0", 2)
        self.assertFalse(self.pane.property("dragging"))
        self.assertEqual(self.center("sceneGrip_0"), start)
        self.assertTrue(row.isVisible())

    def test_escape_and_outside_release_discard_the_move(self):
        start, end = self.center("sceneGrip_1"), self.center("sceneGrip_3")
        self.press(start)
        QTest.mouseMove(self.window, end)
        self.key(Qt.Key.Key_Escape)
        self.assertFalse(self.pane.property("dragging"))
        self.release(end)
        self.press(start)
        QTest.mouseMove(self.window, end)
        self.release(end + QPoint(-100, 0))
        self.assertEqual(self.commands.count(), 0)
        self.assertFalse(self.pane.property("dragging"))

    def test_source_warning_follows_the_camera_and_clears_on_recovery(self):
        self.window.setProperty("sources", True)
        self.editor.setProperty(
            "scene",
            dict(
                layers=[
                    dict(id=key, name=key, visible=True, locked=False, kind="camera", sourceId=key)
                    for key in ("front", "back")
                ]
            ),
        )
        self.polish()
        self.editor.setProperty("cameraDiagnostics", {"front": {"error": "camera_no_frames"}})
        warning = self.item("sourceWarning_front")
        self.assertTrue(warning.isVisible())
        self.assertFalse(self.item("sourceWarning_back").isVisible())
        self.editor.setProperty("cameraDiagnostics", {})
        self.assertFalse(warning.isVisible())

    def test_missing_window_warning_tracks_visible_layer_identity_and_recovery(self):
        self.window.setProperty("sources", True)
        layers = [
            dict(id=key, name=key, visible=key != "hidden", locked=False, kind="window", sourceId=key)
            for key in ("first", "second", "hidden")
        ]
        self.editor.setProperty("scene", dict(layers=layers))
        self.polish()
        self.editor.setProperty("missingWindowLayerIds", ["first", "hidden"])
        warning = self.item("sourceWarning_first")
        self.assertTrue(warning.isVisible())
        self.assertFalse(self.item("sourceWarning_second").isVisible())
        self.assertFalse(self.item("sourceWarning_hidden").isVisible())
        self.editor.setProperty("missingWindowLayerIds", [])
        self.assertFalse(warning.isVisible())

    def test_sources_commit_in_document_order(self):
        self.window.setProperty("sources", True)
        self.polish()
        start, end = self.center("sourceGrip_3"), self.center("sourceGrip_1")
        self.assertLess(start.y(), end.y())
        self.press(start)
        QTest.mouseMove(self.window, end)
        self.release(end)
        self.assert_move("moveLayer", "3", 1)

    def test_keyboard_move_uses_visual_direction_and_respects_ends(self):
        self.window.setProperty("sources", True)
        self.polish()
        self.item("sourceList").forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Home)
        self.key(Qt.Key.Key_Up, Qt.KeyboardModifier.AltModifier)
        self.assertEqual(self.commands.count(), 0)
        self.key(Qt.Key.Key_Down, Qt.KeyboardModifier.AltModifier)
        self.assert_move("moveLayer", "3", 2)

    def test_keyboard_outline_survives_save_and_clears_on_pointer_selection(self):
        view = self.item("sceneList")
        view.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Home)
        self.editor.execute.connect(lambda *_: self.editor.setProperty("busy", True))
        self.key(Qt.Key.Key_Down, Qt.KeyboardModifier.AltModifier)
        self.assertTrue(self.editor.property("busy"))
        self.editor.setProperty("busy", False)
        self.assertTrue(view.property("currentItem").property("outlined"))
        QTest.mouseClick(self.window, Qt.MouseButton.LeftButton, pos=self.center("sceneRow_2"))
        self.assertFalse(view.property("currentItem").property("outlined"))

    def test_flyout_focus_targets_the_list_or_the_empty_pane_action(self):
        self.pane.focusList(Qt.FocusReason.TabFocusReason.value)
        self.assertTrue(self.item("sceneList").hasActiveFocus())
        self.window.setProperty("rows", 0)
        self.polish()
        self.pane.focusList(Qt.FocusReason.PopupFocusReason.value)
        self.assertTrue(self.item("addScene").hasActiveFocus())

    def test_edge_scroll_retargets_a_held_row_and_cancel_discards_release(self):
        self.window.setProperty("rows", 40)
        self.polish()
        view = self.item("sceneList")
        start = self.center("sceneGrip_0")
        edge = view.mapToScene(QPointF(0, view.height() - 1)).toPoint()
        edge.setX(start.x())
        self.press(start)
        QTest.mouseMove(self.window, edge)
        initial = self.pane.property("dragTo")
        wait_for_signal(self.pane.dragToChanged)
        self.assertGreater(self.pane.property("dragTo"), initial)
        self.assertGreater(view.property("contentY"), view.property("originY"))
        self.assertEqual(self.center("sceneGrip_0"), edge)
        self.pane.cancelDrag()
        self.release(edge)
        self.assertFalse(self.pane.property("dragging"))
        self.assertEqual(self.commands.count(), 0)

    def test_replacing_entries_during_drag_never_moves_the_replacement(self):
        self.window.setProperty("sources", True)
        self.polish()
        start, end = self.center("sourceGrip_3"), self.center("sourceGrip_1")
        self.press(start)
        QTest.mouseMove(self.window, end)
        self.assertTrue(self.pane.property("moving"))
        self.editor.setProperty("scene", {"layers": self.editor.property("entries").toVariant()})
        self.assertFalse(self.pane.property("dragging"))
        self.release(end)
        self.assertEqual(self.commands.count(), 0)

    def test_pending_drop_stays_in_place_until_rejected_by_the_editor(self):
        self.editor.execute.connect(lambda *_: self.editor.setProperty("busy", True))
        start, end = self.center("sceneGrip_0"), self.center("sceneGrip_2")
        self.press(start)
        QTest.mouseMove(self.window, end)
        self.release(end)
        self.assert_move("moveScene", "0", 2)
        self.assertEqual(self.center("sceneGrip_0"), end)
        self.editor.setProperty("busy", False)
        self.assertEqual(self.center("sceneGrip_0"), start)

    def test_published_sources_supersede_pending_order_before_busy_clears(self):
        self.window.setProperty("sources", True)
        self.polish()
        self.editor.execute.connect(lambda *_: self.editor.setProperty("busy", True))
        start, end = self.center("sourceGrip_3"), self.center("sourceGrip_1")
        self.press(start)
        QTest.mouseMove(self.window, end)
        self.release(end)
        self.assert_move("moveLayer", "3", 1)
        self.assertEqual(self.center("sourceGrip_3"), end)
        self.assertEqual(self.center("sourceGrip_2"), start)
        layers = self.editor.property("entries").toVariant()
        layers.insert(1, layers.pop())
        layers[1]["name"] = "Published"
        self.editor.setProperty("scene", {"layers": layers})
        self.assertEqual(self.item("sourceRow_3").property("text"), layers[1]["name"])
        self.editor.setProperty("busy", False)
        self.assertEqual(self.center("sourceGrip_3"), end)

    def test_grabbing_a_partially_visible_row_keeps_the_pointer_offset(self):
        self.window.setProperty("rows", 10)
        self.polish()
        view = self.item("sceneList")
        view.setProperty("contentY", view.property("originY") + self.item("sceneRow_1").height() * 1.25)
        start = self.center("sceneGrip_1")
        self.press(start)
        self.assertTrue(self.pane.property("dragging"))
        self.assertEqual(self.center("sceneGrip_1"), start)
        self.release(start)
        self.assertEqual(self.commands.count(), 0)
