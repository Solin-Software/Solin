"""Catalog lifetime, language isolation and selection against disposable profile databases."""

import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from threading import Event, get_ident
from time import time
from unittest.mock import patch

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QGuiApplication

from solin.core.jw import languages, music
from solin.core.jw.language_catalog import LanguageCatalog
from solin.core.jw.music import MusicCollection, MusicKey, MusicTrack, MusicVariant
from solin.core.media.catalog import MediaCatalog, download_path
from solin.core.media.downloads import DownloadService
from solin.features.music import catalog, service, storage
from solin.features.music.catalog import Section, Snapshot
from solin.features.music.service import MusicLibrary
from solin.features.music.storage import Edition
from solin.features.profiles import schema
from solin.features.profiles.model import Options, ProfileData
from solin.features.profiles.preferences import Preferences
from tests.support.media_http import Resource, origin
from tests.support.qt import owned
from tests.support.signals import wait_until
from tests.support.storage import create_database

VIDEO = Section.VIDEO.key("E", False)


def collection(key: MusicKey, host: str = "https://example.org") -> MusicCollection:
    tracks = []
    for number in (1, 2):
        heights = (480, 720, 1080) if key.video else (0,)
        files = tuple(MusicVariant(h, f"{host}/{number}-{h}.mp4") for h in heights)
        tracks.append(MusicTrack(f"id-{number}", f"Song {number}", 30123, number, "", files))
    return MusicCollection(key, key.language, tuple(tracks))


class _Probe(QObject):
    started = Signal()


class MusicTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.database = create_database(root)
        self.owner = owned(self, QObject())
        self.settings = Preferences(ProfileData(Options(language="en_US")), self.owner)
        self.languages = LanguageCatalog(root, self.owner)
        self.downloads = DownloadService(self.database, self.owner)
        self.library = MusicLibrary(self.database, self.settings, self.languages, self.downloads, self.owner)
        self.addCleanup(self.languages.tasks.shutdown)
        self.addCleanup(self.downloads.shutdown)
        self.addCleanup(self.library.tasks.shutdown)
        self.addCleanup(self.library.close)
        self.fetch = self.enterContext(patch.object(music, "fetch_music", side_effect=collection))
        self.lang = self.enterContext(
            patch.object(
                languages, "load", return_value=languages.Catalog([{"code": "ASL"}], frozenset({"ASL"}))
            )
        )

    def wait(self):
        for tasks in (self.languages.tasks, self.library.tasks):
            self.assertTrue(wait_until(tasks.idle, lambda group=tasks: not group.running))

    def snapshot(self, section=Section.VIDEO) -> Snapshot:
        current = self.library.snapshot(section)
        assert current is not None
        return current

    def test_expiry_while_open_and_manual_refresh_during_warm_start(self):
        now = time()
        clock = self.enterContext(patch.object(service, "time", return_value=now))
        self.enterContext(patch.object(catalog, "time", clock))
        for section in Section:
            storage.save(self.database, Edition(collection(section.key("E", False)), now), Event())
        self.library.start()
        self.library.refresh(Section.VIDEO)
        self.library.refresh(Section.VIDEO)
        self.wait()
        self.fetch.assert_called_once_with(VIDEO)
        self.fetch.reset_mock()
        clock.return_value = now + catalog.LIFETIME - 1
        self.library._check_due()
        self.assertFalse(self.library.tasks.running)
        clock.return_value += 1
        self.library._check_due()
        self.wait()
        self.assertCountEqual(
            [c.args[0] for c in self.fetch.call_args_list], [s.key("E", False) for s in Section]
        )

    def test_manual_request_during_language_lookup_refreshes_only_requested_section(self):
        self.settings.setMediaLanguage("ASL")
        video = Section.VIDEO.key("ASL", True)
        for key in (video, Section.CLIPS.key("ASL", True)):
            storage.save(self.database, Edition(collection(key), time()), Event())
        self.library.start()
        self.library.refresh(Section.VIDEO)
        self.wait()
        self.fetch.assert_called_once_with(video)

    def test_offline_explicit_spoken_language_can_use_local_interface_fallback(self):
        self.lang.return_value = None
        self.settings.setMediaLanguage("T")
        saved = Edition(collection(VIDEO), time())
        storage.save(self.database, saved, Event())
        self.fetch.side_effect = OSError("Offline")
        self.library.start()
        self.wait()
        self.assertTrue(self.snapshot().fallback)
        self.assertEqual(self.snapshot().edition, saved)
        self.assertIsNone(storage.read(self.database, self.snapshot().requested))

    def test_unavailable_sign_language_uses_labeled_fallback_without_audio_mode(self):
        self.settings.setMediaLanguage("ASL")

        def fetch(key):
            if key.is_sign_language:
                raise ValueError("unavailable")
            return collection(key)

        self.fetch.side_effect = fetch
        self.library.start()
        self.assertIsNone(self.library.available_sections)
        self.wait()
        self.assertEqual(self.library.available_sections, (Section.VIDEO, Section.CLIPS))
        self.assertIsNone(self.library.snapshot(Section.AUDIO))
        self.assertFalse(self.library.download_all(Section.AUDIO, owner="dialog"))
        self.assertFalse(self.downloads.running)
        for section in (Section.VIDEO, Section.CLIPS):
            state = self.snapshot(section)
            self.assertTrue(state.fallback)
            self.assertEqual(state.requested.language, "ASL")
            self.assertEqual(state.collection, collection(section.key("E", False)))
            self.assertIsNone(storage.read(self.database, state.requested))
        self.fetch.side_effect = collection
        self.library.refresh()
        self.wait()
        self.assertFalse(self.snapshot().fallback)
        self.assertTrue(self.snapshot(Section.CLIPS).requested.video)

    def test_stale_signs_remain_available_during_and_after_offline_refresh(self):
        key = Section.VIDEO.key("ASL", True)
        saved = Edition(collection(key), time() - catalog.LIFETIME)
        storage.save(self.database, saved, Event())
        self.settings.setMediaLanguage("ASL")
        self.lang.return_value = None
        self.fetch.side_effect = OSError("Offline")
        observed = []
        self.library.changed.connect(lambda section, state: observed.append((section, state)))
        self.library.start()
        self.wait()
        self.assertIn((Section.VIDEO, Snapshot(key, saved, refreshing=True)), observed)
        self.assertEqual(self.snapshot().edition, saved)
        self.assertFalse(self.snapshot().fallback)
        self.assertEqual(storage.read(self.database, key), saved)
        self.assertNotIn(VIDEO, [call.args[0] for call in self.fetch.call_args_list])

    def test_abort_preserves_prior_edition_and_variant_order(self):
        original = Edition(collection(VIDEO), time())
        storage.save(self.database, original, Event())
        duplicate = replace(original.collection, tracks=original.collection.tracks[:1] * 2)
        with self.assertRaises(sqlite3.IntegrityError):
            storage.save(self.database, Edition(duplicate, time()), Event())
        self.assertEqual(storage.read(self.database, VIDEO), original)

    def test_language_change_during_fetch_discards_late_result(self):
        gate = Event()
        self.addCleanup(gate.set)
        threads = set()
        probe = _Probe(self.owner)

        def fetch(key):
            threads.add(get_ident())
            if key == VIDEO:
                probe.started.emit()
                gate.wait(5)
            return collection(key)

        self.fetch.side_effect = fetch
        self.library.start()
        self.assertTrue(wait_until(probe.started, None))
        self.settings.setMediaLanguage("ASL")
        gate.set()
        self.wait()
        self.assertNotIn(get_ident(), threads)
        self.assertEqual(self.snapshot().requested.language, "ASL")
        self.assertIsNone(storage.read(self.database, VIDEO))

    def test_upgrade_restores_only_unambiguous_song_titles_without_touching_files(self):
        songs = collection(VIDEO)
        storage.save(self.database, Edition(songs, time()), Event())
        media = MediaCatalog(self.database)
        media.downloads.mkdir(exist_ok=True)
        first, other = songs.tracks
        files = [
            (first.variants[0].url, first.title, "1. Song 1"),
            (first.variants[1].url, "Custom title", "Custom title"),
            (other.variants[0].url, "2. Song 2", "2. Song 2"),
            ("https://example.org/unrelated.mp4", other.title, other.title),
        ]
        for url, title, _ in files:
            path = download_path(media.downloads, url)
            path.write_bytes(b"video")
            media.record_download(path, 5, url, title=title)
        with media.connect() as db:
            db.execute("PRAGMA user_version=22")
            schema.initialize(db)
        self.assertEqual(
            {entry.url: entry.title for entry in media.entries("download")},
            {url: expected for url, _, expected in files},
        )
        self.assertTrue(
            all(download_path(media.downloads, url).read_bytes() == b"video" for url, _, _ in files)
        )

    def test_download_uses_new_preference_without_changing_cached_files(self):
        files = {
            "/1-720.mp4": Resource(b"first"),
            "/1-1080.mp4": Resource(b"hd"),
            "/2-1080.mp4": Resource(b"other"),
        }
        host = self.enterContext(origin(files))
        self.fetch.side_effect = lambda key: collection(key, host)
        self.library.start()
        self.wait()
        self.assertEqual(self.library.available_sections, tuple(Section))
        self.assertTrue(self.library.download(Section.VIDEO, "id-1", owner="dialog"))
        self.assertTrue(wait_until(self.downloads.idle, lambda: not self.downloads.running))
        self.settings.setVideoQuality(1080)
        self.assertTrue(self.library.download_all(Section.VIDEO, owner="library"))
        self.assertTrue(wait_until(self.downloads.idle, lambda: not self.downloads.running))
        self.assertEqual(self.fetch.call_count, 3)
        entries = MediaCatalog(self.database).entries("download")
        self.assertCountEqual([e.url for e in entries], [host + path for path in files])
        self.assertCountEqual([e.title for e in entries], ["1. Song 1", "1. Song 1", "2. Song 2"])
