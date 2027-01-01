"""Theme controls and file activation through a disposable workspace."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from PySide6.QtCore import QObject, QPointF, QSize, Qt, QUrl
from PySide6.QtGui import QImage
from PySide6.QtTest import QSignalSpy

from solin.core.media.managed_images import store_image
from solin.features.bible import epub
from solin.features.bible.epub_text import Verse
from solin.features.bible.projection.storage import PersonalTheme, ThemeRepository
from solin.features.bible.projection.themes import THEMES
from solin.features.bible.projection.transfer import export_theme
from solin.features.profiles.session import ProfileSession
from tests.support.playback import simulate_playback
from tests.support.qml import QQmlListReference, qml, require_type
from tests.support.signals import wait_until
from tests.support.window_case import ShellCase


class BibleThemeEditorTests(ShellCase):
    def setUp(self):
        simulate_playback(self)
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(epub, "installed", return_value=False))
        super().setUp()
        self.window.show()
        self.session = require_type(self.workspace.property("session"), ProfileSession)
        self.tab = qml(self.session.property("bibleProjection"))
        self.editor = qml(self.tab.editor)
        self.path = self.folder / "Forest.solinbibletheme"
        self.url = QUrl.fromLocalFile(str(self.path))

    def item(self, name):
        return next(i for i in self.visual_items(self.workspace) if i.objectName() == name)

    def open_editor(self):
        self.open_section("book")
        qml(QQmlListReference(self.item("bibleTabs"), "contentChildren").at(2)).click()
        self.assertTrue(
            wait_until(self.editor.changed, lambda: self.editor.ready and bool(self.editor.active))
        )

    def test_divider_accumulates_arrow_keys_before_the_next_preview(self):
        self.open_editor()
        handle = self.item("bibleEditorDivider")
        for placement, field, key, direction in (
            ("side", "split", Qt.Key.Key_Right, 1),
            ("end", "split", Qt.Key.Key_Right, -1),
            ("leading", "margin_y", Qt.Key.Key_Down, 1),
            ("footer", "margin_y", Qt.Key.Key_Down, -1),
        ):
            with self.subTest(placement=placement):
                self.editor.choose("night")
                self.editor.update("placement", placement)
                self.assertTrue(wait_until(self.editor.frameChanged, lambda: not self.editor.previewBusy))
                handle.forceActiveFocus()
                before = self.editor.spec[field]
                position = self.editor.dividerPosition
                self.key(key)
                self.key(key)
                self.assertAlmostEqual(self.editor.spec[field], before + direction * 0.02)
                self.assertTrue(wait_until(self.editor.frameChanged, lambda: not self.editor.previewBusy))
                self.assertAlmostEqual(self.editor.dividerPosition, position + 0.02)

    def test_mirrored_divider_steps_from_the_limit_and_accepts_an_absolute_drop(self):
        self.open_editor()
        self.editor.prepare("margin", (Verse(1, ("שלום",)),), "1:1", "1", QSize(1920, 1080), False)
        self.editor.choose("margin")
        self.editor.update("split", 0.20)
        self.assertTrue(wait_until(self.editor.frameChanged, lambda: not self.editor.previewBusy))
        self.assertAlmostEqual(self.editor.dividerPosition, 0.80)
        self.item("bibleEditorDivider").forceActiveFocus()
        self.key(Qt.Key.Key_Right)
        self.key(Qt.Key.Key_Left)
        self.assertAlmostEqual(self.editor.spec["split"], 0.21)
        self.editor.moveDivider(0.62)
        self.assertAlmostEqual(self.editor.spec["split"], 0.38)
        self.assertTrue(wait_until(self.editor.frameChanged, lambda: not self.editor.previewBusy))
        self.assertAlmostEqual(self.editor.dividerPosition, 0.62)

    def test_groups_disclose_only_their_controls_without_resetting_the_draft(self):
        self.open_editor()
        reference = self.item("bibleGroup_reference")
        verses = self.item("bibleGroup_verses")
        reference.forceActiveFocus()
        self.key(Qt.Key.Key_Return)
        self.assertTrue(self.expanded(reference))
        size = self.item("bibleEditor_title_size")
        self.assertTrue(size.isVisible())
        self.assertFalse(self.item("bibleEditor_size").isVisible())
        self.editor.update("title_size", 90)
        qml(verses).click()
        self.assertFalse(self.expanded(reference))
        self.assertFalse(size.isEnabled())
        self.assertTrue(wait_until(size.visibleChanged, lambda: not size.isVisible()))
        self.assertTrue(self.item("bibleEditor_size").isVisible())
        qml(reference).click()
        self.assertEqual(size.property("value"), 90)
        self.assertTrue(self.editor.dirty)

    def test_compact_editor_keeps_keyboard_focus_visible_when_reversing_a_fold(self):
        self.open_editor()
        self.resize_window(self.window, QSize(680, 530))
        pane = self.item("bibleEditorInspector")
        background = self.item("bibleGroup_background")
        image = self.item("bibleEditor_image")
        background.forceActiveFocus()
        self.key(Qt.Key.Key_Right)
        self.key(Qt.Key.Key_Left)
        self.key(Qt.Key.Key_Right)
        self.assertTrue(self.expanded(background))
        self.assertTrue(background.hasActiveFocus())

        def in_view():
            top = background.mapToItem(pane, QPointF()).y()
            bottom = image.mapToItem(pane, QPointF(0, image.height())).y()
            return image.isVisible() and 0 <= top < bottom <= pane.height()

        self.assertTrue(wait_until(self.window.afterAnimating, in_view))
        self.assertIs(self.key(Qt.Key.Key_Tab), image)
        self.assertFalse(self.editor.dirty)

    def test_external_open_loads_editor_without_changing_projection_or_starting_playback(self):
        before = self.tab.theme
        item = PersonalTheme(uuid4().hex, "Forest", THEMES["night"])
        export_theme(item, self.path, self.folder, Event())
        imported = QSignalSpy(self.editor.imported)
        self.session.open_files((str(self.path), str(self.path)))
        self.assertTrue(wait_until(self.editor.imported, lambda: bool(imported.count())))
        self.assertTrue(self.item("bibleThemeEditor").isVisible())
        self.assertEqual(self.editor.active, imported.at(0)[0])
        personal = [t for t in self.tab.themes if t["personal"]]
        self.assertEqual(len({t["label"] for t in personal}), 2)
        self.assertNotIn(item.key, {t["key"] for t in personal})
        self.assertEqual(self.tab.theme, before)
        self.assertFalse(self.session.player.property("hasSession"))

    def test_open_during_save_keeps_both_versions_when_names_collide(self):
        self.open_editor()
        item = PersonalTheme(uuid4().hex, "Forest", THEMES["night"])
        export_theme(item, self.path, self.folder, Event())
        self.editor.update("size", 123)
        self.editor.save("Forest")
        self.session.open_files((str(self.path),))
        self.assertTrue(wait_until(self.editor.imported, None))
        self.assertEqual(self.editor.spec["size"], item.design.size)
        saved = next(t for t in self.tab.themes if t["personal"] and t["label"] == item.name)
        self.editor.choose(saved["key"])
        self.assertEqual(self.editor.spec["size"], 123)

    def test_export_preserves_draft_and_import_asks_before_replacing_it(self):
        self.open_editor()
        active = self.editor.active
        self.editor.update("size", 135)
        self.editor.exportTheme(self.url)
        self.assertTrue(wait_until(self.editor.exported, None))
        self.assertTrue(self.editor.dirty)
        self.editor.update("size", 80)
        self.editor.importTheme(self.url)
        self.assertTrue(wait_until(self.editor.imported, None))
        panel = self.item("bibleThemeEditor")
        dialog = qml(require_type(panel.findChild(QObject, "bibleEditorDiscardDialog"), QObject))
        self.assertTrue(dialog.property("visible"))
        dialog.reject()
        self.assertEqual(self.editor.active, active)
        self.assertEqual(self.editor.spec["size"], 80)
        self.assertTrue(self.editor.dirty)
        copied = next(t for t in self.tab.themes if t["personal"])
        self.editor.choose(copied["key"])
        self.assertEqual(self.editor.spec["size"], 135)
        self.assertFalse(self.editor.dirty)

    def test_failed_export_preserves_draft_and_allows_retry(self):
        self.open_editor()
        self.editor.update("size", 77)
        self.editor.exportTheme(QUrl.fromLocalFile(str(self.folder)))
        self.assertTrue(wait_until(self.editor.changed, lambda: not self.editor.busy))
        self.assertEqual(self.editor.error, "export")
        self.editor.exportTheme(self.url)
        self.assertTrue(wait_until(self.editor.exported, None))
        self.assertTrue(self.editor.dirty)
        self.assertFalse(self.editor.error)

    def test_invalid_batch_rolls_back_new_artwork_and_allows_retry(self):
        self.open_editor()
        source = self.folder / "photo.png"
        picture = QImage(64, 36, QImage.Format.Format_RGB32)
        picture.fill(0xFF448822)
        self.assertTrue(picture.save(str(source)))
        image = store_image(source, self.folder, Event())
        item = PersonalTheme(uuid4().hex, "Forest", replace(THEMES["night"], image=image))
        export_theme(item, self.path, self.folder, Event())
        assets = ThemeRepository(self.session.storage.database, self.session.profile_id).assets
        self.editor.update("size", 77)
        broken = self.folder / "broken.SOLINBIBLETHEME"
        broken.write_bytes(b"not a theme")
        self.session.open_files((str(self.path), str(broken)))
        self.assertTrue(wait_until(self.editor.changed, lambda: not self.editor.busy))
        self.assertEqual(self.editor.error, "import")
        self.assertTrue(self.editor.dirty)
        self.assertFalse(any(t["personal"] for t in self.tab.themes))
        self.assertFalse((assets / image).exists())
        self.editor.importTheme(self.url)
        self.assertTrue(wait_until(self.editor.imported, None))
        self.assertTrue((assets / image).is_file())
        self.assertFalse(self.editor.error)
