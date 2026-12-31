"""Exercise canvas coordinates and command boundaries without a profile or GPU."""

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QSize, Qt, QUrl
from PySide6.QtGui import QMouseEvent, QWheelEvent
from PySide6.QtQml import QQmlApplicationEngine, QQmlProperty
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtTest import QSignalSpy, QTest

from solin.bootstrap import UI
from solin.features.scenes.validation import validate_layer
from tests.support.qml import qml, require_type
from tests.support.signals import wait_until
from tests.support.window_case import WindowTestCase

HARNESS = b"""
import QtQuick
import "design"
import "scenes"

Window {
    property Component receiver: Component {
        Item {
            property int epoch
            property size sourceSize
            property string error: ""
            signal frameReady()
            signal targetChanged(string endpoint, int pixelWidth, int pixelHeight)
            function retry() { targetChanged("retried", sourceSize.width, sourceSize.height) }
        }
    }
    width: 840
    height: 540
    QtObject {
        id: model
        property bool ready: true
        property bool online: true
        property bool busy: false
        property bool surfaceError: false
        property string error: ""
        property QtObject surfaceSession: QtObject {
            property string state: "ready"
            signal retryRequested()
        }
        property var ptz: ({available: false})
        property string sceneId: "s"
        property string layerId: "a"
        property var document: ({revision: 1})
        property var sourceSizes: ({a: {width: 1920, height: 1080}})
        property var picture: ({})
        function sourceFrame(aspect) { return picture }
        property var scene: ({layers: [{
            id: "a", name: "Layer", kind: "content", sourceId: "content", fit: "contain",
            locked: false, visible: true, mirror: false, rotation: 0,
            x: 0.2, y: 0.2, width: 0.6, height: 0.6,
            crop: {left: 0, top: 0, right: 0, bottom: 0}
        }]})
        readonly property var layer: scene.layers.find(l => l.id === layerId) || ({})
        function selectLayer(id) { layerId = id }
        signal execute(string action, var args)
        signal draft(var value)
        signal cancelDraft()
        signal frameSource(string id)
        signal bindSurface(string endpoint, int width, int height)
        signal retry()
    }
    Item { objectName: "before"; activeFocusOnTab: true }
    SceneCanvas {
        id: canvasItem
        anchors.fill: parent
        anchors.leftMargin: 12
        anchors.topMargin: 8
        editor: model
    }
    Item { objectName: "after"; activeFocusOnTab: true }
    ReorderListView { id: sources; rowHeight: 32 }
    SourceMenu {
        editor: model
        canvas: canvasItem
        fitModes: []
        sourceList: sources
    }
}
"""


