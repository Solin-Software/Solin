"""Exercise the actual composition document with a standalone Qt Quick canvas."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import Property, QPoint, QPointF, QSize, Qt, QUrl
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtTest import QSignalSpy, QTest

from solin.bootstrap import UI
from solin.features.compositions.editor import Editor
from solin.features.compositions.model import Document, Layer
from solin.features.compositions.presets import builtins
from tests.support.qml import qml, require_type
from tests.support.signals import wait_until
from tests.support.window_case import WindowTestCase

HARNESS = b"""
import QtQuick
import "compositions"

Window {
    id: host
    required property var model
    CompositionCanvas {
        anchors.fill: parent
        editor: host.model
    }
}
"""
LEFT = Qt.MouseButton.LeftButton
TITLE = Layer("title", "text", "Title", x=0.15, y=0.3, width=0.4, text="Sample", font_size=0.08)
PICTURE = Layer("photo", "image", "Photo", source="a" * 64 + ".png")


class CanvasEditor(Editor):
    @property
    def editable(self) -> bool:
        return not self.busy

    @Property(int, constant=True)
    def width(self) -> int:
        return 1920

    @Property(int, constant=True)
    def height(self) -> int:
        return 1080


class CompositionCanvasTests(WindowTestCase):
    def setUp(self):
        self.assets = Path(self.enterContext(TemporaryDirectory()))
        self.engine = QQmlApplicationEngine()
        self.addCleanup(self.dispose_engine, self.engine)
        self.editor = CanvasEditor(self.assets, self.engine)
        self.editor.reset(Document((TITLE,)))
        self.engine.setInitialProperties({"model": self.editor})
        self.engine.loadData(HARNESS, QUrl.fromLocalFile(UI.as_posix() + "/"))
        (window,) = self.engine.rootObjects()
        self.window = require_type(window, QQuickWindow)
        self.resize_window(self.window, QSize(832, 482))
        self.canvas = self.item("compositionCanvas")
        self.stage = self.item("compositionStage")
        self.box = self.item("compositionSelection")

    def item(self, name: str) -> QQuickItem:
        return require_type(self.window.findChild(QQuickItem, name), QQuickItem)

    def point(self, x: float, y: float) -> QPoint:
        return self.stage.mapToScene(QPointF(x * self.stage.width(), y * self.stage.height())).toPoint()

    def test_drag_snaps_cancels_and_undoes_as_one_edit(self):
        start = self.point(0.35, 0.34)
        end = self.point(0.503, 0.34)
        for cancel in (True, False):
            QTest.mousePress(self.window, LEFT, pos=start)
            QTest.mouseMove(self.window, self.point(0.4, 0.4))
            QTest.mouseMove(self.window, end)
            self.assertAlmostEqual(self.editor.property("selected")["x"], 0.3)
            if cancel:
                self.key(Qt.Key.Key_Escape)
            QTest.mouseRelease(self.window, LEFT, pos=end)
            self.assertEqual(self.editor.canUndo, not cancel)
            self.key(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
            self.assertEqual(self.editor.state.document.layers, (TITLE,))

    def test_resize_reflows_sides_and_scales_type_from_vertical_handle(self):
        for side in (True, False):
            start = self.box.mapToScene(
                QPointF(self.box.width() * (1 if side else 0.5), self.box.height() * (0.5 if side else 1))
            ).toPoint()
            end = start + (QPoint(60, 0) if side else QPoint(0, 12))
            QTest.mousePress(self.window, LEFT, pos=start)
            QTest.mouseMove(self.window, end)
            QTest.mouseRelease(self.window, LEFT, pos=end)
            after = self.editor.property("selected")
            self.assertGreater(after["width"], TITLE.width)
            if side:
                self.assertEqual(after["font_size"], TITLE.font_size)
            else:
                self.assertAlmostEqual(after["width"] / TITLE.width, after["font_size"] / TITLE.font_size)
                self.assertAlmostEqual(after["x"] + after["width"] / 2, TITLE.x + TITLE.width / 2)
            self.editor.undo()

    def test_window_resize_keeps_template_image_loaded(self):
        self.editor.reset(builtins()[0].document)
        self.window.show()
        self.assertTrue(QTest.qWaitForWindowExposed(self.window))
        canvas = qml(self.canvas)
        self.assertTrue(wait_until(canvas.readyChanged, lambda: bool(canvas.property("ready"))))
        changes = QSignalSpy(canvas.readyChanged)
        for width in range(540, 820, 13):
            self.resize_window(self.window, QSize(width, 500))
        self.assertEqual(changes.count(), 0)

    def test_selection_nudge_and_lock(self):
        self.editor.reset(
            Document((replace(TITLE, id="hidden", visible=False), TITLE, replace(TITLE, id="behind")))
        )
        QTest.mouseClick(self.window, LEFT, pos=self.point(0.35, 0.34))
        self.assertEqual(self.editor.selection, TITLE.id)
        self.key(Qt.Key.Key_Right)
        self.key(Qt.Key.Key_Down, Qt.KeyboardModifier.ShiftModifier)
        self.assertAlmostEqual(self.editor.property("selected")["x"], TITLE.x + 1 / 1920)
        self.assertAlmostEqual(self.editor.property("selected")["y"], TITLE.y + 10 / 1080)
        self.editor.setLocked(TITLE.id, True)
        before = self.editor.state.document
        self.key(Qt.Key.Key_Delete)
        self.key(Qt.Key.Key_F2)
        self.assertFalse(self.canvas.property("editing"))
        self.assertEqual(self.editor.state.document, before)
        self.key(Qt.Key.Key_Escape)
        self.assertFalse(self.editor.selection)

    def test_double_click_cancel_then_keyboard_multiline_commit(self):
        pos = self.point(0.35, 0.34)
        QTest.mouseDClick(self.window, LEFT, pos=pos)
        self.assertTrue(self.canvas.property("editing"))
        self.key(Qt.Key.Key_A)
        self.key(Qt.Key.Key_Escape)
        self.assertFalse(self.editor.canUndo)
        self.key(Qt.Key.Key_F2)
        self.assertTrue(self.canvas.property("editing"))
        self.key(Qt.Key.Key_A)
        self.key(Qt.Key.Key_Return)
        self.key(Qt.Key.Key_B)
        self.key(Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
        self.assertFalse(self.canvas.property("editing"))
        self.assertEqual(self.editor.property("selected")["text"].splitlines(), ["a", "b"])
        self.assertLess(self.editor.property("selected")["y"], TITLE.y)
        self.editor.undo()
        self.assertEqual(self.editor.state.document.layers, (TITLE,))

    def test_explicit_finish_commits_only_the_inline_draft_and_restores_keys(self):
        qml(self.canvas).editText()
        self.key(Qt.Key.Key_X)
        qml(self.canvas).finishEdit(True)
        self.assertEqual(self.editor.property("selected")["text"], "x")
        self.key(Qt.Key.Key_Right)
        self.assertGreater(self.editor.property("selected")["x"], TITLE.x)
        self.assertEqual(self.editor.property("selected")["text"], "x")

    def capture(self) -> QImage:
        self.assertTrue(wait_until(qml(self.canvas).readyChanged, lambda: self.canvas.property("ready")))
        spy = QSignalSpy(qml(self.canvas).captured)
        qml(self.canvas).capture()
        self.assertTrue(wait_until(qml(self.canvas).captured, lambda: spy.count() > 0))
        return require_type(spy.at(0)[0], QImage)

    def test_first_capture_waits_for_async_artwork_without_an_edit(self):
        self.window.show()
        self.assertTrue(QTest.qWaitForWindowExposed(self.window))
        image = QImage(160, 90, QImage.Format.Format_RGB32)
        image.fill(QColor("red"))
        self.assertTrue(image.save(str(self.assets / PICTURE.source)))
        canvas = qml(self.canvas)
        spy = QSignalSpy(canvas.captured)
        self.editor.reset(Document((PICTURE,)))
        self.assertFalse(self.canvas.property("ready"))
        canvas.capture()
        self.assertTrue(wait_until(canvas.captured, lambda: spy.count() > 0))
        result = require_type(spy.at(0)[0], QImage)
        self.assertEqual(result.pixelColor(960, 540), QColor("red"))

    def test_unavailable_capture_fails_once_and_hidden_images_do_not_block(self):
        spy = QSignalSpy(qml(self.canvas).captured)
        qml(self.canvas).capture()
        self.assertEqual(spy.count(), 1)
        self.assertIsNone(spy.at(0)[0])
        self.editor.reset(Document((replace(PICTURE, visible=False),)))
        self.assertTrue(self.canvas.property("ready"))
        self.editor.setVisible(PICTURE.id, True)
        self.assertFalse(self.canvas.property("ready"))

    def test_image_framing_and_blur_reach_output_pixels(self):
        photo = QImage(1920, 1080, QImage.Format.Format_RGB32)
        photo.fill(QColor("black"))
        painter = QPainter(photo)
        painter.fillRect(960, 0, 960, 1080, QColor("white"))
        painter.end()
        self.assertTrue(photo.save(str(self.assets / PICTURE.source)))
        self.editor.reset(Document((replace(PICTURE, zoom=2, offset_x=0.25),)))
        self.window.show()
        self.assertTrue(QTest.qWaitForWindowExposed(self.window))
        sharp = self.capture()
        self.assertEqual(sharp.pixelColor(1434, 540), QColor("black"))
        self.assertEqual(sharp.pixelColor(1446, 540), QColor("white"))
        self.editor.updateLayer({"blur": 1})
        blurred = self.capture()
        self.assertGreater(blurred.pixelColor(1434, 540).red(), 0)
        self.assertLess(blurred.pixelColor(1446, 540).red(), 255)

    def test_busy_capture_is_clean_and_uses_physical_output_size(self):
        photo = QImage(160, 160, QImage.Format.Format_RGB32)
        photo.fill(QColor("red"))
        self.assertTrue(photo.save(str(self.assets / PICTURE.source)))
        layer = replace(PICTURE, fit="contain", overlay_opacity=0.5)
        self.editor.reset(Document((layer,)))
        self.window.show()
        self.assertTrue(QTest.qWaitForWindowExposed(self.window))
        self.editor.frozen = True
        self.editor.busyChanged.emit()
        result = self.capture()
        self.assertEqual(result.size(), QSize(1920, 1080))
        self.assertEqual(result.pixelColor(0, 0), QColor("black"))
        self.assertAlmostEqual(result.pixelColor(960, 540).red(), 127, delta=2)
        self.assertEqual(result.pixelColor(200, 540), QColor("black"))
