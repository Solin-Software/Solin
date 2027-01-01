"""Bible selection, async lifetimes and the boundary to ordinary audio items."""

import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from threading import Event, get_ident
from unittest.mock import patch
from uuid import uuid4

from PySide6.QtCore import QObject
from PySide6.QtGui import QGuiApplication

from solin.core.jw import publication_links
from solin.features.bible import catalog, epub
from solin.features.bible.presenter import BiblePicker
from solin.features.bible.projection.library import ThemeLibrary
from solin.features.bible.projection.storage import PersonalTheme, ThemeRepository
from solin.features.bible.projection.themes import THEMES
from solin.features.bible.service import BibleLibrary
from solin.features.profiles.model import Options, ProfileData
from solin.features.profiles.preferences import Preferences
from solin.features.profiles.repository import ProfileRepository
from tests.support.bible import catalog_reply
from tests.support.qml import qml
from tests.support.qt import owned
from tests.support.signals import wait_until
from tests.support.storage import create_database


class BibleSelectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        database = create_database(Path(self.enterContext(tempfile.TemporaryDirectory())))
        self.requests = []
        self.gui = get_ident()

        def read(params):
            self.assertNotEqual(get_ident(), self.gui)
            self.requests.append((params["langwritten"], params["booknum"]))
            return catalog_reply(params)

        self.fetch = self.enterContext(patch.object(publication_links, "catalog", side_effect=read))
        self.enterContext(patch.object(catalog, "epub_available", return_value=True))
        self.installed = self.enterContext(patch.object(epub, "installed", return_value=False))
        self.install = self.enterContext(patch.object(epub, "install"))
        self.text = self.enterContext(patch.object(epub, "read_chapter", return_value={1: "One", 2: "Two"}))
        root = owned(self, QObject())
        self.settings = Preferences(ProfileData(Options(language="en_US", media_language="E")), root)
        with closing(ProfileRepository(database)) as profiles:
            key = profiles.create("Hall")
        self.theme_repository = ThemeRepository(database, key)
        self.themes = ThemeLibrary(database, key, self.settings, root)
        self.addCleanup(self.themes.tasks.shutdown)
        self.picker = qml(
            BiblePicker(BibleLibrary(database, self.settings, root), self.themes, self.settings, root)
        )
        self.addCleanup(self.picker.tasks.shutdown)
        self.addCleanup(self.picker.close)

    def settle(self):
        self.assertTrue(wait_until(self.picker.tasks.idle, lambda: not self.picker.tasks.running))

    def open_chapter(self, *, video=False):
        p = self.picker
        p.open(video)
        self.settle()
        self.assertEqual([b["number"] for b in p.books], [1, 2])
        p.selectBook(2)
        self.settle()
        self.assertEqual(p.chapters, [1, 2, 3])
        p.selectChapter(3)
        return p

    def test_whole_recording_below_the_trim_minimum_needs_no_cut(self):
        def short_chapter(params):
            reply = catalog_reply(params)
            if params["booknum"]:
                reply["files"]["E"]["MP3"][2].update(duration=0.099, markers={})
            return reply

        self.fetch.side_effect = short_chapter
        p = self.open_chapter()
        p.selectAll()
        self.assertTrue(p.canAdd)
        (node,) = p.nodes(p.selectionKey)
        self.assertEqual(node.duration, 99)
        self.assertFalse(node.details.trimmed)

    def test_repeat_and_reopen_offline_keep_single_source_and_independent_cuts(self):
        self.assertFalse(self.picker.tasks.running)
        p = self.open_chapter()
        self.assertFalse(p.canAdd)
        self.assertFalse(p.nodes(p.selectionKey))
        p.selectAll()
        self.assertTrue(p.whole)
        self.assertFalse(p.nodes(p.selectionKey)[0].details.trimmed)
        p.clearSelection()
        p.selectVerse(18)
        old = p.selectionKey
        for verse in (16, 20, 22):
            p.selectVerse(verse)
        self.assertFalse(p.nodes(old))
        a, b = p.nodes(p.selectionKey)
        self.assertEqual(a.path, b.path)
        self.assertEqual(a.details.requested_verses, ((16, 18),))
        self.assertEqual(b.details.requested_verses, ((20, 22),))
        self.assertEqual(a.details.start_trim_ticks, 77_000 * 10_000)
        self.assertEqual(a.details.duration(a.duration), 15_000)
        self.assertEqual(b.details.duration(b.duration), 15_000)
        self.assertEqual(a.details.checksum, b.details.checksum)
        self.assertEqual((a.details.book_number, a.details.track), (2, 3))
        p.removeInterval(1)
        self.assertNotEqual(p.nodes(p.selectionKey)[0].id, a.id)
        p.clearSelection()
        self.assertFalse(p.canAdd)
        self.assertEqual(self.requests, [("E", 0), ("E", 2)])
        p.release()
        self.fetch.side_effect = OSError("offline")
        self.open_chapter()
        p.selectChapter(1)
        self.assertFalse(p.canAdd)
        p.selectVerse(1)
        self.assertTrue(p.canAdd)
        self.assertEqual(self.fetch.call_count, 2)
        self.text.assert_not_called()

    def test_preview_download_and_failed_retry_preserve_the_selected_audio(self):
        p = self.open_chapter()
        p.selectVerse(1)
        expected = p.nodes(p.selectionKey)[0].details
        self.install.side_effect = OSError("offline")
        p.downloadText()
        self.settle()
        self.assertEqual(p.epubState, "error")
        self.assertEqual(p.nodes(p.selectionKey)[0].details, expected)
        self.install.side_effect = None
        p.downloadText()
        self.settle()
        self.assertIn("One", p.preview)
        self.assertNotIn("Two", p.preview)
        self.assertEqual(p.nodes(p.selectionKey)[0].details, expected)
        p.selectVerse(2)
        self.assertIn("Two", p.preview)
        self.text.assert_called_once()
        p.selectChapter(0)
        self.assertFalse(p.preview)
        self.assertFalse(p.canAdd)

    def test_selecting_every_verse_includes_intro_and_removing_one_splits_the_cut(self):
        p = self.open_chapter()
        p.selectVerse(24)
        p.selectVerse(1)
        self.assertTrue(p.whole)
        self.assertFalse(p.nodes(p.selectionKey)[0].details.trimmed)
        p.selectVerse(16)
        first, last = p.nodes(p.selectionKey)
        self.assertEqual(first.details.requested_verses, ((1, 15),))
        self.assertEqual(last.details.requested_verses, ((17, 24),))
        self.assertEqual(first.details.start_trim_ticks, 2_000 * 10_000)
        self.assertNotIn(16, p.selected)

    def test_removing_a_verse_does_not_use_editorial_numbers_as_cut_points(self):
        self.installed.return_value = True
        self.text.return_value = {1: "First", 2: "", 3: "Third", 4: "", 5: "Fifth"}
        p = self.open_chapter()
        self.settle()
        p.selectAll()
        p.selectVerse(3)
        self.assertEqual(p.selected, [1, 5])
        a, b = p.nodes(p.selectionKey)
        self.assertEqual(a.details.requested_verses, ((1, 1),))
        self.assertEqual(b.details.requested_verses, ((5, 5),))

    def test_late_preview_cannot_overwrite_new_chapter_or_profile(self):
        entered, release = Event(), Event()
        self.addCleanup(release.set)

        def read(_root, language, _book, chapter):
            self.assertNotEqual(get_ident(), self.gui)
            if chapter == 3:
                entered.set()
                release.wait(5)
            return {1: f"{language}-{chapter}"}

        self.installed.return_value = True
        self.text.side_effect = read
        p = self.open_chapter()
        self.assertTrue(entered.wait(3))
        p.selectChapter(1)
        self.assertTrue(wait_until(p.changed, lambda: "E-1" in p.preview))
        release.set()
        self.settle()
        self.assertIn("E-1", p.preview)
        key = p.selectionKey
        self.settings.setMediaLanguage("T")
        self.assertFalse(p.preview)
        self.assertFalse(p.nodes(key))
        self.settle()
        self.assertEqual(self.requests[-1], ("T", 0))
        p.release()
        self.settings.setMediaLanguage("E")
        self.assertFalse(p.tasks.running)

    def test_missing_chapter_does_not_disable_other_previews_or_audio(self):
        self.installed.return_value = True
        self.text.side_effect = [epub.MissingChapter(), {1: "Available"}]
        p = self.open_chapter()
        self.settle()
        self.assertEqual(p.epubState, "ready")
        self.assertFalse(p.preview)
        p.selectVerse(16)
        self.assertTrue(p.canAdd)
        self.assertEqual(p.selected, [16])
        p.selectChapter(1)
        self.settle()
        self.assertIn("Available", p.preview)
        self.install.assert_not_called()

    def test_video_loads_personal_theme_without_opening_projection_and_keeps_its_version(self):
        self.installed.return_value = True
        theme = PersonalTheme(uuid4().hex, "Ocean", replace(THEMES["night"], background="#123456"))
        self.theme_repository.save(0, (theme,))
        self.settings.set_bible_style(theme=theme.key, scale=115, reference="visible")
        picker = self.open_chapter(video=True)
        self.settle()
        self.assertTrue(wait_until(self.themes.changed, lambda: self.themes.ready))
        self.assertTrue(any(t["key"] == theme.key for t in picker.themes))
        picker.selectAll()
        selection = picker.selectionKey
        request = picker.video(selection)
        self.assertIsNotNone(request)
        self.themes.save((), self.assertTrue)
        self.assertTrue(wait_until(self.themes.saved, lambda: not self.themes.saving))
        self.assertIsNone(picker.video(selection))
        self.assertNotEqual(picker.theme, theme.key)
        self.assertEqual(request.style.design, theme.design)
        self.assertEqual((request.style.scale, request.style.reference), (115, "visible"))

    def test_video_freezes_theme_text_and_markers_independently_of_audio(self):
        self.installed.return_value = True
        self.settings.set_bible_style(theme="night", family="Serif", scale=120, separate=True)
        self.settings.set_bible_style(theme="blue")
        p = self.open_chapter(video=True)
        self.settle()
        self.assertEqual(p.theme, "blue")
        p.selectAll()
        old = p.selectionKey
        p.setTheme("night")
        self.assertIsNone(p.video(old))
        self.assertFalse(p.nodes(p.selectionKey))
        request = p.video(p.selectionKey)
        self.assertEqual(self.settings.bible_style.theme, "blue")
        p.release()
        self.assertIsNone(p.video(p.selectionKey))
        self.settings.set_bible_style(theme="night", scale=90)
        self.assertEqual(
            (request.style.family, request.style.scale, request.style.separate), ("Serif", 120, True)
        )
        (passage,) = request.passages
        self.assertEqual([m.start_ms for m in passage.markers], [2000, 7000])
        self.assertEqual([v.number for v in passage.verses], [1, 2])

    def test_video_missing_text_never_falls_back_to_whole_chapter(self):
        self.installed.return_value = True
        self.text.side_effect = epub.MissingChapter()
        p = self.open_chapter(video=True)
        self.settle()
        p.selectAll()
        p.selectVerse(1)
        self.assertFalse(p.canAdd)
        self.assertIsNone(p.video(p.selectionKey))
        p.release()
        self.open_chapter()
        self.settle()
        p.selectAll()
        self.assertTrue(p.canAdd)
        self.assertIsNone(p.video(p.selectionKey))
        self.assertFalse(p.nodes(p.selectionKey)[0].details.trimmed)

    def test_refresh_during_selection_only_changes_future_cuts(self):
        p = self.open_chapter()
        p.release()
        entered, resume = Event(), Event()
        self.addCleanup(resume.set)

        def refresh(params):
            reply = catalog_reply(params)
            if params["booknum"]:
                entered.set()
                resume.wait(5)
                markers = reply["files"]["E"]["MP3"][2]["markers"]["markers"]
                markers[0].update(startTime="00:00:01.000")
            return reply

        self.fetch.side_effect = refresh
        with patch.object(catalog, "LIFETIME", 0):
            p.open(False)
            self.settle()
            p.selectBook(2)
            self.assertTrue(wait_until(p.chaptersChanged, lambda: bool(p.chapters)))
            self.assertTrue(entered.wait(3))
            p.selectChapter(3)
            p.selectVerse(1)
            key = p.selectionKey
            before = p.nodes(key)[0]
            resume.set()
            self.settle()
        self.assertEqual(p.nodes(key)[0].details, before.details)
        p.selectChapter(0)
        p.selectChapter(3)
        p.selectVerse(1)
        self.assertEqual(p.nodes(p.selectionKey)[0].details.start_trim_ticks, 10_000_000)
        self.assertEqual(before.details.start_trim_ticks, 20_000_000)

    def test_failure_without_cache_allows_retry_and_partial_catalog(self):
        p = self.picker
        self.fetch.side_effect = OSError("offline")
        p.open(False)
        self.settle()
        self.assertFalse(p.loading)
        self.assertTrue(p.error)
        self.fetch.side_effect = lambda params: catalog_reply(params, books=1, chapters=2)
        p.refresh()
        self.settle()
        self.assertFalse(p.error)
        p.selectBook(1)
        self.settle()
        self.assertEqual(p.chapters, [1, 2])
        self.assertFalse(p.error)
        p.selectBook(0)
        self.assertFalse(p.chapter)
        self.assertFalse(p.chapters)
        self.assertEqual(len(p.books), 1)
