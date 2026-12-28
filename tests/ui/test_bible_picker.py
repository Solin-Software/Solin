"""Bible audio and video selection using a private playlist and synthetic recordings."""

from unittest.mock import patch

from PySide6.QtCore import QObject, QPointF, QSize, Qt
from PySide6.QtQuick import QQuickItem

from solin.features.bible import catalog, epub
from solin.features.bible.domain import Book, Chapter, Marker
from solin.features.profiles.session import ProfileSession
from tests.support.playback import simulate_playback
from tests.support.qml import qml, require_type
from tests.support.signals import wait_until
from tests.support.window_case import ShellCase


def chapter(number: int, verses: tuple[int, ...]) -> Chapter:
    markers = tuple(Marker(v, i * 1000, (i + 1) * 1000) for i, v in enumerate(verses))
    return Chapter(43, number, "John", f"https://example.jw.org/{number}.mp3", "", 180000, markers)


class BiblePickerTests(ShellCase):
    def setUp(self):
        simulate_playback(self)
        self.books = self.enterContext(patch.object(catalog, "books", return_value=(Book(43, "John"),)))
        chapters = (chapter(3, tuple(range(1, 177))), chapter(5, (1, 3, 4)), chapter(7, ()))
        self.chapters = self.enterContext(patch.object(catalog, "chapters", return_value=chapters))
        self.available = self.enterContext(patch.object(catalog, "epub_available", return_value=False))
        super().setUp()
        session = require_type(self.workspace.property("session"), ProfileSession)
        self.picker = qml(session.property("biblePicker"))
        self.projection = qml(session.property("bibleProjection"))
        self.ingest = qml(session.property("ingest"))
        playlists = qml(session.property("playlists"))
        playlists.create("Readings", ())
        self.assertTrue(wait_until(playlists.opened, lambda: playlists.current is not None))
        self.tree = playlists.current
        self.assertTrue(wait_until(self.tree.stateChanged, lambda: self.tree.ready))

    def settle(self):
        self.assertTrue(wait_until(self.picker.tasks.idle, lambda: not self.picker.tasks.running))
        self.app.processEvents()
        self.engine.incubationController().incubateFor(1000)
        for item in self.visual_items(self.window.contentItem()):
            item.ensurePolished()

    def item(self, name: str) -> QQuickItem:
        return next(i for i in self.visual_items(self.window.contentItem()) if i.objectName() == name)

    def open(self, *, video: bool = False):
        if video:
            self.ingest.bibleVideo(self.tree)
        else:
            self.ingest.bible(self.tree)
        dialog = qml(require_type(self.window.findChild(QObject, "biblePicker"), QObject))
        self.assertTrue(wait_until(dialog.opened, lambda: dialog.property("opened")))
        self.settle()
        self.grid = self.item("bibleGrid")
        self.add = self.item("addBibleVideo" if video else "addBibleAudio")

    def choose_book(self):
        self.assertFalse(self.add.isEnabled())
        self.assertTrue(self.grid.hasActiveFocus())
        self.key(Qt.Key.Key_Return)
        self.settle()
        self.assertEqual((self.picker.book, self.picker.chapter), (43, 0))

    def choose_chapter(self, *, video: bool = False):
        self.open(video=video)
        self.choose_book()
        self.key(Qt.Key.Key_Space)
        self.settle()
        self.assertEqual(self.picker.chapter, 3)
        self.assertFalse(self.picker.selected)
        self.assertFalse(self.add.isEnabled())

    def video_chapter(self, markers: tuple[int, ...], count: int, *, installed: bool = True):
        self.chapters.return_value = (chapter(3, markers),)
        text = {v: f"Verse {v}" for v in range(1, count + 1)}
        self.enterContext(patch.object(epub, "installed", return_value=installed))
        self.enterContext(patch.object(epub, "read_chapter", return_value=text))
        self.choose_chapter(video=True)

    def test_video_theme_is_local_and_resets_to_appearance_when_reopened(self):
        self.resize_window(self.window, QSize(680, 530))
        self.projection.setTheme("night")
        self.open(video=True)
        theme = self.item("bibleVideoTheme")
        self.assertTrue(theme.isVisible())
        self.assertEqual(theme.property("currentValue"), "night")
        theme.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Up if theme.property("currentIndex") else Qt.Key.Key_Down)
        self.assertNotEqual(theme.property("currentValue"), "night")
        self.assertEqual(theme.property("currentValue"), self.picker.theme)
        self.assertEqual(self.projection.theme, "night")
        self.key(Qt.Key.Key_Escape)
        self.assertTrue(wait_until(self.picker.changed, lambda: not self.picker.books))
        self.open()
        self.assertFalse(theme.isVisible())
        self.key(Qt.Key.Key_Escape)
        self.assertTrue(wait_until(self.picker.changed, lambda: not self.picker.books))
        self.open(video=True)
        self.assertEqual(theme.property("currentValue"), "night")

    def test_video_requires_text_before_selecting_even_with_exact_markers(self):
        self.available.return_value = True
        self.enterContext(patch.object(epub, "install", side_effect=[OSError(), None]))
        self.video_chapter((1, 2, 3), 3, installed=False)
        toggle = self.item("selectAllVerses")
        download = self.item("downloadBibleText")
        for state in ("available", "error"):
            self.assertEqual(self.picker.epubState, state)
            self.assertEqual(self.grid.property("count"), 3)
            tile = next(i for i in self.visual_items(self.grid) if i.property("number") == 1)
            self.assertTrue(tile.isVisible())
            self.assertFalse(tile.isEnabled())
            self.assertFalse(toggle.isEnabled())
            self.assertTrue(self.item("bibleNotice").property("text"))
            self.key(Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
            self.assertFalse(self.picker.selected)
            self.assertFalse(self.add.isEnabled())
            self.assertTrue(download.hasActiveFocus())
            self.key(Qt.Key.Key_Space)
            self.settle()
        self.assertTrue(toggle.isEnabled())
        self.assertTrue(self.grid.hasActiveFocus())
        self.key(Qt.Key.Key_Return)
        self.assertEqual(self.picker.selected, [1])
        self.assertTrue(self.add.isEnabled())

    def test_video_add_can_be_cancelled_after_releasing_the_picker(self):
        request = self.enterContext(patch.object(self.ingest.downloads, "request"))
        self.video_chapter((1, 2), 2)
        self.key(Qt.Key.Key_Return)
        self.add.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        self.assertTrue(wait_until(self.picker.changed, lambda: not self.picker.books))
        request.assert_called_once()
        progress = qml(require_type(self.window.findChild(QObject, "ingestProgress"), QObject))
        self.assertTrue(wait_until(progress.opened, lambda: progress.property("opened")))
        self.key(Qt.Key.Key_Escape)
        self.assertTrue(wait_until(self.ingest.changed, lambda: not self.ingest.busy))
        self.assertFalse(self.tree.tree.nodes)

    def test_video_skips_disabled_verses_for_pointer_keyboard_ranges_and_select_all(self):
        self.video_chapter((1, 3, 4, 6, 7, 8, 8), 8)
        toggle = self.item("selectAllVerses")
        self.assertEqual(self.grid.property("count"), 8)
        self.assertEqual(self.grid.property("currentItem").property("number"), 3)
        blocked = next(i for i in self.visual_items(self.grid) if i.property("number") == 4)
        self.assertFalse(blocked.isEnabled())
        self.click(blocked.mapToScene(blocked.boundingRect().center()).toPoint())
        self.assertFalse(self.add.isEnabled())
        self.grid.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        for key, verse in (
            (Qt.Key.Key_End, 7),
            (Qt.Key.Key_Home, 3),
            (Qt.Key.Key_Right, 6),
            (Qt.Key.Key_Left, 3),
        ):
            self.key(key)
            self.assertEqual(self.grid.property("currentItem").property("number"), verse)
        self.key(Qt.Key.Key_Return)
        self.key(Qt.Key.Key_Right)
        self.key(Qt.Key.Key_Space)
        self.assertEqual(self.picker.selected, [3, 6])
        self.assertTrue(self.add.isEnabled())
        self.key(Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.picker.selected, [3, 6, 7])
        self.assertEqual(toggle.property("checkState"), Qt.CheckState.Checked)
        self.assertTrue(self.item("bibleNotice").property("text"))
        qml(toggle).click()
        self.assertFalse(self.add.isEnabled())
        qml(toggle).click()
        self.assertEqual(self.picker.selected, [3, 6, 7])

    def test_video_vertical_navigation_skips_unavailable_rows_in_the_same_column(self):
        self.resize_window(self.window, QSize(680, 530))
        self.video_chapter((1, 2, *range(22, 61)), 60)
        column = self.grid.property("currentItem").x()
        self.key(Qt.Key.Key_Down)
        target = self.grid.property("currentItem")
        self.assertGreaterEqual(target.property("number"), 22)
        self.assertEqual(target.x(), column)
        self.key(Qt.Key.Key_Up)
        self.assertEqual(self.grid.property("currentItem").property("number"), 1)

    def test_video_never_offers_whole_chapter_without_markers(self):
        self.video_chapter((), 3)
        self.assertTrue(self.picker.videoReady)
        self.assertTrue(self.item("bibleChapter").hasActiveFocus())
        self.assertFalse(self.item("selectAllVerses").isEnabled())
        self.assertTrue(self.item("bibleNotice").property("text"))
        self.key(Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        self.assertFalse(self.add.isEnabled())
        self.assertFalse(self.picker.whole)
        self.key(Qt.Key.Key_Escape)
        self.assertTrue(wait_until(self.picker.changed, lambda: not self.picker.books))
        self.choose_chapter()
        self.assertTrue(self.item("selectAllVerses").hasActiveFocus())
        self.key(Qt.Key.Key_Space)
        self.assertTrue(self.add.isEnabled())

    def test_range_labels_are_centered_with_their_controls(self):
        self.choose_chapter()
        for verse in (16, 18, 20, 22):
            self.picker.selectVerse(verse)
        self.settle()
        ranges = self.item("bibleRanges")
        label = self.item("bibleRange")
        center = label.mapToScene(label.boundingRect().center()).y()
        self.assertAlmostEqual(center, ranges.mapToScene(ranges.boundingRect().center()).y(), delta=1)

    def test_clicking_the_same_verse_twice_starts_a_separate_selection(self):
        self.choose_chapter()
        for verse in (1, 1, 4):
            self.grid.setProperty("currentIndex", verse - 1)
            self.settle()
            tile = self.grid.property("currentItem")
            self.click(tile.mapToScene(tile.boundingRect().center()).toPoint())
        self.settle()
        self.assertEqual(self.picker.selected, [1, 4])
        self.assertEqual(len(self.picker.nodes(self.picker.selectionKey)), 2)
        qml(self.item("clearBibleSelection")).click()
        self.assertFalse(self.add.isEnabled())
        self.assertTrue(self.grid.hasActiveFocus())

    def test_select_all_and_clear_are_explicit_and_keep_the_chapter_untrimmed(self):
        self.choose_chapter()
        toggle = self.item("selectAllVerses")
        self.key(Qt.Key.Key_Return)
        self.assertEqual(toggle.property("checkState"), Qt.CheckState.PartiallyChecked)
        qml(toggle).click()
        self.assertEqual(toggle.property("checkState"), Qt.CheckState.Checked)
        self.assertEqual(self.picker.selected, self.picker.verses)
        (node,) = self.picker.nodes(self.picker.selectionKey)
        self.assertFalse(node.details.trimmed)
        qml(toggle).click()
        self.assertFalse(self.add.isEnabled())
        self.grid.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        self.assertTrue(self.picker.whole)
        self.assertTrue(self.add.isEnabled())

    def test_keyboard_adds_two_ranges_before_releasing_the_selection(self):
        self.choose_chapter()
        for _ in range(15):
            self.key(Qt.Key.Key_Right)
        for verse in (16, 18, 20, 22):
            if verse != 16:
                self.key(Qt.Key.Key_Right)
                self.key(Qt.Key.Key_Right)
            self.key(Qt.Key.Key_Return)
            self.assertEqual(self.grid.property("currentItem").property("number"), verse)
        self.assertEqual(self.picker.selected, [16, 17, 18, 20, 21, 22])
        self.add.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        self.assertTrue(
            wait_until(self.tree.stateChanged, lambda: bool(self.tree.tree.nodes) and self.tree.ready)
        )
        self.assertTrue(wait_until(self.picker.changed, lambda: not self.picker.books))
        first, second = self.tree.tree.nodes
        self.assertEqual(first.details.requested_verses, ((16, 18),))
        self.assertEqual(second.details.requested_verses, ((20, 22),))

    def test_singletons_removal_clear_and_escape(self):
        self.choose_chapter()
        self.key(Qt.Key.Key_Return)
        self.settle()
        self.assertTrue(self.add.isEnabled())
        self.key(Qt.Key.Key_Return)
        self.assertEqual(self.picker.selected, [1])
        self.key(Qt.Key.Key_Right)
        self.key(Qt.Key.Key_Right)
        self.key(Qt.Key.Key_Space)
        self.settle()
        self.assertEqual(self.picker.selected, [1, 3])
        self.item("bibleRanges").forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Home)
        self.key(Qt.Key.Key_Return)
        self.assertEqual(self.picker.selected, [3])
        self.key(Qt.Key.Key_Return)
        self.assertFalse(self.add.isEnabled())
        self.assertTrue(self.grid.hasActiveFocus())
        self.key(Qt.Key.Key_Escape)
        self.assertTrue(wait_until(self.picker.changed, lambda: not self.picker.books))
        self.assertFalse(self.ingest.busy)
        self.assertFalse(self.tree.tree.nodes)
        self.open()
        self.assertFalse(self.picker.chapter)
        self.assertFalse(self.add.isEnabled())

    def test_back_and_expanded_coverage_on_a_small_window(self):
        self.resize_window(self.window, QSize(680, 530))
        self.open()
        self.choose_book()
        self.key(Qt.Key.Key_Right)
        self.key(Qt.Key.Key_Return)
        self.settle()
        self.assertEqual(self.picker.chapter, 5)
        tile = self.grid.property("currentItem")
        self.click(tile.mapToScene(tile.boundingRect().center()).toPoint())
        self.settle()
        self.assertEqual(self.picker.selected, [1])
        self.assertEqual(self.picker.extra, [2])
        self.assertIn(self.picker.coverage, self.item("bibleNotice").property("text"))
        self.assertIn(self.picker.coverage, self.add.property("text"))
        for expected in ((43, 0), (0, 0)):
            qml(self.item("bibleBack")).click()
            self.settle()
            self.assertEqual((self.picker.book, self.picker.chapter), expected)
            self.assertTrue(self.grid.hasActiveFocus())
            self.assertFalse(self.add.isEnabled())

    def test_whole_chapter_without_markers_can_still_display_text(self):
        self.enterContext(patch.object(epub, "installed", return_value=True))
        self.enterContext(patch.object(epub, "read_chapter", return_value={1: "A <b>plain</b> line"}))
        self.open()
        self.choose_book()
        self.key(Qt.Key.Key_End)
        self.key(Qt.Key.Key_Return)
        self.settle()
        self.assertEqual(self.picker.chapter, 7)
        self.assertFalse(self.grid.property("count"))
        self.assertFalse(self.add.isEnabled())
        self.assertTrue(self.item("selectAllVerses").hasActiveFocus())
        self.assertTrue(self.item("biblePreview").isVisible())
        self.assertIn("<b>plain</b>", self.item("biblePreview").property("text"))
        self.key(Qt.Key.Key_Space)
        self.assertTrue(self.add.isEnabled())
        self.assertTrue(self.picker.whole)

    def test_download_retry_preserves_selection_and_grid_position(self):
        self.available.return_value = True
        self.enterContext(patch.object(epub, "install", side_effect=[OSError(), None]))
        text = {v: f"Verse {v}" for v in range(1, 177)}
        self.enterContext(patch.object(epub, "read_chapter", return_value=text))
        self.choose_chapter()
        self.key(Qt.Key.Key_End)
        self.key(Qt.Key.Key_Return)
        self.settle()
        position = self.grid.property("currentIndex")
        for state in ("error", "ready"):
            qml(self.item("downloadBibleText")).click()
            self.settle()
            self.assertEqual(self.picker.epubState, state)
            self.assertTrue(self.add.isEnabled())
            self.assertEqual(self.picker.selected, [176])
            self.assertEqual(self.grid.property("currentIndex"), position)
        self.assertIn(text[176], self.item("biblePreview").property("text"))

    def test_long_coverage_does_not_displace_the_footer(self):
        self.resize_window(self.window, QSize(680, 530))
        self.choose_chapter()
        before = self.add.mapToScene(QPointF()), self.add.size()
        for verse in range(1, 90, 2):
            self.picker.selectVerse(verse)
            self.picker.selectVerse(verse)
        self.settle()
        self.assertIn(self.picker.coverage, self.add.property("text"))
        self.assertEqual((self.add.mapToScene(QPointF()), self.add.size()), before)

    def test_chapter_search_uses_the_displayed_number_and_restores_grid_focus(self):
        self.choose_chapter()
        self.item("bibleChapter").forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_5)
        self.settle()
        self.key(Qt.Key.Key_Return)
        self.settle()
        self.assertEqual(self.picker.chapter, 5)
        self.assertTrue(self.grid.hasActiveFocus())

    def test_catalog_error_can_be_retried_without_reopening(self):
        self.books.side_effect = OSError("offline")
        self.open()
        retry = self.item("retryBible")
        self.assertTrue(retry.isVisible())
        self.books.side_effect = None
        qml(retry).click()
        self.settle()
        self.assertFalse(retry.isVisible())
        self.choose_book()