class SceneCanvasTests(WindowTestCase):
    def setUp(self):
        self.engine = QQmlApplicationEngine()
        self.addCleanup(self.dispose_engine, self.engine)
        self.engine.loadData(HARNESS, QUrl.fromLocalFile(UI.as_posix() + "/"))
        (window,) = self.engine.rootObjects()
        self.window = require_type(window, QQuickWindow)
        self.resize_window(self.window, QSize(840, 540))
        self.canvas = self.item("sceneCanvas")
        self.stage = self.item("sceneStage")
        self.editor = qml(self.canvas.property("editor"))
        self.commands = QSignalSpy(self.editor.execute)
        self.drafts = QSignalSpy(self.editor.draft)
        self.frames = QSignalSpy(self.editor.frameSource)
        self.original = self.editor.property("layer").toVariant()

    def layer(self, **changes):
        self.editor.setProperty("scene", {"layers": [self.original | changes]})

    def item(self, name: str) -> QQuickItem:
        return require_type(self.window.findChild(QQuickItem, name), QQuickItem)

    def point(self, x: float, y: float) -> QPoint:
        return self.stage.mapToScene(QPointF(x * self.stage.width(), y * self.stage.height())).toPoint()

    def drag(self, start: QPoint, end: QPoint, modifiers=Qt.KeyboardModifier.NoModifier):
        left = Qt.MouseButton.LeftButton
        none = Qt.MouseButton.NoButton
        for kind, point, button, buttons in (
            (QEvent.Type.MouseButtonPress, start, left, left),
            (QEvent.Type.MouseMove, end, none, left),
            (QEvent.Type.MouseButtonRelease, end, left, none),
        ):
            self.app.sendEvent(self.window, QMouseEvent(kind, point, point, button, buttons, modifiers))

    def update(self):
        self.assertEqual(self.commands.count(), 1)
        action, args = self.commands.at(0)
        self.assertEqual(action, "updateLayer")
        return args.toVariant()

    def test_crop_sends_full_draft_then_only_the_changed_fields(self):
        start = self.point(0.2, 0.5)
        self.drag(start, start + QPoint(40, 0), Qt.KeyboardModifier.AltModifier)
        change = self.update()
        self.assertEqual(set(change), {"id", "x", "width", "crop"})
        self.assertAlmostEqual(change["x"] + change["width"], 0.8)
        self.assertAlmostEqual(change["width"] / (1 - change["crop"]["left"]), 0.6)
        preview = self.drafts.at(0)[0].toVariant()
        self.assertEqual(preview, self.editor.property("layer").toVariant() | change)

    def test_alt_crop_keeps_the_original_fit_across_drags_and_restores_it_on_expansion(self):
        self.editor.setProperty("sourceSizes", {"a": {"width": 1440, "height": 1080}})
        original = self.original["crop"] | {"right": 0.125}
        self.layer(crop=original)
        start = self.point(0.2, 0.5)
        for distance in (40, 120, 0):
            self.commands = QSignalSpy(self.editor.execute)
            end = self.point(0.2, 0.5) + QPoint(distance, 0)
            self.drag(start, end, Qt.KeyboardModifier.AltModifier)
            layer = self.editor.property("layer") | self.update()
            validate_layer(layer)
            if distance:
                self.assertEqual(layer["crop"]["beforeFit"], original)
            else:
                self.assertEqual(layer["crop"], original)
            self.layer(**layer)
            start = end

    def test_resize_keeps_the_opposite_edge_and_centers_the_other_axis(self):
        start = self.point(0.8, 0.5)
        self.drag(start, start + QPoint(50, 0))
        after = self.original | self.update()
        self.assertGreater(after["width"], 0.6)
        self.assertAlmostEqual(after["width"], after["height"])
        self.assertAlmostEqual(after["y"] + after["height"] / 2, 0.5)
        self.assertAlmostEqual(after["x"], 0.2)

    def test_shift_resize_keeps_a_grabbable_sliver_off_stage(self):
        self.layer(x=-0.3, width=0.4)
        self.drag(self.point(0.1, 0.5), self.point(-0.1, 0.5), Qt.KeyboardModifier.ShiftModifier)
        after = self.original | {"x": -0.3} | self.update()
        self.assertAlmostEqual(after["x"] + after["width"], 0.02)
        self.assertEqual(after["height"], self.original["height"])

    def test_rotated_mirrored_crop_maps_visual_left_to_source_right(self):
        self.layer(rotation=90, mirror=True, width=0.4)
        area = self.item("sceneSelection")
        start = area.mapToScene(QPointF(0, area.height() / 2)).toPoint()
        self.drag(start, start + QPoint(0, 40), Qt.KeyboardModifier.AltModifier)
        change = self.update()
        self.assertGreater(change["crop"]["right"], 0)
        self.assertEqual(change["crop"]["left"], 0)
        self.assertAlmostEqual(change["width"] * self.stage.width(), 0.4 * self.stage.width() - 40)
        self.assertAlmostEqual((change["y"] - 0.2) * self.stage.height(), 20)

    def test_rotation_uses_viewport_pixels_and_shift_angle_steps(self):
        top = self.point(0.5, 0.2) - QPoint(0, 22)
        self.drag(top, self.point(0.7, 0.51), Qt.KeyboardModifier.ShiftModifier)
        self.assertAlmostEqual(self.update()["rotation"], 90)

    def test_keyboard_focus_follows_the_selection_and_skips_empty_space(self):
        def border():
            return tuple(QQmlProperty(self.canvas, name).read() for name in ("border.width", "border.color"))

        neutral = border()
        selection = self.item("sceneSelection")
        indicator = self.item("sceneSelectionFocus")
        QTest.mouseClick(self.window, Qt.MouseButton.LeftButton, pos=self.point(0.5, 0.5))
        self.assertEqual(border(), neutral)
        self.assertIs(self.window.activeFocusItem(), selection)
        self.assertFalse(indicator.isVisible())
        self.assertIs(self.key(Qt.Key.Key_Tab), self.item("after"))
        self.assertIs(self.key(Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier), selection)
        self.assertTrue(indicator.isVisible())
        self.assertEqual(border(), neutral)
        self.key(Qt.Key.Key_Menu)
        self.item("after").forceActiveFocus(Qt.FocusReason.PopupFocusReason)
        self.assertFalse(indicator.isVisible())
        selection.forceActiveFocus(Qt.FocusReason.OtherFocusReason)
        self.assertTrue(indicator.isVisible())
        QTest.mouseClick(self.window, Qt.MouseButton.LeftButton, pos=self.point(0.5, 0.5))
        self.assertFalse(indicator.isVisible())
        self.key(Qt.Key.Key_Escape)
        self.assertFalse(selection.hasActiveFocus())
        self.assertFalse(self.editor.property("layerId"))
        self.item("before").forceActiveFocus()
        self.assertIs(self.key(Qt.Key.Key_Tab), self.item("after"))

    def test_pending_frame_keeps_escape_until_the_selection_disappears(self):
        self.editor.setProperty("sourceSizes", {})
        qml(self.canvas).beginFraming()
        self.key(Qt.Key.Key_Escape)
        self.assertFalse(self.canvas.property("framing"))
        qml(self.canvas).beginFraming()
        self.editor.selectLayer("")
        self.assertFalse(self.item("sceneSelection").hasActiveFocus())

    def test_pending_save_preserves_focus_but_prevents_reentry(self):
        selection = self.item("sceneSelection")
        selection.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.editor.setProperty("busy", True)
        self.key(Qt.Key.Key_Right)
        self.assertEqual(self.commands.count(), 0)
        self.editor.setProperty("busy", False)
        self.key(Qt.Key.Key_Right)
        self.assertEqual(self.commands.count(), 1)
        self.editor.setProperty("busy", True)
        self.assertIs(self.key(Qt.Key.Key_Tab), self.item("after"))
        self.assertIs(self.key(Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier), self.item("before"))

    def stack_locked_and_hidden_layers(self):
        layers = [
            self.original,
            self.original | {"id": "b", "locked": True},
            self.original | {"id": "c", "visible": False},
        ]
        self.editor.setProperty("scene", {"layers": layers})

    def test_source_menu_spaces_only_applicable_commands_across_selections(self):
        menu = qml(require_type(self.window.findChild(QObject, "sourceMenu"), QObject))
        view = qml(require_type(menu.property("contentItem"), QQuickItem))
        camera = require_type(menu.findChild(QQuickItem, "configureCamera"), QQuickItem)
        for kind in ("content", "camera", "content"):
            with self.subTest(kind=kind):
                self.editor.setProperty("scene", {"layers": [self.original | {"kind": kind}]})
                menu.open()
                self.assertTrue(wait_until(menu.opened, lambda: menu.property("opened")))
                view.forceLayout()
                rows = [item for item in view.property("contentItem").childItems() if item.isVisible()]
                self.assertEqual(camera in rows, kind == "camera")
                height = sum(item.height() for item in rows) + (len(rows) - 1) * view.property("spacing")
                self.assertAlmostEqual(view.property("contentHeight"), height)
                menu.close()
                self.assertTrue(wait_until(menu.closed, lambda: not menu.property("visible")))

    def test_right_click_targets_the_top_visible_source_without_editing(self):
        options = QSignalSpy(qml(self.canvas).optionsRequested)
        self.stack_locked_and_hidden_layers()
        point = self.point(0.4, 0.6)
        QTest.mouseClick(self.window, Qt.MouseButton.RightButton, pos=point)
        self.assertEqual(self.editor.property("layerId"), "b")
        self.assertEqual(options.count(), 1)
        self.assertEqual(QPointF(*options.at(0)), self.canvas.mapFromScene(point))
        self.key(Qt.Key.Key_Menu)
        self.assertEqual(options.count(), 2)
        self.key(Qt.Key.Key_Right)
        self.assertEqual(self.commands.count(), 0)
        self.assertEqual(self.drafts.count(), 0)

    def test_options_ignore_handles_empty_space_and_active_edits(self):
        options = QSignalSpy(qml(self.canvas).optionsRequested)
        center = self.point(0.5, 0.5)
        right = Qt.MouseButton.RightButton
        QTest.mouseClick(self.window, right, pos=self.point(0.5, 0.2) - QPoint(0, 22))
        QTest.mouseClick(self.window, right, pos=self.point(0.1, 0.1))
        self.assertEqual(self.editor.property("layerId"), "a")
        QTest.mousePress(self.window, right, pos=center)
        self.assertFalse(self.canvas.property("interacting"))
        QTest.mouseMove(self.window, self.point(0.7, 0.7))
        QTest.mouseRelease(self.window, right, pos=self.point(0.7, 0.7))
        self.assertEqual(self.drafts.count(), 0)
        self.assertEqual(self.commands.count(), 0)
        qml(self.canvas).beginFraming()
        self.key(Qt.Key.Key_Menu)
        QTest.mouseClick(self.window, right, pos=center)
        self.assertTrue(self.canvas.property("framing"))
        self.key(Qt.Key.Key_Escape)
        self.assertEqual(options.count(), 0)
        self.key(Qt.Key.Key_F10, Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(options.count(), 1)
        selection = self.item("sceneSelection")
        anchor = selection.mapToItem(self.canvas, selection.boundingRect().center())
        self.assertEqual(QPointF(*options.at(0)), anchor)

    def test_first_press_selects_top_visible_layer_and_respects_lock(self):
        self.stack_locked_and_hidden_layers()
        self.drag(self.point(0.5, 0.5), self.point(0.6, 0.4))
        self.assertEqual(self.editor.property("layerId"), "b")
        self.key(Qt.Key.Key_Right)
        qml(self.canvas).beginFraming()
        self.assertFalse(self.canvas.property("framing"))
        self.assertEqual(self.commands.count(), 0)
        self.assertEqual(self.drafts.count(), 0)

    def test_safe_margin_snap_holds_until_release_and_escape_discards_draft(self):
        canceled = QSignalSpy(self.editor.cancelDraft)
        start = self.point(0.5, 0.5)
        margin = self.stage.height() * 0.05
        target = self.point(0.3, 0.5) + QPoint(round(margin), 0)
        QTest.mousePress(self.window, Qt.MouseButton.LeftButton, pos=start)
        for extra, snapped in [(5, True), (12, True), (17, False)]:
            QTest.mouseMove(self.window, target + QPoint(extra, 0))
            self.assertEqual(self.item("sceneGuideX").isVisible(), snapped)
            if snapped:
                self.assertAlmostEqual(self.item("sceneSelection").x(), margin)
        self.key(Qt.Key.Key_Escape)
        QTest.mouseRelease(self.window, Qt.MouseButton.LeftButton, pos=target)
        self.assertEqual(canceled.count(), 1)
        self.assertEqual(self.commands.count(), 0)
        self.assertAlmostEqual(self.item("sceneSelection").x(), self.stage.width() * 0.2)

    def test_control_disables_snapping_and_keyboard_moves_one_pixel(self):
        start = self.point(0.5, 0.5)
        self.drag(start, start + QPoint(6, 0), Qt.KeyboardModifier.ControlModifier)
        self.assertAlmostEqual((self.update()["x"] - 0.2) * self.stage.width(), 6)
        self.commands = QSignalSpy(self.editor.execute)
        self.key(Qt.Key.Key_Up)
        self.assertAlmostEqual((0.2 - self.update()["y"]) * self.stage.height(), 1)

    def test_revision_change_during_drag_never_commits_stale_geometry(self):
        QTest.mousePress(self.window, Qt.MouseButton.LeftButton, pos=self.point(0.5, 0.5))
        QTest.mouseMove(self.window, self.point(0.6, 0.6))
        self.assertTrue(self.canvas.property("interacting"))
        self.editor.setProperty("document", {"revision": 2})
        QTest.mouseRelease(self.window, Qt.MouseButton.LeftButton, pos=self.point(0.7, 0.7))
        self.assertFalse(self.canvas.property("interacting"))
        self.assertEqual(self.commands.count(), 0)

    def test_trimming_a_margin_does_not_trim_the_picture_in_frame_or_fill(self):
        crop = self.original["crop"]
        self.layer(x=0.1, y=0, width=0.9, height=1, crop=crop | dict(left=0.1, beforeFit=crop))
        self.editor.setProperty("sourceSizes", {"a": {"width": 1440, "height": 1080}})
        self.editor.setProperty("picture", dict(width=0.75, height=1, crop=crop))
        qml(self.canvas).beginFraming()
        frame = self.item("sceneFrame")
        self.assertAlmostEqual(frame.x() / self.stage.width(), 0.125)
        self.assertAlmostEqual(frame.width() / self.stage.width(), 0.75)
        self.key(Qt.Key.Key_Escape)
        qml(self.item("fillFromCrop")).click()
        self.assertEqual(self.update()["crop"], dict(left=0, right=0, top=0.125, bottom=0.125))

    def test_fill_from_crop_expands_around_the_mirrored_focus_in_one_edit(self):
        crop = dict(left=0.3, right=0.4, top=0.1, bottom=0.1)
        self.layer(x=0.4, y=0.1, width=0.3, height=0.8, mirror=True, crop=crop)
        fill = qml(self.item("fillFromCrop"))
        fill.click()
        updated = self.editor.property("layer") | self.update()
        self.assertEqual([updated[k] for k in ("x", "y", "width", "height")], [0, 0, 1, 1])
        self.assertEqual(updated["fit"], "cover")
        self.assertTrue(updated["mirror"])
        for edge, value in (crop | dict(left=0.05, right=0.15)).items():
            self.assertAlmostEqual(updated["crop"][edge], value)
        self.layer(**updated)
        fill.click()
        self.assertEqual(self.commands.count(), 1)

    def test_fill_from_crop_uses_authored_geometry_without_a_live_source(self):
        self.editor.setProperty("sourceSizes", {})
        self.editor.setProperty("online", False)
        self.layer(width=0.8, height=0.3, crop=dict(left=0.1, right=0.1, top=0.3, bottom=0.4))
        fill = qml(self.item("fillFromCrop"))
        self.assertTrue(fill.isEnabled())
        fill.click()
        crop = self.update()["crop"]
        self.assertAlmostEqual(crop["top"], 0.05)
        self.assertAlmostEqual(crop["bottom"], 0.15)
        self.assertEqual(self.frames.count(), 0)

    def test_fill_from_crop_expands_up_to_the_edge_before_tightening(self):
        self.editor.setProperty("sourceSizes", {"a": {"width": 640, "height": 480}})
        self.layer(width=0.3, height=0.8, fit="cover", crop=dict(left=0.05, right=0.65, top=0.1, bottom=0.1))
        qml(self.item("fillFromCrop")).click()
        crop = self.update()["crop"]
        self.assertAlmostEqual(crop["left"], 0)
        self.assertAlmostEqual(crop["right"], 0.6)
        self.assertAlmostEqual(crop["top"], 0.3)
        self.assertAlmostEqual(crop["bottom"], 0.3)

    def test_fill_from_crop_keeps_an_existing_canvas_aspect_crop_exact(self):
        self.editor.setProperty("sourceSizes", {"a": {"width": 720, "height": 1280}})
        self.layer(crop=dict(left=0.2, right=0.4, top=0.1, bottom=0.5))
        qml(self.item("fillFromCrop")).click()
        self.assertNotIn("crop", self.update())

    def test_fill_from_crop_preserves_focus_at_the_per_edge_limit(self):
        crop = dict(left=0, right=0, top=0.985, bottom=0)
        self.layer(width=0.001, height=1, crop=crop)
        qml(self.item("fillFromCrop")).click()
        updated = self.editor.property("layer") | self.update()
        validate_layer(updated)
        self.assertEqual(updated["fit"], "cover")
        self.assertAlmostEqual(updated["crop"]["top"], 0.99)
        self.assertAlmostEqual(updated["crop"]["bottom"], 0.005)

    def test_fill_from_crop_respects_edit_restrictions(self):
        fill = qml(self.item("fillFromCrop"))
        for changes in (dict(locked=True), dict(visible=False), dict(rotation=90)):
            with self.subTest(**changes):
                self.layer(**changes)
                self.assertFalse(fill.isEnabled())
        self.layer()
        self.editor.setProperty("busy", True)
        self.assertFalse(fill.isEnabled())
        self.editor.setProperty("busy", False)
        qml(self.canvas).beginFraming()
        self.assertFalse(fill.isEnabled())

    def test_pending_source_and_dimension_change_cannot_be_applied(self):
        self.editor.setProperty("sourceSizes", {})
        qml(self.canvas).beginFraming()
        self.assertTrue(self.canvas.property("framing"))
        self.assertFalse(self.canvas.property("framingReady"))
        self.key(Qt.Key.Key_Return)
        self.editor.setProperty("sourceSizes", {"a": {"width": 720, "height": 1280}})
        self.assertTrue(self.canvas.property("framingReady"))
        box = self.item("sceneFrame")
        self.assertAlmostEqual(box.width() / box.height(), 16 / 9)
        self.assertAlmostEqual(box.width() / self.stage.height(), 9 / 16)
        self.editor.setProperty("sourceSizes", {"a": {"width": 1920, "height": 1080}})
        self.assertFalse(self.canvas.property("framing"))
        self.key(Qt.Key.Key_Return)
        self.assertEqual(self.commands.count(), 0)
        self.assertEqual(self.frames.at(1), [""])

    def test_frame_keeps_output_aspect_across_resize_and_applies_once(self):
        self.layer(mirror=True)
        qml(self.canvas).beginFraming()
        self.drag(self.point(0, 0), self.point(0.2, 0.2))
        self.resize_window(self.window, QSize(480, 320))
        box = self.item("sceneFrame")
        self.assertAlmostEqual(box.width() / box.height(), 16 / 9)
        before = box.x()
        self.key(Qt.Key.Key_Left, Qt.KeyboardModifier.ShiftModifier)
        self.assertAlmostEqual(box.x(), before - 10)
        self.assertEqual(self.drafts.count(), 0)
        self.assertEqual(self.commands.count(), 0)
        self.key(Qt.Key.Key_Return)
        updated = self.original | self.update()
        self.assertEqual(updated["fit"], "cover")
        self.assertEqual([updated[k] for k in ("x", "y", "width", "height")], [0, 0, 1, 1])
        self.assertAlmostEqual(updated["crop"]["left"], 10 / self.stage.width())
        self.assertEqual([self.frames.at(i) for i in range(self.frames.count())], [["a"], [""]])

    def test_unchanged_implicit_cover_and_escape_leave_history_untouched(self):
        self.layer(x=0, y=0, width=1, height=1, fit="cover")
        self.editor.setProperty("sourceSizes", {"a": {"width": 640, "height": 480}})
        qml(self.canvas).beginFraming()
        self.key(Qt.Key.Key_Return)
        qml(self.canvas).beginFraming()
        self.key(Qt.Key.Key_Up)
        self.key(Qt.Key.Key_Escape)
        self.assertFalse(self.canvas.property("framing"))
        self.assertEqual(self.frames.at(3), [""])
        self.assertEqual(self.commands.count(), 0)

    def test_async_release_keeps_the_preview_until_the_command_settles(self):
        self.editor.execute.connect(lambda *_: self.editor.setProperty("busy", True))
        start = self.point(0.5, 0.5)
        self.drag(start, start + QPoint(60, 0))
        selection = self.item("sceneSelection")
        self.assertAlmostEqual(selection.x(), self.update()["x"] * self.stage.width())
        # A failed save publishes no new document.
        self.editor.setProperty("busy", False)
        self.assertAlmostEqual(selection.x(), self.original["x"] * self.stage.width())

    def test_framing_wheel_keeps_the_pixel_under_the_pointer_fixed(self):
        qml(self.canvas).beginFraming()
        anchor = self.point(0.25, 0.7)
        box = self.item("sceneFrame")
        before = box.mapFromScene(anchor)
        original = box.size()
        event = QWheelEvent(
            anchor,
            anchor,
            QPoint(),
            QPoint(0, 120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.ScrollUpdate,
            False,
        )
        self.app.sendEvent(self.window, event)
        after = box.mapFromScene(anchor)
        self.assertLess(box.width(), original.width())
        self.assertAlmostEqual(before.x() / original.width(), after.x() / box.width())
        self.assertAlmostEqual(before.y() / original.height(), after.y() / box.height())
        self.assertEqual(self.commands.count(), 0)

    def open_surface(self) -> QQuickItem:
        video = self.item("sceneVideo")
        video.setProperty("sourceComponent", self.window.property("receiver"))
        self.window.show()
        return video

    def test_surface_failure_cancels_framing_and_retry_reattaches(self):
        bindings = QSignalSpy(self.editor.bindSurface)
        video = self.open_surface()
        surface = qml(video.property("item"))
        surface.targetChanged.emit("gpu", 1280, 720)
        qml(self.canvas).beginFraming()
        surface.targetChanged.emit("", 0, 0)
        self.assertFalse(self.canvas.property("framing"))
        surface.setProperty("error", "transport")
        retry = self.item("sceneRetry")
        self.assertTrue(retry.isVisible())
        qml(retry).click()
        self.assertEqual(bindings.at(1), ["", 0, 0])
        self.assertEqual(bindings.at(2)[0], "retried")

    def test_local_receiver_failure_remains_distinct_from_renderer_loss(self):
        video = self.open_surface()
        surface = qml(video.property("item"))
        surface.setProperty("error", "import")
        self.editor.property("surfaceSession").setProperty("state", "failed")
        self.assertTrue(video.property("receiverFailed"))

    def test_renderer_loss_preserves_visible_demand_and_does_not_revive_a_hidden_canvas(self):
        session = self.editor.property("surfaceSession")
        bindings = QSignalSpy(self.editor.bindSurface)
        video = self.open_surface()
        surface = qml(video.property("item"))
        surface.targetChanged.emit("first", 1280, 720)
        self.assertTrue(video.property("waiting"))
        surface.frameReady.emit()
        self.assertFalse(video.property("waiting"))
        session.setProperty("state", "failed")
        self.assertEqual(surface.property("epoch"), 0)
        surface.targetChanged.emit("", 0, 0)
        self.assertTrue(video.property("failed"))
        self.assertEqual(bindings.count(), 1)
        session.setProperty("state", "starting")
        self.assertTrue(video.property("waiting"))
        self.assertEqual(surface.property("epoch"), 0)
        session.setProperty("state", "ready")
        self.assertGreater(surface.property("epoch"), 0)
        surface.targetChanged.emit("replacement", 1280, 720)
        session.setProperty("state", "failed")
        self.canvas.setVisible(False)
        qml(session).retryRequested.emit()
        session.setProperty("state", "ready")
        self.assertIsNone(video.property("item"))
        self.assertEqual(bindings.at(2), ["", 0, 0])

    def test_surface_attaches_before_online_and_releases_on_hide_and_destruction(self):
        self.editor.setProperty("online", False)
        bindings = QSignalSpy(self.editor.bindSurface)
        video = self.open_surface()
        for index in range(2):
            self.canvas.setVisible(True)
            surface = qml(video.property("item"))
            self.assertGreater(surface.property("epoch"), 0)
            surface.targetChanged.emit("gpu", 1280, 720)
            self.assertEqual(bindings.at(2 * index), ["gpu", 1280, 720])
            if index == 0:
                self.canvas.setVisible(False)
            else:
                self.canvas.deleteLater()
                self.app.sendPostedEvents(self.canvas, QEvent.Type.DeferredDelete)
            self.assertEqual(bindings.count(), 2 * index + 2)
            self.assertEqual(bindings.at(2 * index + 1), ["", 0, 0])
