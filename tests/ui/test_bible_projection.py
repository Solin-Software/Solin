"""Exercise the offline projection tab through the actual profile and player boundaries."""

from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from PySide6.QtCore import QObject, QSize, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QImage
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QSignalSpy

from solin.features.bible import catalog, epub
from solin.features.bible.epub_text import Verse
from solin.features.bible.projection import preview
from solin.features.profiles.model import BIBLE_DEFAULT_THEME
from solin.features.profiles.repository import ProfileRepository
from solin.features.profiles.session import ProfileSession
from tests.support.playback import Transport, simulate_playback
from tests.support.qml import QQmlListReference, qml, require_type
from tests.support.signals import wait_until
from tests.support.window_case import ShellCase


class CatalogProbe(QObject):
    requested = Signal()


class BibleProjectionTests(ShellCase):
    def setUp(self):
        simulate_playback(self)
        self.installed = self.enterContext(patch.object(epub, "installed", return_value=True))
        self.availability = self.enterContext(patch.object(catalog, "epub_available", return_value=True))
        self.audio = self.enterContext(patch.object(catalog, "books"))
        self.books = self.enterContext(
            patch.object(
                epub,
                "books",
                return_value=(
                    epub.TextBook(43, "John", (3, 4)),
                    epub.TextBook(65, "Jude", (1,)),
                ),
            )
        )
        self.chapter = (
            Verse(1, ("The first line.", "Another line.")),
            Verse(2, (), "—"),
            Verse(3, ("The third verse.",)),
            Verse(4, ("The last verse.",)),
        )
        self.read = self.enterContext(patch.object(epub, "read_verses", return_value=self.chapter))
        super().setUp()
        self.session = require_type(self.workspace.property("session"), ProfileSession)
        self.tab = qml(self.session.property("bibleProjection"))

    def item(self, name: str) -> QQuickItem:
        return next(i for i in self.visual_items(self.window.contentItem()) if i.objectName() == name)

    def settle(self):
        self.assertTrue(wait_until(self.tab.tasks.idle, lambda: not self.tab.tasks.running))
        self.app.processEvents()
        self.engine.incubationController().incubateFor(1000)
        for item in self.visual_items(self.workspace):
            item.ensurePolished()

    def open(self):
        self.open_section("book")
        self.assertTrue(wait_until(self.tab.changed, lambda: self.tab.textState == "ready"))
        self.settle()

    def prepare(self):
        self.open()
        self.tab.selectBook(43)
        self.tab.selectChapter(3)
        self.settle()
        self.tab.setSeparate(True)
        self.tab.selectAll()
        self.settle()
        self.assertEqual(self.tab.pageCount, 3)
        qml(self.item("bibleNext")).click()
        self.settle()
        self.assertEqual(self.tab.page, 2)
        self.assertFalse(self.tab.preview.isEmpty())

    def test_editor_isolates_draft_and_quick_settings_from_submitted_pages(self):
        self.prepare()
        tabs = self.item("bibleTabs")
        editor = qml(self.tab.editor)
        original = self.tab.theme
        previous = self.tab.frames.image
        editor_tab = qml(QQmlListReference(tabs, "contentChildren").at(2))
        editor_tab.click()
        self.settle()
        self.assertTrue(wait_until(editor.frameChanged, lambda: editor.ready and not editor.previewBusy))
        self.assertTrue(self.item("bibleEditorPreview").isVisible())
        self.assertFalse(editor.preview.isEmpty())
        self.assertFalse(self.item("projectBible").isVisible())
        self.assertEqual(editor.active, original)
        self.assertEqual((editor.page, editor.pageCount), (2, 3))
        qml(self.item("bibleEditorNext")).click()
        self.assertTrue(wait_until(editor.frameChanged, lambda: editor.page == 3))
        self.assertEqual(self.tab.page, 2)
        editor.choose("margin")
        self.assertTrue(wait_until(editor.frameChanged, lambda: not editor.previewBusy))
        handle = self.item("bibleEditorDivider")
        handle.forceActiveFocus()
        before = editor.dividerPosition
        self.key(Qt.Key.Key_Right)
        self.assertTrue(wait_until(editor.frameChanged, lambda: editor.dividerPosition > before))
        self.assertEqual(editor.page, 3)
        self.assertIn("bibleTheme", self.session.interruptionReasons())
        tabs.setProperty("currentIndex", 0)
        self.settle()
        self.assertTrue(editor.dirty)
        self.assertEqual(self.tab.frames.image, previous)
        editor_tab.click()
        self.settle()
        qml(self.item("bibleEditorSave")).click()
        panel = self.item("bibleThemeEditor")
        dialog = qml(require_type(panel.findChild(QObject, "bibleEditorNameDialog"), QObject))
        self.assertTrue(dialog.property("visible"))
        field = require_type(panel.findChild(QObject, "bibleEditorName"), QObject)
        field.setProperty("text", "Ocean")
        dialog.accept()
        self.assertTrue(wait_until(editor.changed, lambda: not editor.busy and not editor.dirty))
        key = editor.active
        self.assertNotEqual(original, key)
        self.assertEqual(self.tab.theme, original)
        self.assertTrue(any(t["key"] == key and t["personal"] for t in self.tab.themes))
        tabs.setProperty("currentIndex", 1)
        self.settle()
        self.tab.setTheme(key)
        self.tab.setScale(115)
        self.tab.setReference("visible")
        self.settle()
        self.assertEqual(self.item("bibleReference").property("currentValue"), "visible")
        self.assertEqual(self.tab.page, 2)
        sent = QSignalSpy(self.tab.projectRequested)
        self.tab.project()
        self.assertEqual(sent.count(), 1)
        pages = sent.at(0)[0]
        last = pages.render(pages.count - 1)
        editor.update("background", "#408080")
        editor.save("")
        self.assertTrue(wait_until(editor.changed, lambda: not editor.busy))
        self.settle()
        self.assertEqual((self.tab.scale, self.tab.reference), (115, "visible"))
        self.assertNotEqual(self.tab.frames.document.render(pages.count - 1), last)
        qml(self.item("resetBibleStyle")).click()
        self.assertEqual((self.tab.scale, self.tab.reference), (100, "selection"))
        editor.remove()
        self.assertTrue(wait_until(editor.changed, lambda: not editor.busy))
        self.assertNotEqual(self.tab.theme, key)
        self.assertEqual(pages.render(pages.count - 1), last)

    def test_rename_during_active_theme_deletion_restores_and_saves_the_preview(self):
        self.prepare()
        editor = qml(self.tab.editor)
        editor.open()
        self.assertTrue(wait_until(editor.changed, lambda: editor.ready))
        editor.save("Ocean")
        self.assertTrue(wait_until(editor.changed, lambda: not editor.busy))
        key = editor.active
        self.tab.setTheme(key)
        self.tab.setScale(115)
        self.settle()
        self.assertEqual(self.tab.theme, key)
        profile = self.session.profile_id
        # Start the profile command before the GUI receives the deletion result.
        editor.remove()
        self.profiles.rename(profile, "North")
        self.assertTrue(self.session.settings.frozen)
        self.wait_for_profiles()
        self.assertEqual(self.tab.theme, BIBLE_DEFAULT_THEME)
        self.settle()
        self.assertFalse(self.tab.preview.isEmpty())
        with closing(ProfileRepository(self.database)) as store:

            def saved():
                data = store.load(profile)
                return data.options.bible_theme == BIBLE_DEFAULT_THEME and all(
                    font.theme != key for font in data.bible_fonts
                )

            self.assertTrue(wait_until(self.session.storage.completed, saved))

    def test_theme_image_import_and_save_failures_keep_the_previous_draft(self):
        self.open()
        editor = qml(self.tab.editor)
        editor.open()
        self.assertTrue(wait_until(editor.frameChanged, lambda: editor.ready and not editor.previewBusy))
        source = Path(self.enterContext(TemporaryDirectory())) / "photo.png"
        image = QImage(90, 60, QImage.Format.Format_RGB32)
        image.fill(QColor("#448822"))
        self.assertTrue(image.save(str(source)))
        editor.loadImage(QUrl.fromLocalFile(str(source)))
        self.assertTrue(wait_until(editor.frameChanged, lambda: not editor.busy and not editor.previewBusy))
        saved = editor.spec["image"]
        self.assertTrue(saved)
        source.unlink()
        editor.loadImage(QUrl.fromLocalFile(str(source)))
        self.assertTrue(wait_until(editor.changed, lambda: not editor.busy))
        self.assertEqual(editor.error, "image")
        self.assertEqual(saved, editor.spec["image"])
        with patch("solin.features.bible.projection.storage.ThemeRepository.save", side_effect=OSError()):
            editor.save("Photo")
            self.assertTrue(wait_until(editor.changed, lambda: not editor.busy))
            self.assertEqual(editor.error, "save")
            self.assertTrue(editor.dirty)
            self.assertFalse(any(t["personal"] for t in self.tab.themes))
        editor.save("Photo")
        self.assertTrue(wait_until(editor.changed, lambda: not editor.busy))
        self.assertFalse(editor.dirty)
        editor.rename("Renamed")
        self.assertTrue(wait_until(editor.changed, lambda: not editor.busy))
        self.assertEqual(editor.name, "Renamed")
        editor.save("renamed")
        self.assertEqual(editor.error, "duplicate")
        self.tab.setTheme(editor.active)
        self.tab.selectBook(43)
        self.tab.selectChapter(3)
        self.settle()
        self.tab.selectAll()
        self.settle()
        self.assertEqual(self.tab.frames.image.pixelColor(0, 0), QColor("#448822"))

    def test_keyboard_selection_uses_installed_text_and_skips_editorial_markers(self):
        self.open()
        grid = self.item("bibleTextGrid")
        grid.forceActiveFocus()
        for _ in range(2):
            self.key(Qt.Key.Key_Return)
            self.settle()
        self.assertEqual((self.tab.book, self.tab.chapter), (43, 3))
        self.assertEqual(self.tab.verses, [1, 3, 4])
        self.assertFalse(self.item("projectBible").isEnabled())
        self.key(Qt.Key.Key_Space)
        self.settle()
        self.assertEqual(self.tab.selected, [1])
        self.tab.selectVerse(3)
        self.settle()
        self.assertEqual(self.tab.selected, [1, 3])
        self.assertTrue(self.item("addBible").isEnabled())
        qml(self.item("bibleTextClear")).click()
        self.assertFalse(self.tab.ready)
        self.assertTrue(self.tab.preview.isEmpty())
        self.audio.assert_not_called()
        self.availability.assert_not_called()

    def test_project_starts_on_preview_and_owns_the_whole_sequence_after_leaving(self):
        self.prepare()
        self.tab.setPage(3)
        self.settle()
        third = self.tab.frames.image
        self.tab.setPage(2)
        self.settle()
        second = self.tab.frames.image
        self.assertNotEqual(second, third)
        player = self.session.player
        engine = require_type(player.engine, Transport)
        frames = QSignalSpy(engine.frameSubmitted)
        qml(self.item("projectBible")).click()
        self.tab.setTheme("night")
        self.tab.clearSelection()
        self.open_section("playlists")
        self.assertTrue(wait_until(engine.frameSubmitted, lambda: frames.count() > 0))
        self.assertEqual((player.count, player.index), (3, 1))
        self.assertEqual(frames.at(0)[1], second)
        player.skip(1)
        self.assertTrue(wait_until(engine.frameSubmitted, lambda: frames.count() > 1))
        self.assertEqual(frames.at(1)[1], third)
        player.stop()

    def test_add_offers_one_destination_and_freezes_the_chosen_scope(self):
        self.prepare()
        offers = QSignalSpy(self.tab.imagesOffered)
        destinations = QSignalSpy(qml(self.session.property("ingest")).chooseDestination)
        qml(self.item("addBible")).click()
        self.assertEqual(destinations.count(), 1)
        self.tab.clearSelection()
        self.assertEqual(offers.at(0)[0].count, 3)

    def test_current_page_action_offers_only_the_visible_image(self):
        self.prepare()
        offers = QSignalSpy(self.tab.imagesOffered)
        image = self.tab.frames.image
        qml(self.item("bibleAddOptions")).click()
        self.app.processEvents()
        qml(self.item("addBibleCurrent")).click()
        self.assertEqual(offers.count(), 1)
        page = offers.at(0)[0]
        self.assertEqual(page.count, 1)
        self.assertEqual(page.render(0), image)

    def test_partial_personal_gallery_keeps_the_builtin_tile_size(self):
        self.open()
        editor = qml(self.tab.editor)
        editor.open()
        self.assertTrue(wait_until(editor.frameChanged, lambda: editor.ready and not editor.previewBusy))
        self.item("bibleTabs").setProperty("currentIndex", 1)
        names = ("Ocean", "A personal theme with a long name")
        for count, name in enumerate(names, start=1):
            editor.save(name)
            self.assertTrue(wait_until(editor.changed, lambda: not editor.busy))
            for size in (QSize(680, 530), QSize(1240, 790)):
                with self.subTest(count=count, size=size):
                    self.resize_window(self.window, size)
                    self.settle()
                    tiles = [
                        item
                        for item in self.visual_items(self.workspace)
                        if item.objectName() == "bibleTheme" and item.isVisible()
                    ]
                    builtin = next(tile for tile in tiles if tile.property("selected"))
                    personal = [tile for tile in tiles if tile.property("text") in names]
                    self.assertEqual(len(personal), count)
                    self.assertGreater(builtin.width(), 0)
                    for tile in personal:
                        self.assertAlmostEqual(tile.width(), builtin.width(), delta=1)
                        self.assertAlmostEqual(tile.height(), builtin.height(), delta=1)

    def test_appearance_reflows_around_the_current_verse_and_preserves_preview_bounds(self):
        self.prepare()
        tabs = self.item("bibleTabs")
        for size in (QSize(680, 530), QSize(1240, 790)):
            self.window.resize(size)
            self.settle()
            image = self.item("biblePagePreview")
            bounds = image.mapRectToScene(image.boundingRect())
            self.assertGreater(bounds.width(), 100)
            tabs.setProperty("currentIndex", 1)
            self.settle()
            self.assertTrue(self.item("bibleFont").isVisible())
            self.assertEqual(bounds, image.mapRectToScene(image.boundingRect()))
            tabs.setProperty("currentIndex", 0)
        self.assertTrue(all(not theme["preview"].isEmpty() for theme in self.tab.themes))
        initial_theme = self.tab.theme
        self.tab.setScale(115)
        self.tab.setTheme("margin")
        self.tab.setScale(85)
        self.tab.setTheme(initial_theme)
        self.settle()
        self.assertEqual((self.tab.page, self.tab.scale), (2, 115))
        self.tab.setSeparate(False)
        self.settle()
        self.assertTrue(self.tab.ready)
        self.assertLess(self.tab.pageCount, len(self.tab.verses))

    def test_style_change_during_a_new_selection_cannot_restore_the_previous_page(self):
        self.prepare()
        self.tab.selectVerse(4)
        self.assertFalse(self.tab.ready)
        self.tab.setTheme("blue")
        self.settle()
        self.assertEqual(self.tab.selected, [1, 3])
        self.assertEqual((self.tab.page, self.tab.pageCount), (1, 2))

    def test_download_retry_and_repeated_requests_share_one_installation(self):
        self.installed.return_value = False
        self.availability.side_effect = [OSError(), True]
        self.open_section("book")
        self.assertTrue(wait_until(self.tab.changed, lambda: self.tab.textState == "network"))
        self.tab.refresh()
        self.assertTrue(wait_until(self.tab.changed, lambda: self.tab.textState == "available"))
        with patch.object(epub, "install", side_effect=[ValueError(), None]) as install:
            self.tab.downloadText()
            self.tab.downloadText()
            self.assertTrue(wait_until(self.tab.changed, lambda: self.tab.textState == "error"))
            self.tab.downloadText()
            self.assertTrue(wait_until(self.tab.changed, lambda: self.tab.textState == "ready"))
            self.assertEqual(install.call_count, 2)

    def test_language_change_discards_a_late_catalog(self):
        probe, release = CatalogProbe(self.tab), Event()
        first = QSignalSpy(probe.requested)
        self.session.settings.setMediaLanguage("E")

        def load(_root, language):
            if language == "E":
                probe.requested.emit()
                release.wait(5)
            return (epub.TextBook(1, language, (1,)),)

        self.books.side_effect = load
        try:
            self.open_section("book")
            self.assertTrue(wait_until(probe.requested, lambda: first.count() == 1))
            self.session.settings.setMediaLanguage("T")
            self.assertTrue(wait_until(self.tab.changed, lambda: self.tab.textState == "ready"))
        finally:
            release.set()
        self.settle()
        self.assertEqual(self.tab.books[0]["title"], "T")

    def test_read_and_render_failures_disable_actions_until_retry(self):
        self.open()
        self.read.side_effect = [ValueError(), self.chapter]
        self.tab.selectBook(43)
        self.tab.selectChapter(3)
        self.settle()
        self.assertEqual(self.tab.error, "chapter")
        self.tab.refresh()
        self.settle()
        with patch.object(preview, "paginate", side_effect=ValueError()):
            self.tab.selectAll()
            self.settle()
        self.assertEqual(self.tab.error, "render")
        self.assertFalse(self.item("projectBible").isEnabled())
        self.tab.refresh()
        self.settle()
        self.assertTrue(self.tab.ready)
