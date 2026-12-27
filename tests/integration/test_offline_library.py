"""Shared download inventory, Library commands and local playback on disposable storage."""

import os
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from PySide6.QtCore import QAbstractItemModel, QObject
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QSignalSpy

from solin.core.media.assets.service import MediaAssetService
from solin.core.media.cache import PlaybackLease, list_cached_media
from solin.core.media.catalog import MediaCatalog, download_path
from solin.core.media.downloads import DownloadService
from solin.core.media.publication_assets import PublicationAssetStore
from solin.features.library.downloads import SharedDownloads
from solin.features.library.offline import OfflineLibrary
from solin.features.playback.presenter import Playback
from solin.features.profiles.model import ProfileData
from solin.features.profiles.preferences import Preferences
from tests.support.playback import Transport, simulate_playback
from tests.support.qml import require_type
from tests.support.qt import owned
from tests.support.signals import wait_for_signal, wait_until
from tests.support.storage import create_database


class OfflineLibraryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self) -> None:
        self.database = create_database(Path(self.enterContext(TemporaryDirectory())))
        self.catalog = MediaCatalog(self.database)
        self.catalog.downloads.mkdir()
        self.owner = owned(self, QObject())
        self.downloads = DownloadService(self.database, self.owner)
        self.addCleanup(self.downloads.shutdown)
        self.assets = MediaAssetService(None)
        self.addCleanup(self.assets.close)
        simulate_playback(self)
        self.settings = Preferences(ProfileData(), self.owner)
        self.player = Playback(self.settings, self.owner, self.assets)
        self.addCleanup(self.player.wait_for_shutdown)

    def open_library(self, *, images=False, active=True) -> None:
        self.shared = SharedDownloads(self.database, self.owner, include_images=images)
        self.addCleanup(self.shared.tasks.shutdown)
        self.addCleanup(self.shared.close)
        self.library = OfflineLibrary(
            self.shared, self.downloads, self.assets, self.player, self.settings, self.owner
        )
        self.addCleanup(self.library.close)
        self.rows = require_type(self.library.property("model"), QAbstractItemModel)
        self.roles = {bytes(name.data()).decode(): role for role, name in self.rows.roleNames().items()}
        self.library.setActive(active)
        self.wait()

    def wait(self) -> None:
        self.assertTrue(wait_until(self.shared.tasks.idle, lambda: not self.shared.tasks.running))

    def file(self, name: str, title: str, data: bytes = b"media") -> Path:
        url = "https://example.invalid/" + name
        target = download_path(self.catalog.downloads, url)
        target.write_bytes(data)
        self.catalog.record_download(target, len(data), url, title=title)
        return target

    def values(self, role: str) -> list:
        return [self.rows.data(self.rows.index(i, 0), self.roles[role]) for i in range(self.rows.rowCount())]

    def test_send_visible_download_keeps_local_identity_and_source(self):
        song = self.file("track.mp3", "Song")
        self.open_library()
        sent = []
        self.library.sendRequested.connect(sent.extend)
        self.library.setQuery("absent")
        self.library.send(song.name)
        self.library.setQuery("")
        self.library.send(song.name)
        self.library.setActive(False)
        self.library.send(song.name)
        (node,) = sent
        self.assertEqual((node.title, node.media_type, node.path), ("Song", "audio", str(song)))
        self.assertEqual(node.details.source_url, "https://example.invalid/track.mp3")
        self.assertFalse(self.player.selecting)

    def test_downloads_sort_numbered_titles_in_natural_order(self):
        for number in (10, 1, 101, 2):
            self.file(f"{number}.mp3", f"{number}. Song")
        self.open_library()
        self.assertEqual(self.values("title"), ["1. Song", "2. Song", "10. Song", "101. Song"])

    def test_sort_preserves_selection_and_orders_incremental_downloads(self):
        first = self.file("first.mp4", "Beta", b"b")
        second = self.file("second.mp3", "Alpha", b"aaa")
        os.utime(first, (200, 200))
        os.utime(second, (100, 100))
        self.open_library()
        lib = self.library
        self.assertEqual(self.values("title"), ["Alpha", "Beta"])
        lib.toggle(first.name)
        lib.setSortOrder("-date")
        self.assertEqual(self.values("title"), ["Beta", "Alpha"])
        self.assertEqual(self.values("selected"), [True, False])
        lib.setSortOrder("-size")
        later = self.file("new.mp4", "New", b"cc")
        self.downloads.changed.emit("url", "ready", 1.0, str(later), "")
        self.wait()
        self.assertEqual(self.values("title"), ["Alpha", "New", "Beta"])
        self.assertEqual(self.values("selected"), [False, False, True])
        lib.toggle(later.name)
        lib.setSortOrder("size")
        self.assertEqual(self.values("selected"), [True, True, False])
        self.assertEqual(self.settings.data.options.download_sort, "size")
        self.assertEqual(lib.prepareSingleDelete(second.name), 1)
        lib.confirmDelete()
        self.wait()
        self.assertFalse(second.exists())
        self.assertTrue(first.exists() and later.exists())

    def test_search_by_filename_and_title_play_visible_key_and_request_local_artwork(self):
        song = self.file("track%2001.mp3", "First")
        video = self.file("clip.mp4", "Última", b"video!")
        PublicationAssetStore(self.database).publish("image.jpg", b"image")
        self.open_library()
        lib = self.library
        self.assertFalse(lib.includesImages)
        self.assertEqual((lib.totalCount, lib.audioCount, lib.videoCount, lib.imageCount), (2, 1, 1, 0))
        self.assertEqual(lib.totalSize, 11)
        lib.setFilter("image")
        self.assertEqual(lib.mediaFilter, "all")
        lib.setQuery("  TRACK 01 ")
        self.assertEqual(self.values("key"), [song.name])
        lib.setQuery("ultima")
        self.assertEqual(self.values("mediaKind"), ["video"])
        self.assertEqual(self.values("fileSize"), [6])
        (artwork,) = self.values("artwork")
        self.assertTrue(self.assets.owns(artwork))
        self.assertEqual(artwork, self.assets.url(str(video), "video", generation=video.stat().st_mtime_ns))
        lib.play(song.name)
        self.assertFalse(self.player.selecting)
        lib.play(video.name)
        wait_for_signal(self.player.trackChanged)
        self.assertEqual(self.player.count, 1)
        self.assertEqual(self.player.property("current")["key"], video.name)
        transport = require_type(self.player.findChild(Transport), Transport)
        self.assertEqual(transport.commands[-1]["path"], str(video))

    def test_selection_is_visible_only_and_cannot_outlive_confirmation_context(self):
        song = self.file("song.mp3", "Song")
        video = self.file("movie.mp4", "Movie")
        self.open_library()
        lib = self.library
        changes = QSignalSpy(self.rows.dataChanged)
        resets = QSignalSpy(self.rows.modelReset)
        lib.toggle(video.name)
        self.assertEqual(resets.count(), 0)
        self.assertEqual(changes.at(0)[2], [self.roles["selected"]])
        self.assertEqual(lib.prepareDelete(), 1)
        lib.cancelDelete()
        lib.confirmDelete()
        lib.toggleVisible()
        self.assertTrue(lib.allVisibleSelected)
        self.assertEqual(lib.selectedSize, 10)
        self.assertEqual(lib.prepareDelete(), 2)
        lib.setFilter("audio")
        lib.confirmDelete()
        lib.toggle(video.name)
        self.assertEqual(lib.selectedCount, 0)
        lib.toggleVisible()
        lib.setQuery("song")
        self.assertEqual(lib.prepareDelete(), 0)
        self.assertFalse(self.shared.tasks.running)
        self.assertTrue(video.exists() and song.exists())
        lib.toggleVisible()
        self.assertEqual(lib.prepareDelete(), 1)
        finished = QSignalSpy(lib.deletionFinished)
        lib.confirmDelete()
        lib.confirmDelete()
        lib.setQuery("")
        lib.setFilter("all")
        lib.clearSelection()
        self.assertEqual((lib.query, lib.mediaFilter, lib.selectedCount), ("song", "audio", 1))
        self.wait()
        self.assertEqual(finished.count(), 1)
        self.assertEqual(finished.at(0), [1, 0])
        self.assertFalse(song.exists())
        self.assertTrue(video.exists())
        self.assertEqual((lib.visibleCount, lib.totalCount, lib.selectedSize), (0, 1, 0))

    def test_leaving_during_failed_deletion_does_not_restore_a_hidden_selection(self):
        path = self.file("busy.mp4", "Playing")
        self.open_library()
        lease = PlaybackLease()
        self.addCleanup(lease.release)
        lease.acquire(self.catalog, str(path))
        self.library.toggle(path.name)
        self.library.prepareDelete()
        self.library.confirmDelete()
        self.library.setActive(False)
        self.wait()
        self.library.setActive(True)
        self.wait()
        self.assertEqual(self.library.visibleCount, 1)
        self.assertEqual(self.library.selectedCount, 0)

    def test_partial_deletion_respects_lease_and_replacement_and_notifies_once_per_batch(self):
        playing = self.file("a.mp3", "Playing")
        replaced = self.file("b.mp4", "Changed")
        others = [self.file(name, "Remove") for name in ("c.mp3", "d.mp4")]
        self.open_library()
        lib = self.library
        lib.toggleVisible()
        self.assertEqual(lib.prepareDelete(), 4)
        replaced.write_bytes(b"replacement")
        lease = PlaybackLease()
        self.addCleanup(lease.release)
        lease.acquire(self.catalog, str(playing))
        finished = QSignalSpy(lib.deletionFinished)
        batches = QSignalSpy(self.shared.batchRemoved)
        lib.confirmDelete()
        self.wait()
        self.assertEqual(finished.at(0), [2, 2])
        self.assertFalse(lib.failed)
        self.assertEqual(batches.count(), 1)
        self.assertEqual(batches.at(0)[0], frozenset(map(str, others)))
        self.assertEqual(replaced.read_bytes(), b"replacement")
        self.assertEqual(lib.selectedCount, 1)
        self.assertEqual(
            dict(zip(self.values("key"), self.values("selected"), strict=True)),
            {playing.name: True, replaced.name: False},
        )
        lease.release()
        self.assertEqual(lib.prepareDelete(), 1)
        lib.confirmDelete()
        self.wait()
        self.assertEqual(finished.at(1), [1, 0])
        self.assertEqual(self.values("key"), [replaced.name])

    def test_image_policy_respects_pins_and_settings_removal_updates_library(self):
        images = PublicationAssetStore(self.database)
        with images.lease() as lease:
            path, digest = lease.publish("cover.png", b"illustration", title="Picture")
            self.open_library(images=True)
            lib = self.library
            self.assertTrue(lib.includesImages)
            lib.setFilter("image")
            self.assertEqual(self.values("key"), ["image:" + digest])
            lib.toggleVisible()
            self.assertEqual(lib.prepareDelete(), 1)
            finished = QSignalSpy(lib.deletionFinished)
            lib.confirmDelete()
            self.wait()
            self.assertEqual(finished.at(0), [0, 1])
            self.assertEqual(lib.selectedCount, 1)
            self.assertTrue(Path(path).is_file())
        self.shared.remove("image:" + digest)
        self.wait()
        self.assertFalse(Path(path).exists())
        self.assertEqual((lib.visibleCount, lib.selectedCount, lib.imageCount), (0, 0, 0))

    def test_only_active_completion_events_update_rows_without_an_inventory_rescan(self):
        first = self.file("b.mp3", "Beta")
        self.open_library(active=False)
        lib = self.library
        ready = self.downloads.changed
        ready.emit("url", "ready", 1.0, str(first), "")
        self.assertFalse(self.shared.tasks.running)
        lib.setActive(True)
        self.wait()
        lib.toggle(first.name)
        resets = QSignalSpy(self.rows.modelReset)
        second = self.file("a.mp4", "Alpha")
        third = self.file("c.mp3", "Gamma")
        with patch("solin.core.media.cache.list_cached_media", wraps=list_cached_media) as scan:
            ready.emit("url", "downloading", 0.5, str(second), "")
            ready.emit("url", "error", 0.0, "", "")
            self.assertFalse(self.shared.tasks.running)
            for path in (second, third, second):
                ready.emit("alias", "ready", 1.0, str(path), "")
            self.wait()
            scan.assert_not_called()
        self.assertEqual(resets.count(), 0)
        self.assertEqual(self.values("title"), ["Alpha", "Beta", "Gamma"])
        self.assertEqual(self.values("selected"), [False, True, False])
        self.assertEqual((lib.videoCount, lib.audioCount, lib.totalSize), (1, 2, 15))
        lib.setActive(False)
        late = self.file("later.mp4", "Later")
        ready.emit("url", "ready", 1.0, str(late), "")
        self.assertFalse(self.shared.tasks.running)
        lib.setActive(True)
        self.wait()
        self.assertEqual(lib.totalCount, 4)

    def test_completion_during_scan_is_not_lost_and_retirement_ignores_late_results(self):
        self.open_library(active=False)
        entered, release = Event(), Event()
        self.addCleanup(release.set)

        def paused(database, cancelled):
            items = list_cached_media(database, cancelled)
            entered.set()
            release.wait(5)
            return items

        with patch("solin.core.media.cache.list_cached_media", paused):
            self.library.setActive(True)
            self.assertTrue(entered.wait(5))
            target = self.file("later.mp4", "Later")
            self.downloads.changed.emit("url", "ready", 1.0, str(target), "")
            release.set()
            self.wait()
            self.assertEqual(self.values("key"), [target.name])
            entered.clear()
            release.clear()
            self.library.refresh()
            self.assertTrue(entered.wait(5))
            changes = QSignalSpy(self.library.changed)
            self.library.close()
            self.shared.close()
            release.set()
            self.wait()
            self.assertEqual(changes.count(), 0)

    def test_reopening_during_a_scan_refreshes_completions_missed_while_hidden(self):
        self.open_library(active=False)
        entered, release = Event(), Event()
        self.addCleanup(release.set)

        def paused(database, cancelled):
            items = list_cached_media(database, cancelled)
            entered.set()
            release.wait(5)
            return items

        with patch("solin.core.media.cache.list_cached_media", paused):
            self.library.setActive(True)
            self.assertTrue(entered.wait(5))
            self.library.setActive(False)
            target = self.file("new.mp4", "New")
            self.downloads.changed.emit("url", "ready", 1.0, str(target), "")
            self.library.setActive(True)
            release.set()
            self.wait()
        self.assertEqual(self.values("key"), [target.name])

    def test_catalog_failure_after_unlink_still_invalidates_consumers(self):
        target = self.file("clip.mp4", "Clip")
        self.open_library()
        self.library.toggleVisible()
        self.assertEqual(self.library.prepareDelete(), 1)
        removed = QSignalSpy(self.shared.batchRemoved)
        with patch.object(MediaCatalog, "forget", side_effect=sqlite3.OperationalError):
            self.library.confirmDelete()
            self.wait()
        self.assertFalse(target.exists())
        self.assertEqual(self.library.totalCount, 0)
        self.assertEqual(removed.count(), 1)
        self.assertEqual(removed.at(0), [frozenset({str(target)})])

    def test_failed_scan_retries_without_losing_files(self):
        file = self.file("clip.mp4", "Clip")
        self.open_library()
        with patch("solin.core.media.cache.list_cached_media", side_effect=PermissionError):
            self.library.refresh()
            self.wait()
        self.assertTrue(self.library.failed)
        self.assertEqual(self.values("key"), [file.name])
        file.unlink()
        self.library.refresh()
        self.wait()
        self.assertFalse(self.library.failed)
        self.assertEqual(self.library.totalCount, 0)
