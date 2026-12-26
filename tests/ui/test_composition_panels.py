"""Exercise the composition panels against the document editor without storage or rendering."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import Property, QPoint, QPointF, QSize, Qt, QUrl, Slot
from PySide6.QtGui import QColor
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtTest import QSignalSpy, QTest

from solin.bootstrap import UI
from solin.features.compositions.editor import Editor
from solin.features.compositions.model import Document, Layer
from tests.support.qml import qml, require_type
from tests.support.signals import wait_until
from tests.support.window_case import WindowTestCase

HARNESS = b"""
import QtQuick
import "design"
import "compositions"

InteractionWindow {
    id: host
    required property var model
    width: 520
    height: 640
    CompositionLayers {
        objectName: "layers"
        editor: host.model
        height: parent.height
    }
    CompositionInspector {
        objectName: "inspector"
        anchors.right: parent.right
        editor: host.model
        height: parent.height
    }
}
"""
LEFT = Qt.MouseButton.LeftButton
TITLE = Layer("title", "text", "Title", font_size=0.1, text="Title")
PHOTO = Layer("photo", "image", "Photo", zoom=2, offset_y=0.25, source="a" * 64 + ".png")
FIXED = Layer("fixed", "text", "Locked", locked=True)


class PanelEditor(Editor):
    remembered = ""

    @property
    def editable(self) -> bool:
        return not self.busy

    @Property(int, constant=True)
    def width(self) -> int:
        return 1280

    @Property(int, constant=True)
    def height(self) -> int:
        return 720

    @Property("QStringList", constant=True)  # pyright: ignore[reportArgumentType] -- Qt metatype
    def palette(self) -> list[str]:
        return ["#AB1234"]

    @Slot(str)
    def rememberColor(self, color: str) -> None:
        self.remembered = color


class CompositionPanelTests(WindowTestCase):
    def setUp(self):
        self.engine = QQmlApplicationEngine()
        self.addCleanup(self.dispose_engine, self.engine)
        self.editor = PanelEditor(Path(self.enterContext(TemporaryDirectory())), self.engine)
        self.editor.reset(Document((TITLE, PHOTO, FIXED)))
        self.engine.setInitialProperties({"model": self.editor})
        self.engine.loadData(HARNESS, QUrl.fromLocalFile(UI.as_posix() + "/"))
        (window,) = self.engine.rootObjects()
        self.window = require_type(window, QQuickWindow)
        self.resize_window(self.window, QSize(520, 640))
        self.polish()

    def polish(self):
        self.engine.incubationController().incubateFor(1000)
        for item in self.visual_items(self.window.contentItem()):
            item.ensurePolished()

    def item(self, name: str) -> QQuickItem:
        return next(i for i in self.visual_items(self.window.contentItem()) if i.objectName() == name)

    def point(self, name: str) -> QPoint:
        item = self.item(name)
        return item.mapToScene(QPointF(item.width() / 2, item.height() / 2)).toPoint()

    def click(self, name: str):
        item = self.item(name)
        self.assertTrue(item.isVisible())
        qml(item).click()

    def test_keyboard_moves_use_front_first_indices_and_respect_locks(self):
        self.item("compositionLayerList").forceActiveFocus()
        self.key(Qt.Key.Key_Down, Qt.KeyboardModifier.AltModifier)
        self.assertEqual(self.editor.state.document.layers, (PHOTO, TITLE, FIXED))
        self.key(Qt.Key.Key_End)
        self.key(Qt.Key.Key_Up, Qt.KeyboardModifier.AltModifier)
        self.assertEqual(self.editor.state.document.layers, (PHOTO, TITLE, FIXED))
        self.assertFalse(self.item("compositionContent").isEnabled())

    def test_drag_commits_on_release_and_escape_discards_the_preview(self):
        start = self.point("compositionGrip_title")
        end = self.point("compositionGrip_photo")
        for cancel in (True, False):
            QTest.mousePress(self.window, LEFT, pos=start)
            QTest.mouseMove(self.window, end)
            self.assertTrue(self.item("compositionLayerList").property("reordering"))
            self.assertFalse(self.editor.canUndo)
            if cancel:
                self.key(Qt.Key.Key_Escape)
            QTest.mouseRelease(self.window, LEFT, pos=end)
            self.assertEqual(self.editor.canUndo, not cancel)
        self.assertEqual(self.editor.state.document.layers, (PHOTO, TITLE, FIXED))

    def test_row_controls_target_their_own_layer_without_selecting_it(self):
        self.click("compositionEye_photo")
        self.click("compositionLock_fixed")
        _, photo, fixed = self.editor.state.document.layers
        self.assertFalse(photo.visible)
        self.assertFalse(fixed.locked)
        self.assertEqual(self.editor.state.selection, TITLE.id)

    def test_palette_targets_text_overlay_and_background_independently(self):
        for row in ("compositionLayer_title", "compositionLayer_photo", "compositionBackground"):
            self.click(row)
            self.click("compositionSwatch_#AB1234")
        title, photo, _ = self.editor.state.document.layers
        self.assertEqual(QColor(title.color), QColor("#AB1234"))
        self.assertEqual(QColor(photo.overlay_color), QColor("#AB1234"))
        self.assertEqual(QColor(self.editor.state.document.color), QColor("#AB1234"))

    def test_picker_changes_only_the_layer_it_was_opened_for(self):
        def pick(channel: str) -> None:
            self.click("compositionColor")
            self.item(channel).forceActiveFocus()
            self.key(Qt.Key.Key_Down)

        pick("colorChannelR")
        self.editor.pick(PHOTO.id)
        self.key(Qt.Key.Key_Return)
        self.assertFalse(self.editor.canUndo)
        self.assertFalse(self.editor.remembered)

        self.editor.pick(TITLE.id)
        pick("colorOpacityField")
        self.key(Qt.Key.Key_Return)
        title, photo, _ = self.editor.state.document.layers
        self.assertEqual(photo, PHOTO)
        self.assertEqual(QColor(title.color).rgb(), QColor(TITLE.color).rgb())
        self.assertLess(QColor(title.color).alpha(), 255)
        self.assertEqual(self.editor.remembered, title.color)

    def test_font_size_uses_canvas_pixels_and_selection_does_not_write(self):
        size = self.item("compositionFontSize")
        self.assertEqual(size.property("value"), 72)
        size.forceActiveFocus()
        self.key(Qt.Key.Key_Up)
        self.assertAlmostEqual(self.editor.state.document.layers[0].font_size, 73 / 720)
        self.editor.pick("photo")
        self.assertFalse(size.isVisible())
        self.editor.undo()
        self.assertEqual(self.editor.state.document.layers, (TITLE, PHOTO, FIXED))

    def test_image_framing_reset_and_slider_gesture(self):
        self.editor.pick("photo")
        self.polish()
        self.click("resetCompositionFraming")
        self.assertEqual(self.editor.state.document.layers[1].zoom, 1)
        self.assertEqual(self.editor.state.document.layers[1].offset_y, 0)
        point = self.point("composition_zoom")
        for cancel in (True, False):
            QTest.mousePress(self.window, LEFT, pos=point)
            QTest.mouseMove(self.window, point + QPoint(36, 0))
            self.assertGreater(self.editor.state.document.layers[1].zoom, 1)
            if cancel:
                self.key(Qt.Key.Key_Escape)
            QTest.mouseRelease(self.window, LEFT, pos=point)
            if not cancel:
                self.editor.undo()
            self.assertEqual(self.editor.state.document.layers[1].zoom, 1)
        self.editor.undo()
        self.assertEqual(self.editor.state.document.layers[1], PHOTO)

    def test_add_text_requests_inline_edit_only_after_selection(self):
        panel = self.item("layers")
        edits = QSignalSpy(qml(panel).editText)
        self.click("addCompositionText")
        self.assertEqual(edits.count(), 1)
        self.assertEqual(self.editor.state.selection, self.editor.state.document.layers[0].id)
        self.assertNotEqual(self.editor.state.selection, TITLE.id)
        self.editor.setLocked(self.editor.state.selection, True)
        QTest.mouseDClick(
            self.window, LEFT, pos=self.point("compositionLayer_" + self.editor.state.selection)
        )
        self.assertEqual(edits.count(), 1)

    def test_context_menu_renames_the_requested_layer_without_changing_its_content(self):
        self.click("compositionOptions_photo")
        self.polish()
        self.click("renameCompositionLayer")
        self.polish()
        field = self.item("compositionLayerName")
        self.assertTrue(wait_until(field.activeFocusChanged, field.hasActiveFocus))
        self.key(Qt.Key.Key_Space)
        self.key(Qt.Key.Key_Return)
        self.assertFalse(self.editor.canUndo)
        field.setProperty("text", "  New name  ")
        self.key(Qt.Key.Key_Return)
        title, photo, _ = self.editor.state.document.layers
        self.assertEqual(photo.name, "New name")
        self.assertEqual(photo.source, PHOTO.source)
        self.assertEqual(title, TITLE)

    def test_text_input_and_undo_refresh_the_same_field(self):
        field = self.item("compositionContent")
        field.forceActiveFocus()
        qml(field).selectAll()
        self.key(Qt.Key.Key_X)
        self.key(Qt.Key.Key_Return)
        self.key(Qt.Key.Key_Y)
        self.assertEqual(self.editor.state.document.layers[0].text, "x\ny")
        self.editor.undo()
        self.assertEqual(field.property("text"), TITLE.text)

    def test_removing_last_layer_leaves_background_editable(self):
        self.editor.reset(Document((TITLE,)))
        self.item("compositionLayerList").forceActiveFocus()
        self.key(Qt.Key.Key_Delete)
        self.assertFalse(self.editor.state.document.layers)
        self.assertTrue(self.item("compositionBackground").hasActiveFocus())
        self.assertFalse(self.item("compositionLayerList").property("activeFocusOnTab"))
        self.click("compositionSwatch_#AB1234")
        self.assertEqual(QColor(self.editor.state.document.color), QColor("#AB1234"))

    def test_rejected_text_does_not_leave_the_inspector_ahead_of_the_document(self):
        full = replace(TITLE, text="x" * 4000)
        self.editor.reset(Document((full,)))
        field = self.item("compositionContent")
        field.forceActiveFocus()
        self.key(Qt.Key.Key_End, Qt.KeyboardModifier.ControlModifier)
        self.key(Qt.Key.Key_Y)
        self.assertFalse(self.editor.canUndo)
        self.assertEqual(field.property("text"), full.text)
        self.editor.reset(Document((TITLE,)))
        self.assertEqual(field.property("text"), TITLE.text)
