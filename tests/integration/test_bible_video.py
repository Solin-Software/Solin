"""Picker to saved video, using a loopback chapter and disposable profile."""

import unittest
from contextlib import closing
from hashlib import md5
from pathlib import Path
from threading import Event
from unittest.mock import patch

from PySide6.QtCore import QUrl
from PySide6.QtGui import QColor, QImage, QImageReader
from PySide6.QtTest import QSignalSpy

from solin.core.media.extraction.process import executable
from solin.core.media.probe import probe_media
from solin.features.bible import catalog, epub, video
from solin.features.bible.domain import Book, Chapter, Marker
from solin.features.ingest.assets import collect
from solin.features.media_tree.controller import MediaTree
from solin.features.media_tree.repository import TreeCommand
from solin.features.meetings import publication
from solin.features.profiles.repository import ProfileRepository
from tests.support.ingest import IngestCase
from tests.support.media_http import Resource, origin
from tests.support.qml import qml, require_type
from tests.support.signals import wait_for_signal, wait_until


class BibleVideoTests(IngestCase):
    def setUp(self):
        super().setUp()
        self.tree = self.playlist()
        self.picker = qml(self.session.property("biblePicker"))
        self.ingest.bibleRequested.connect(self.picker.open)
        self.failed = QSignalSpy(self.ingest.failed)
        self.media = self.database.parent / "playlist_media"
        # Silent 44.1 kHz MPEG-1 Layer III frames. No system encoder is required.
        self.source = Resource((b"\xff\xfb\x90\x00" + bytes(413)) * 80)
        self.url = self.enterContext(origin({"/chapter.mp3": self.source})) + "/chapter.mp3"
        digest = md5(self.source.data, usedforsecurity=False).hexdigest()
        chapters = (
            Chapter(
                43,
                3,
                "John",
                self.url,
                digest,
                2000,
                (
                    Marker(1, 213, 471),
                    Marker(2, 471, 852),
                    Marker(3, 852, 1032),
                    Marker(4, 1032, 1713),
                ),
            ),
        )
        self.enterContext(patch.object(catalog, "books", return_value=(Book(43, "John"),)))
        self.enterContext(patch.object(catalog, "chapters", return_value=chapters))
        self.enterContext(patch.object(epub, "installed", return_value=True))
        self.enterContext(
            patch.object(epub, "read_chapter", return_value={i: f"Verse {i}" for i in range(1, 5)})
        )
        self.session.settings.set_bible_style(separate=True)

    def select(self, *, position=("end", False)):
        p = self.picker
        self.ingest.bibleVideo(self.tree)
        self.assertTrue(wait_until(p.booksChanged, lambda: bool(p.books)))
        p.selectBook(43)
        self.assertTrue(wait_until(p.chaptersChanged, lambda: bool(p.chapters)))
        p.selectChapter(3)
        self.assertTrue(wait_until(p.changed, lambda: p.videoReady))
        p.selectVerse(1)
        p.selectVerse(2)
        p.selectVerse(4)
        self.passage_title = p.coverage
        placement = QSignalSpy(self.ingest.choosePosition)
        self.ingest.chooseMedia(p.selectionKey)
        p.release()
        self.assertEqual(placement.count(), int(position is not None))
        if position:
            self.ingest.insert(*position)

    @staticmethod
    def encode(source, target, frames, profile, cancelled):
        target.write_bytes(b"video")
        return sum(frame.end_ms - frame.start_ms for frame in frames)

    def test_append_follows_the_current_end_after_a_tree_change_during_download(self):
        self.source.hold = Event()
        with patch.object(video, "encode_video", self.encode):
            self.select(position=("", True))
            self.tree.saveName("", "section", "", "New section", "")
            wait_for_signal(self.tree.saved)
            self.source.hold.set()
            wait_for_signal(self.tree.saved)
        self.assertEqual(self.tree.tree.nodes[-1].media_type, "video")

    def test_refresh_in_progress_when_render_finishes_delays_insertion(self):
        refreshed = False

        def refresh_after_render():
            nonlocal refreshed
            if not refreshed and self.ingest.busy and not self.ingest.working:
                refreshed = True
                self.tree.refresh()

        with patch.object(video, "encode_video", side_effect=self.encode) as encoder:
            self.select()
            self.ingest.changed.connect(refresh_after_render)
            wait_for_signal(self.tree.saved)
            self.assertTrue(refreshed)
            encoder.assert_called_once()
        self.assertFalse(self.failed.count())
        self.assertEqual([n.parent for n in self.tree.tree.nodes if n.media_type == "video"], ["end"])

    def test_removed_section_prompts_again_without_rendering_a_second_time(self):
        self.source.hold = Event()
        with patch.object(video, "encode_video", side_effect=self.encode) as encoder:
            self.select()
            self.tree.remove("end", False)
            wait_for_signal(self.tree.saved)
            self.assertNotIn("end", self.tree.tree.by_id)
            self.source.hold.set()
            wait_for_signal(self.ingest.choosePosition)
            self.assertFalse(self.ingest.working)
            self.ingest.insert("intro", False)
            wait_for_signal(self.tree.saved)
            encoder.assert_called_once()
        (item,) = (node for node in self.tree.tree.nodes if node.media_type == "video")
        self.assertEqual(item.parent, "intro")
        self.assertTrue(Path(item.path).is_file())

    def test_startup_reclaims_an_abandoned_video_stage_only(self):
        stages = []

        def interrupt(source, target, frames, profile, cancelled):
            stages.append(target.parent)
            raise InterruptedError

        with patch.object(video, "encode_video", interrupt):
            self.select()
            wait_for_signal(self.ingest.failed)
        self.session.shutdown()
        (stage,) = stages
        # Recreate the worker's actual directory as it would survive a hard exit.
        stage.mkdir()
        (stage / "chapter.mp3").write_bytes(self.source.data)
        other = self.media / "render-backup"
        other.mkdir()
        collect(self.database)
        self.assertFalse(stage.exists())
        self.assertTrue(other.is_dir())

    def test_meeting_without_position_prompt_keeps_manual_video_after_reopening(self):
        meetings = self.session.coordinator
        self.assertTrue(wait_until(meetings.cardsChanged, lambda: bool(meetings.destination_weeks())))
        key = next(key for week in meetings.destination_weeks().values() for key in week if key.kind == "wt")
        edition = publication.Publication("ready", title="Meeting")
        with patch.object(publication, "fetch", return_value=edition):
            meetings.destination(key.context)
            self.assertTrue(wait_until(meetings.cardsChanged, lambda: meetings.prepared(key.context)))
        self.tree = require_type(meetings.destination(key.context), MediaTree)
        self.assertTrue(wait_until(self.tree.stateChanged, lambda: bool(self.tree.ready)))

        with patch.object(video, "encode_video", self.encode):
            self.select(position=None)
            wait_for_signal(self.tree.saved)
        with closing(ProfileRepository(self.database)) as store:
            stored = store.tree(TreeCommand(self.profile, key.context))
        self.assertEqual([n.duration for n in stored.nodes if n.media_type == "video"], [1320])

    @unittest.skipUnless(executable().is_file(), "Requires the prepared FFmpeg runtime")
    def test_disjoint_selection_creates_one_video_per_confirmation_and_reuses_the_recording(self):
        saved = QSignalSpy(self.tree.saved)
        for iteration in (1, 2):
            self.select()
            self.assertTrue(
                wait_until(self.tree.saved, lambda n=iteration: saved.count() == n, timeout_ms=20000)
            )
            self.assertFalse(self.failed.count())
            self.assertEqual(len(self.source.requests), 1)
            collect(self.database)
            with closing(ProfileRepository(self.database)) as store:
                stored = store.tree(TreeCommand(self.profile, self.tree.context))
            items = [n for n in stored.nodes if n.kind == "media"]
            self.assertEqual([item.duration for item in items], [1320] * iteration)
            item = items[-1]
            path = Path(item.path)
            self.assertEqual(item.title, self.passage_title)
            self.assertEqual((item.media_type, item.parent, path.suffix), ("video", "end", ".mp4"))
            self.assertEqual(path.parent, self.media / "assets")
            self.assertFalse(item.details.trimmed)
            info = probe_media(path)
            assert info and info.has_video
            self.assertEqual(info.duration, item.duration)
        self.assertFalse(list(self.media.rglob("*.png")))

    def test_queued_video_keeps_the_personal_background_after_theme_deletion(self):
        projection = qml(self.session.property("bibleProjection"))
        editor = qml(projection.editor)
        editor.open()
        self.assertTrue(wait_until(editor.changed, lambda: editor.ready))
        color = QColor("#1C403A")
        source = self.database.parent / "forest.png"
        picture = QImage(160, 90, QImage.Format.Format_RGB32)
        picture.fill(color)
        self.assertTrue(picture.save(str(source)))
        editor.loadImage(QUrl.fromLocalFile(str(source)))
        self.assertTrue(wait_until(editor.changed, lambda: not editor.busy))
        editor.save("Forest")
        self.assertTrue(wait_until(editor.changed, lambda: not editor.busy))
        self.assertTrue(editor.active)
        projection.setTheme(editor.active)
        source.unlink()
        corners = []

        def encode(source, target, frames, profile, cancelled):
            corners.extend(QImage(str(page.path)).pixelColor(0, 0) for page in frames)
            return self.encode(source, target, frames, profile, cancelled)

        self.source.hold = Event()
        self.addCleanup(self.source.hold.set)
        with patch.object(video, "encode_video", encode):
            self.select()
            editor.remove()
            self.assertTrue(wait_until(editor.changed, lambda: not editor.busy))
            self.assertFalse(editor.active)
            self.source.hold.set()
            wait_for_signal(self.tree.saved)
        self.assertEqual(corners, [color] * 3)

    def test_page_times_follow_the_first_spoken_verse_and_failure_is_atomic(self):
        cuts = []

        def encode(source, target, frames, profile, cancelled):
            cuts.append(
                [
                    (page.start_ms, page.end_ms, QImageReader(str(page.path)).size().toTuple())
                    for page in frames
                ]
            )
            target.write_bytes(b"partial")
            raise OSError("write failed")

        with patch.object(video, "encode_video", encode):
            self.select()
            wait_for_signal(self.ingest.failed)
        size = (1280, 720)
        self.assertEqual(cuts, [[(213, 471, size), (471, 852, size), (1032, 1713, size)]])
        self.assertFalse(self.tree.tree.paths)
        self.assertFalse(list(self.media.iterdir()))

    def test_wrong_recording_is_rejected_before_encoding(self):
        self.source.data = b"new recording"
        with patch.object(video, "encode_video") as encode:
            self.select()
            wait_for_signal(self.ingest.failed)
            encode.assert_not_called()
        self.assertFalse(self.tree.tree.paths)

    def test_cancel_during_shared_download_releases_only_video_owner(self):
        self.source.hold = Event()
        downloads = self.session.downloads
        events = QSignalSpy(downloads.itemChanged)
        downloads.request(self.url, owner="another")
        with patch.object(video, "encode_video") as encode:
            self.select()
            self.ingest.cancel()
            self.source.hold.set()
            self.assertTrue(wait_until(downloads.idle, lambda: not downloads.running))
            self.assertTrue(
                any(events.at(i)[:3] == ["another", self.url, "ready"] for i in range(events.count()))
            )
            self.assertEqual(len(self.source.requests), 1)
            self.assertFalse(self.failed.count())
            encode.assert_not_called()

    def test_cancel_while_encoding_does_not_publish_or_affect_the_next_selection(self):
        entered, release = Event(), Event()

        def encode(source, target, frames, profile, cancelled):
            entered.set()
            release.wait(5)
            target.write_bytes(b"late")

        with patch.object(video, "encode_video", encode):
            self.select()
            try:
                self.assertTrue(wait_until(self.ingest.changed, lambda: self.ingest.tasks.running))
                self.assertTrue(entered.wait(5))
                self.ingest.cancel()
                self.ingest.bible(self.tree)
            finally:
                release.set()
            self.assertTrue(wait_until(self.ingest.idle, lambda: not self.ingest.running))
        self.assertTrue(self.ingest.busy)
        self.assertFalse(self.failed.count())
        self.assertFalse(self.tree.tree.paths)
        self.assertFalse(list(self.media.iterdir()))
