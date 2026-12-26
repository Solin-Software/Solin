"""Exercise the page with a real QML scene graph and disposable profile."""

from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QObject, QSize, QUrl
from PySide6.QtGui import QImage
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QSignalSpy

from solin.features.compositions.presenter import Compositions, _output_frame
from tests.support.playback import simulate_playback
from tests.support.qml import qml, require_type
from tests.support.signals import wait_until
from tests.support.window_case import WindowTestCase


def test_fractional_scale_rounding_preserves_physical_output_and_content():
    frame = QImage(1367, 768, QImage.Format.Format_RGB32)
    frame.fill(0xFF336699)
    frame.setDevicePixelRatio(1.5)
    target = QSize(1366, 768)
    output = _output_frame(frame, target)
    assert output.size() == target
    assert output.devicePixelRatio() == 1
    assert output.pixel(target.width() - 1, 0) == frame.pixel(0, 0)


class FirstProjectionTests(WindowTestCase):
    def test_existing_document_can_project_as_soon_as_page_opens(self):
        simulate_playback(self)
        self.create_window()
        self.window.show()
        session = self.workspace.property("session")
        editor = require_type(session.property("compositions"), Compositions)
        editor.start()
        self.assertTrue(wait_until(editor.readyChanged, lambda: editor.property("ready")))
        self.open_section("compositions")
        stage = qml(
            next(i for i in self.visual_items(self.workspace) if i.objectName() == "compositionCanvas")
        )
        self.assertTrue(wait_until(stage.visibleChanged, lambda: stage.isVisible()))
        button = next(i for i in self.visual_items(self.workspace) if i.objectName() == "projectComposition")
        player = session.player
        qml(button).click()
        self.assertTrue(wait_until(player.trackChanged, lambda: player.property("isImage")))
        self.assertFalse(editor.property("dirty"))

    def test_project_when_template_opens_without_editing_or_waiting_for_images(self):
        simulate_playback(self)
        self.create_window()
        self.window.show()
        session = self.workspace.property("session")
        editor = require_type(session.property("compositions"), Compositions)
        errors = QSignalSpy(editor.failed)
        warnings: list[str] = []
        self.engine.warnings.connect(lambda errors: warnings.extend(e.toString() for e in errors))
        self.open_section("compositions")
        button = next(i for i in self.visual_items(self.workspace) if i.objectName() == "projectComposition")
        qml(button).click()
        player = session.player
        self.assertTrue(
            wait_until(player.trackChanged, lambda: player.property("isImage") or errors.count() > 0)
        )
        self.assertEqual(errors.count(), 0)
        self.assertFalse([warning for warning in warnings if "TypeError" in warning])
        self.assertFalse(editor.property("dirty"))


class CompositionsTests(WindowTestCase):
    def setUp(self):
        simulate_playback(self)
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.create_window()
        self.window.show()
        self.open_section("compositions")
        self.editor = require_type(self.workspace.property("session").property("compositions"), Compositions)
        self.player = self.workspace.property("session").player
        self.errors = QSignalSpy(self.editor.failed)
        self.finish()
        self.assertTrue(self.editor.property("ready"))
        self.page = next(i for i in self.visual_items(self.workspace) if i.objectName() == "compositionsPage")
        self.stage = qml(require_type(self.page.findChild(QObject, "compositionCanvas"), QQuickItem))
        self.assertTrue(wait_until(self.stage.readyChanged, lambda: bool(self.stage.property("ready"))))

    def finish(self):
        self.assertTrue(wait_until(self.editor.busyChanged, lambda: not self.editor.property("busy")))
        self.assertEqual(self.errors.count(), 0, self.errors.at(0) if self.errors.count() else None)

    def test_render_and_send_keep_preset_and_active_projection_independent(self):
        self.editor.render("project", QUrl())
        self.finish()
        self.assertTrue(wait_until(self.player.trackChanged, lambda: self.player.property("isImage")))
        current = self.player.property("current")
        self.assertEqual(current["format"], "PNG")
        self.assertFalse(current["thumbnail"].isEmpty())
        self.assertTrue(
            wait_until(
                self.window.afterAnimating,
                lambda: any(
                    i.property("loaded") and i.property("source") == current["thumbnail"]
                    for i in self.visual_items(self.workspace)
                ),
            )
        )
        button = require_type(self.page.findChild(QObject, "projectComposition"), QObject)
        self.assertTrue(button.property("enabled"))
        qml(button).click()
        self.finish()
        self.assertTrue(
            wait_until(
                self.player.trackChanged, lambda: self.player.property("current")["key"] != current["key"]
            )
        )
        still = self.player.service.current
        self.editor.updateLayer({"text": "Edited"})
        self.assertIs(self.player.service.current, still)
        path = self.folder / "title.png"
        self.editor.render("png", QUrl.fromLocalFile(str(path)))
        self.finish()
        picture = QImage(str(path))
        self.assertEqual(picture.size(), QSize(self.editor.property("width"), self.editor.property("height")))
        self.assertNotEqual(
            picture.pixelColor(0, 0), picture.pixelColor(picture.width() // 2, picture.height() // 2)
        )
        self.editor.render("send", QUrl())
        self.finish()
        dialog = qml(require_type(self.window.findChild(QObject, "destinationDialog"), QObject))
        self.assertTrue(dialog.property("visible"))
        dialog.reject()
        self.assertTrue(self.editor.property("dirty"))
        self.assertIs(self.player.service.current, still)

    def test_hidden_canvas_rejects_capture_without_blocking_the_next_request(self):
        self.window.hide()
        self.editor.render("project", QUrl())
        self.assertEqual(self.errors.count(), 1)
        self.assertFalse(self.player.property("hasSession"))
        self.assertFalse(self.editor.property("busy"))
        self.window.show()
        self.editor.render("project", QUrl())
        self.assertTrue(wait_until(self.player.trackChanged, lambda: self.player.property("isImage")))
        self.assertEqual(self.errors.count(), 1)

    def test_preset_round_trip_does_not_overwrite_local_or_start_playback(self):
        self.editor.addText()
        key = self.editor.property("selection")
        self.editor.updateLayer({"text": "An operator note"})
        self.editor.setVisible(key, False)
        self.editor.save("Example")
        self.finish()
        original = self.editor.property("active")
        self.assertFalse(self.editor.property("dirty"))
        path = self.folder / "example.solincomposition"
        self.editor.exportModel(QUrl.fromLocalFile(str(path)))
        self.finish()
        self.open_section("meetings")
        self.workspace.property("session").open_files((str(path),))
        self.finish()
        self.assertTrue(self.stage.isVisible())
        self.assertNotEqual(self.editor.property("active"), original)
        self.assertFalse(any(layer.text == "An operator note" for layer in self.editor.state.document.layers))
        self.assertFalse(self.player.property("hasSession"))
        self.editor.choose(original)
        self.assertIsNotNone(self.editor.state.layer(key))

    def test_explicit_save_and_optional_discard_prompt(self):
        self.assertFalse(self.editor.property("confirm"))
        self.editor.addText()
        self.editor.blank()
        self.assertFalse(self.editor.state.document.layers)
        self.editor.setConfirm(True)
        self.finish()
        self.editor.addText()
        self.editor.choose("botanical")
        dialog = qml(require_type(self.page.findChild(QObject, "discardComposition"), QObject))
        self.assertTrue(dialog.property("visible"))
        dialog.reject()
        self.assertTrue(self.editor.property("dirty"))
        self.assertEqual(len(self.editor.state.document.layers), 1)
