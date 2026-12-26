"""Library presentation against disposable editions, a loopback origin and the shared scheduler."""

import tempfile
import unittest
from pathlib import Path
from threading import Event, get_ident
from typing import cast
from unittest.mock import Mock, patch

from PySide6.QtCore import QAbstractItemModel, QObject
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QSignalSpy

from solin.core.jw import languages, music
from solin.core.jw.language_catalog import LanguageCatalog
from solin.core.jw.music import MusicCollection, MusicKey, MusicTrack, MusicVariant
from solin.core.languages import LANGUAGES
from solin.core.media.assets.service import MediaAssetService
from solin.core.media.catalog import MediaCatalog
from solin.core.media.downloads import DownloadService
from solin.features.library.catalog import LibraryCatalog
from solin.features.music.service import MusicLibrary
from solin.features.playback.presenter import Playback
from solin.features.playback.queue import Order
from solin.features.profiles.model import Options, ProfileData
from solin.features.profiles.preferences import Preferences
from tests.support.media_http import Resource, origin
from tests.support.qt import owned
from tests.support.signals import wait_until
from tests.support.storage import create_database


def edition(key: MusicKey, host: str) -> MusicCollection:
    songs = key.kind == "songs"
    tracks = []
    for n, title in ((1, "First"), (10, "Coração aberto"), (11, "Last")):
        heights = ((480, 1080) if n == 10 else (720, 1080)) if key.video else (0,)
        ext = "mp4" if key.video else "mp3"
        files = tuple(MusicVariant(h, f"{host}/{key.kind}/{n}-{h}.{ext}") for h in heights)
        tracks.append(
            MusicTrack(
                f"id-{n}", title, 12345, n if songs else None, host + "/art.jpg" if n != 1 else "", files
            )
        )
    return MusicCollection(key, key.kind, tuple(tracks if songs else reversed(tracks)))


class LibraryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        db = create_database(root)
        self.files: dict[str, Resource] = {}
        self.host = self.enterContext(origin(self.files))
        self.fetch = self.enterContext(patch.object(music, "fetch_music", side_effect=self.collection))
        self.lang = self.enterContext(
            patch.object(
                languages, "load", return_value=languages.Catalog([{"code": "ASL"}], frozenset({"ASL"}))
            )
        )
        owner = owned(self, QObject())
        self.settings = Preferences(ProfileData(Options(language="en_US")), owner)
        self.languages = LanguageCatalog(root, owner)
        self.service = DownloadService(db, owner)
        self.music = MusicLibrary(db, self.settings, self.languages, self.service, owner)
        self.media = MediaCatalog(db)
        self.assets = MediaAssetService(None)
        self.player = Mock(spec=Playback)
        self.view = LibraryCatalog(
            self.music, self.service, self.media, self.player, self.settings, self.assets, owner
        )
        self.addCleanup(self.assets.close)
        self.addCleanup(self.service.shutdown)
        self.addCleanup(self.languages.tasks.shutdown)
        self.addCleanup(self.languages.close)
        self.addCleanup(self.music.tasks.shutdown)
        self.addCleanup(self.music.close)
        self.addCleanup(self.view.tasks.shutdown)
        self.addCleanup(self.view.close)
        self.tokens = []
        self.view.batchConfirmation.connect(lambda *args: self.tokens.append(args))

    def collection(self, key):
        return edition(key, self.host)

    def settle(self):
        for tasks in (self.languages.tasks, self.music.tasks, self.view.tasks):
            self.assertTrue(wait_until(tasks.idle, lambda group=tasks: not group.running))

    def start(self):
        self.music.start()
        self.settle()

    def row(self, index=0):
        model = cast(QAbstractItemModel, self.view.rows)
        return {
            bytes(name.data()).decode(): model.data(model.index(index, 0), role)
            for role, name in model.roleNames().items()
        }

    def transfers(self):
        self.assertTrue(wait_until(self.service.idle, lambda: not self.service.running))

    def test_filter_is_only_a_projection_and_playback_captures_the_full_edition(self):
        self.start()
        self.assertTrue(self.view.setProperty("query", "1"))
        self.assertEqual((self.view.count, self.view.totalCount), (1, 3))
        self.assertEqual(self.row()["trackKey"], "id-1")
        self.view.setQuery("  CORACAO    aberto ")
        row = self.row()
        self.assertEqual(row["trackTitle"], "10. Coração aberto")
        self.assertEqual(row["durationMs"], 12345)
        self.assertTrue(self.assets.owns(row["artwork"]))
        self.view.play("absent")
        self.player.request.assert_not_called()
        self.view.play(row["trackKey"])
        self.view.playAll()
        self.view.shuffle()
        self.assertTrue(self.view.setProperty("section", "clips"))
        self.view.setQuery("")
        self.settle()
        direct, ordered, shuffle = self.player.request.call_args_list
        self.assertEqual(direct.args[1], "id-10")
        self.assertFalse(direct.kwargs)
        tracks = list(direct.args[0])
        self.assertEqual([t.key for t in tracks], ["id-10", "id-11", "id-1"])
        self.assertTrue(all(track.song for track in tracks))
        self.assertEqual(tracks[0].title, row["trackTitle"])
        self.assertTrue(tracks[0].path.endswith("10-480.mp4"))
        self.assertEqual(tracks[0].artwork, self.host + "/art.jpg")
        self.assertEqual((ordered.args[1], ordered.kwargs["order"]), ("id-1", Order.NEXT))
        self.assertEqual((shuffle.args[1], shuffle.kwargs["order"]), ("", Order.RANDOM))
        for call in (ordered, shuffle):
            self.assertEqual([t.key for t in call.args[0]], ["id-1", "id-10", "id-11"])
        self.assertEqual((self.row()["trackTitle"], self.row()["mediaKind"]), ("Last", "audio"))
        self.view.playAll()
        self.assertEqual(self.player.request.call_args.args[1], "id-11")
        self.assertFalse(any(track.song for track in self.player.request.call_args.args[0]))

    def test_send_and_independent_picker_use_current_variant_without_playing(self):
        self.start()
        picker = LibraryCatalog(
            self.music, self.service, self.media, self.player, self.settings, self.assets, self.view
        )
        self.addCleanup(picker.tasks.shutdown)
        self.addCleanup(picker.close)
        sent = []
        self.view.sendRequested.connect(sent.extend)
        self.view.setQuery("10")
        self.view.send("absent")
        self.view.send(self.row()["trackKey"])
        (song,) = sent
        self.assertEqual(song.path, self.host + "/songs/10-480.mp4")
        self.assertEqual(song.artwork, self.host + "/art.jpg")
        self.assertEqual((song.duration, song.media_type, song.details.track), (12345, "video", 10))
        self.assertEqual(song.title, "10. Coração aberto")
        picker.setSection("clips")
        picker.setQuery("Last")
        clip = picker.node("id-11")
        assert clip
        self.assertEqual(clip.media_type, "audio")
        self.assertEqual(clip.path, self.host + "/clips/11-0.mp3")
        self.assertEqual(self.view.section, "video")
        self.assertEqual(self.row()["trackKey"], "id-10")
        picker.close()
        self.assertIsNone(picker.node("id-11"))
        self.assertIsNone(self.view.node("absent"))
        self.player.request.assert_not_called()

    def test_signing_revokes_audio_even_when_the_effective_language_is_spoken(self):
        self.start()
        self.view.setSection("audio")
        self.settle()
        self.assertEqual(self.row()["mediaKind"], "audio")
        self.fetch.side_effect = OSError("offline")
        self.settings.setMediaLanguage("ASL")
        self.assertTrue(self.view.loading)
        self.assertEqual(self.view.totalCount, 0)
        self.settle()
        self.assertFalse(self.view.audioAvailable)
        self.view.setSection("audio")
        self.assertEqual(self.view.section, "video")
        self.view.setSection("clips")
        self.settle()
        self.assertTrue(self.view.fallback)
        self.assertEqual((self.view.requestedLanguage, self.view.effectiveLanguage), ("ASL", "E"))
        self.assertEqual(self.view.fallbackLabel, LANGUAGES["en_US"].label)
        self.assertEqual(self.row()["mediaKind"], "audio")
        self.fetch.side_effect = self.collection
        self.view.refresh()
        self.assertTrue(self.view.refreshing)
        self.settle()
        self.assertFalse(self.view.fallback)
        self.assertEqual(self.row()["mediaKind"], "video")
        self.fetch.side_effect = OSError("offline")
        self.view.refresh()
        self.settle()
        self.assertTrue(self.view.error)
        self.assertEqual(self.view.totalCount, 3)
        # Returning from clips with the previously selected spoken format must still open songs.
        self.view.setSection("audio")
        self.settle()
        self.assertEqual(self.view.section, "video")

    def test_unclassified_language_can_retry_without_guessing_audio(self):
        self.lang.return_value = None
        self.settings.setMediaLanguage("ASL")
        self.start()
        self.assertTrue(self.view.error)
        self.assertFalse(self.view.loading)
        self.assertFalse(self.view.audioAvailable)
        self.lang.return_value = languages.Catalog([{"code": "ASL"}], frozenset({"ASL"}))
        self.view.refresh()
        self.settle()
        self.assertFalse(self.view.error)
        self.assertEqual(self.view.effectiveLanguage, "ASL")

    def test_lazy_view_recovers_a_language_lookup_that_failed_before_opening(self):
        self.lang.return_value = None
        self.settings.setMediaLanguage("ASL")
        self.start()
        late = LibraryCatalog(
            self.music, self.service, self.media, self.player, self.settings, self.assets, self.settings
        )
        self.addCleanup(late.tasks.shutdown)
        self.addCleanup(late.close)
        self.settle()
        self.assertFalse(late.loading)
        self.assertTrue(late.error)

    def test_missing_video_selects_audio_and_refresh_restores_choice_without_resetting_search(self):
        def fetch(key):
            if key.video:
                raise ValueError("missing")
            return self.collection(key)

        self.fetch.side_effect = fetch
        self.view.setQuery("10")
        self.start()
        self.assertFalse(self.view.videoAvailable)
        self.assertEqual(self.view.section, "audio")
        self.assertEqual(self.row()["trackKey"], "id-10")
        self.fetch.side_effect = self.collection
        self.view.refresh()
        self.settle()
        self.assertTrue(self.view.videoAvailable)
        self.view.setSection("video")
        self.settle()
        self.assertEqual(self.view.count, 1)
        self.assertEqual(self.row()["trackKey"], "id-10")

    def test_late_cache_lookup_cannot_overwrite_download_and_removal_rechecks_local_artwork(self):
        self.files["/songs/1-720.mp4"] = Resource(b"video")
        url = self.host + "/songs/1-720.mp4"
        self.start()
        self.assertTrue(self.row()["artwork"].isEmpty())
        threads = []
        gate = Event()
        self.addCleanup(gate.set)

        cached_paths = MediaCatalog.cached_paths

        def lookup(catalog, urls):
            if catalog is not self.media:
                return cached_paths(catalog, urls)
            threads.append(get_ident())
            gate.wait(5)
            return {}

        with patch.object(MediaCatalog, "cached_paths", lookup):
            self.view.invalidate()
            self.assertTrue(self.view.checking)
            self.service.request(url, owner="another")
            self.transfers()
            gate.set()
            self.settle()
        self.assertTrue(threads)
        self.assertNotIn(get_ident(), threads)
        self.assertEqual(self.row()["downloadState"], "ready")
        local = self.media.cached_path(url)
        self.assertEqual(self.row()["artwork"], self.assets.url(local, "video"))
        self.view.invalidate()
        self.settle()
        self.assertEqual(self.view.pendingCount, 2)
        Path(local).unlink()
        self.view.invalidate()
        self.settle()
        self.assertEqual(self.row()["downloadState"], "remote")
        self.assertTrue(self.row()["artwork"].isEmpty())

    def test_manual_cancellation_never_cancels_another_owner_and_failure_can_retry(self):
        self.start()
        gate = Event()
        resource = self.files["/songs/1-720.mp4"] = Resource(b"video", gate)
        url = self.host + "/songs/1-720.mp4"
        self.view.download("id-1")
        self.assertTrue(self.row()["cancellable"])
        self.service.request(url, owner="another")
        self.view.cancelDownload("id-1")
        self.assertFalse(self.row()["cancellable"])
        self.assertIn(self.row()["downloadState"], ("queued", "downloading"))
        self.view.cancelDownload("id-1")
        gate.set()
        self.transfers()
        self.assertEqual(self.row()["downloadState"], "ready")
        self.assertEqual(len(resource.requests), 1)
        failed = []
        self.view.downloadFailed.connect(failed.append)
        self.view.download("id-10")
        self.transfers()
        self.assertEqual(failed, ["id-10"])
        self.assertEqual(self.row(1)["downloadState"], "error")
        self.assertFalse(self.row(1)["cancellable"])
        self.files["/songs/10-480.mp4"] = Resource(b"retry")
        self.view.download("id-10")
        self.transfers()
        self.assertEqual(self.row(1)["downloadState"], "ready")

    def test_whole_batch_publishes_one_row_range_and_keeps_thumbnails(self):
        self.start()
        model = cast(QAbstractItemModel, self.view.rows)
        for name in ("1-720", "10-480", "11-720"):
            self.files[f"/songs/{name}.mp4"] = Resource(b"video")
        rows = QSignalSpy(model.dataChanged)
        artwork = next(role for role, name in model.roleNames().items() if name.data() == b"artwork")
        self.view.requestBatch()
        self.view.confirmBatch(self.tokens.pop()[0])
        self.assertEqual(rows.count(), 1)
        first, last, roles = rows.at(0)
        self.assertEqual((first.row(), last.row()), (0, model.rowCount() - 1))
        self.assertNotIn(artwork, roles)
        self.assertFalse(self.view.hasPending)
        self.view.cancelBatch()
        self.assertTrue(self.view.hasPending)
        self.assertEqual(self.row()["downloadState"], "remote")

    def test_transfers_do_not_invalidate_edition_language_or_search_bindings(self):
        self.start()
        self.view.setQuery("10")
        self.files["/songs/10-480.mp4"] = Resource(b"audio")
        edition_changes = QSignalSpy(self.view.changed)
        self.view.requestBatch()
        self.view.confirmBatch(self.tokens.pop()[0])
        self.transfers()
        self.assertEqual(self.row()["downloadState"], "ready")
        self.assertEqual(self.view.batchFailed, 2)
        self.assertEqual(self.view.pendingCount, 2)
        self.assertEqual(edition_changes.count(), 0)

    def test_batch_counts_unfiltered_pending_urls_and_reports_partial_failure(self):
        self.start()
        self.files["/songs/1-720.mp4"] = Resource(b"cached")
        self.files["/songs/10-480.mp4"] = Resource(b"audio")
        self.view.download("id-1")
        self.transfers()
        self.view.setQuery("1")
        self.view.requestBatch()
        token, section, language, count = self.tokens.pop()
        self.assertEqual((section, language, count), ("video", "E", 2))
        finished = []
        self.view.batchFinished.connect(lambda *args: finished.append(args))
        self.view.confirmBatch(token)
        self.assertTrue(self.view.batchActive)
        self.assertEqual(self.view.batchTotal, 2)
        self.view.setQuery("")
        self.assertFalse(self.row(1)["cancellable"])
        self.transfers()
        self.assertEqual(finished, [("video", 1, False)])
        self.assertFalse(self.view.batchActive)
        self.assertCountEqual(
            [asset.title for asset in self.media.entries("download")], ["1. First", "10. Coração aberto"]
        )
        self.assertEqual(self.view.batchFailed, 1)
        self.assertEqual(self.view.batchProgress, 1.0)
        self.assertEqual(self.view.pendingCount, 1)
        self.view.confirmBatch(token)
        self.assertFalse(self.service.running)

    def test_confirmation_expires_on_quality_section_or_edition_change(self):
        self.start()
        for change in (
            lambda: self.settings.setVideoQuality(1080),
            self.view.refresh,
            lambda: self.view.setSection("clips"),
        ):
            self.view.requestBatch()
            token = self.tokens.pop()[0]
            change()
            self.settle()
            self.view.confirmBatch(token)
            self.assertFalse(self.service.running)
        self.view.close()
        self.view.requestBatch()
        self.view.playAll()
        self.view.download("id-1")
        self.assertFalse(self.tokens)
        self.player.request.assert_not_called()
        self.assertFalse(self.service.running)

    def test_batch_cancel_tracks_original_quality_and_excludes_an_independent_download(self):
        self.start()
        gate = Event()
        for name in ("1-720", "10-480", "11-720"):
            self.files[f"/songs/{name}.mp4"] = Resource(b"video" * 10000, gate)
        self.view.download("id-1")
        self.view.requestBatch()
        token, _, _, count = self.tokens.pop()
        self.assertEqual(count, 2)
        self.view.confirmBatch(token)
        self.assertTrue(
            wait_until(self.view.batchProgressChanged, lambda: float(self.view.property("batchProgress")) > 0)
        )
        self.assertGreater(self.row(1)["downloadProgress"] + self.row(2)["downloadProgress"], 0)
        self.settings.setVideoQuality(1080)
        self.settle()
        self.assertEqual(self.view.pendingCount, 3)
        self.assertFalse(self.row()["cancellable"])
        finished = []
        self.view.batchFinished.connect(lambda *args: finished.append(args))
        self.view.cancelBatch()
        self.assertEqual(finished, [("video", 0, True)])
        gate.set()
        self.transfers()
        self.settings.setVideoQuality(720)
        self.settle()
        self.assertEqual(self.row()["downloadState"], "ready")
        self.assertEqual(self.view.pendingCount, 2)
