"""Video catalog loading, persistence and projection against disposable profile databases."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from threading import Event, get_ident
from unittest.mock import patch

from PySide6.QtCore import QObject
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QAbstractItemModelTester, QSignalSpy

from solin.core.jw import videos
from solin.core.media.assets.service import MediaAssetService
from solin.features.profiles import schema
from solin.features.profiles.model import Options, ProfileData
from solin.features.profiles.preferences import Preferences
from solin.features.videos import catalog, storage
from solin.features.videos.presenter import VideoPicker
from solin.features.videos.service import VideoLibrary
from tests.support.jw_videos import Provider, media
from tests.support.qml import qml
from tests.support.qt import owned
from tests.support.signals import wait_until
from tests.support.storage import create_database

DESCRIBED = videos.AUDIO_DESCRIPTIONS
NOW = 1_800_000_000.0


class VideoLibraryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.database = create_database(self.root)
        self.provider = Provider(
            {
                "VODStudio": [media(1), media(4, "Café com Jeová")],
                "VODFamily": [media(2), media(4, "Café com Jeová")],
                DESCRIBED: [media(3, "Described")],
            },
            latest=[media(4, "Café com Jeová")],
        )
        self.read = self.enterContext(patch.object(videos, "read_json", side_effect=self.provider))
        self.clock = self.enterContext(patch("solin.features.videos.service.time", return_value=NOW))
        self.enterContext(patch("solin.features.videos.renewal.time", side_effect=lambda: self.clock()))
        self.open_session()

    def open_session(self):
        self.owner = owned(self, QObject())
        self.settings = Preferences(
            ProfileData(Options(language="en_US", media_language="E", video_quality=480)), self.owner
        )
        self.library = VideoLibrary(self.database, self.settings, self.owner)
        assets = MediaAssetService(None)
        self.addCleanup(assets.shutdown)
        self.picker = qml(VideoPicker(self.library, self.settings, assets, self.owner))
        self.tester = QAbstractItemModelTester(
            self.picker.rows, QAbstractItemModelTester.FailureReportingMode.Fatal, self.owner
        )
        self.addCleanup(self.library.tasks.shutdown)
        self.addCleanup(self.library.close)

    def settle(self):
        self.assertTrue(wait_until(self.library.tasks.idle, lambda: not self.library.tasks.running))
        self.assertFalse(self.library.refreshing)

    def load(self):
        self.picker.open()
        self.settle()

    def titles(self):
        rows = self.picker.rows
        return [rows.data(rows.index(row)) for row in range(rows.rowCount())]

    def test_nothing_loads_before_opening_and_a_complete_catalog_needs_no_network(self):
        self.assertFalse(self.library.tasks.running)
        self.load()
        self.assertEqual(
            self.provider.requested(),
            sorted(["LatestVideos", "VideoOnDemand", "VODStudio", "VODFamily", DESCRIBED]),
        )
        self.assertEqual(self.titles(), ["Café com Jeová", "Video 2", "Video 1"])
        self.assertEqual((self.library.completed, self.library.total), (3, 3))
        self.assertEqual(self.picker.error, "")

        self.open_session()
        self.load()
        self.assertEqual(self.titles(), ["Café com Jeová", "Video 2", "Video 1"])
        self.assertFalse(self.provider.requested())

    def test_requests_run_on_workers(self):
        threads = set()

        def read(url):
            threads.add(get_ident())
            return self.provider(url)

        self.read.side_effect = read
        self.load()
        self.assertNotIn(get_ident(), threads)

    def test_latest_videos_and_finished_sections_show_while_another_is_still_loading(self):
        release = Event()
        self.addCleanup(release.set)

        def read(url):
            if "VODFamily" in url:
                release.wait(5)
            return self.provider(url)

        self.read.side_effect = read
        resets = QSignalSpy(self.picker.rows.modelReset)
        self.picker.open()
        self.assertTrue(self.picker.loading)
        self.assertTrue(wait_until(self.library.changed, lambda: self.library.completed == 2))
        self.assertEqual(self.titles(), ["Café com Jeová", "Video 1"])
        self.assertTrue(self.picker.refreshing)
        self.assertFalse(self.picker.loading)
        self.assertAlmostEqual(self.picker.progress, 2 / 3)
        release.set()
        self.settle()
        self.assertEqual(self.titles(), ["Café com Jeová", "Video 2", "Video 1"])
        self.assertFalse(resets.count())

    def test_interrupted_download_resumes_only_the_missing_sections(self):
        self.provider.failing = {"VODFamily"}
        self.load()
        self.assertEqual(self.picker.error, "network")
        self.assertEqual(self.titles(), ["Café com Jeová", "Video 1"])
        self.provider.requested()

        self.provider.failing = set()
        self.open_session()
        self.load()
        self.assertEqual(self.provider.requested(), ["LatestVideos", "VODFamily", "VideoOnDemand"])
        self.assertEqual(self.picker.error, "")
        self.assertEqual(len(self.titles()), 3)

    def test_expired_sections_stay_visible_when_the_network_is_unavailable(self):
        self.load()
        self.provider.failing = {"VideoOnDemand", "LatestVideos"}
        for now in (NOW + catalog.LIFETIME, NOW - 1):
            self.clock.return_value = now
            self.load()
            self.assertEqual(self.picker.error, "network")
            self.assertEqual(len(self.titles()), 3)

    def test_refresh_applies_additions_changes_and_removals_without_a_reset(self):
        self.load()
        self.provider.sections = {
            "VODStudio": [media(1, "Renamed"), media(5)],
            "VODNew": [media(2, files=media(9)["files"])],
        }
        resets = QSignalSpy(self.picker.rows.modelReset)
        self.provider.latest = []
        self.picker.refresh()
        self.picker.refresh()
        self.settle()
        self.assertEqual(self.provider.requested().count("VODStudio"), 2)
        # The previous latest list remains available if the provider returns none.
        self.assertEqual(self.titles(), ["Video 5", "Café com Jeová", "Video 2", "Renamed"])
        self.assertFalse(resets.count())
        self.assertTrue(self.picker.node("pub-demo_E_2_VIDEO").path.endswith("9-480.mp4"))
        self.assertEqual([s["key"] for s in self.picker.sections], ["VODStudio", "VODNew"])
        saved = storage.read(self.database, "E", Event())
        self.assertEqual([e.section.key for e in saved], ["VODStudio", "VODNew"])

    def test_missing_continuation_preserves_saved_videos_and_refresh_time(self):
        self.load()
        before = storage.read(self.database, "E", Event())
        self.clock.return_value = NOW + catalog.LIFETIME

        def read(url):
            if "/VODStudio?" in url:
                if "offset=" in url:
                    return {}
                return {
                    "category": {"media": [media(6)]},
                    "pagination": {"totalCount": 2, "offset": 0},
                }
            return self.provider(url)

        self.read.side_effect = read
        self.picker.refresh()
        self.settle()
        saved = storage.read(self.database, "E", Event())
        self.assertEqual(self.picker.error, "unavailable")
        self.assertEqual(saved[0], before[0])
        self.assertFalse(saved[0].fresh(self.clock()))

    def test_an_empty_reply_never_replaces_a_usable_section(self):
        self.load()
        self.provider.sections["VODStudio"] = []
        self.picker.refresh()
        self.settle()
        self.assertEqual(self.picker.error, "unavailable")
        self.assertEqual(len(self.titles()), 3)

    def test_language_change_discards_late_results_and_waits_for_the_next_open(self):
        entered, release = Event(), Event()
        self.addCleanup(release.set)

        def read(url):
            if "/E/VODStudio" in url:
                entered.set()
                release.wait(5)
            return self.provider(url)

        self.read.side_effect = read
        self.picker.open()
        self.assertTrue(wait_until(self.library.changed, entered.is_set))
        self.provider.sections = {"VODStudio": [media(7, "Outro idioma")]}
        self.provider.latest = []
        self.settings.setMediaLanguage("T")
        self.assertEqual(self.titles(), [])
        release.set()
        self.settle()
        self.assertEqual((self.library.language, self.titles()), ("T", ["Outro idioma"]))

        self.picker.release()
        self.provider.requested()
        self.settings.setMediaLanguage("E")
        self.assertFalse(self.library.tasks.running)
        self.assertEqual(self.titles(), [])
        self.assertFalse(self.provider.requested())

    def test_a_language_without_videos_reports_an_error_and_can_retry(self):
        sections, self.provider.sections, self.provider.latest = self.provider.sections, {}, []
        self.load()
        self.assertEqual((self.picker.error, self.picker.totalCount), ("unavailable", 0))
        self.provider.sections = sections
        self.picker.refresh()
        self.settle()
        self.assertEqual((self.picker.error, self.picker.totalCount), ("", 3))

    def test_storage_failure_keeps_the_download_usable_in_this_session(self):
        with patch.object(storage, "save_section", side_effect=sqlite3.OperationalError("full")):
            self.load()
        self.assertEqual(self.picker.error, "storage")
        self.assertEqual(len(self.titles()), 3)

    def test_search_matches_every_term_without_accents_inside_the_selected_category(self):
        self.load()
        self.picker.setQuery("  JEOVA cafe ")
        self.assertEqual(self.titles(), ["Café com Jeová"])
        self.picker.setQuery("described")
        self.assertEqual(self.titles(), [])
        self.picker.setSection(DESCRIBED)
        self.assertEqual(self.titles(), ["Described"])
        self.picker.setSection("Unknown")
        self.assertEqual(self.picker.section, DESCRIBED)
        self.picker.open()
        self.assertEqual((self.picker.section, self.picker.query, len(self.titles())), ("", "", 3))

    def test_a_selected_category_removed_by_the_provider_returns_to_all_videos(self):
        self.load()
        self.picker.setSection("VODFamily")
        del self.provider.sections["VODFamily"]
        self.provider.sections["VODStudio"].append(media(2))
        self.picker.refresh()
        self.settle()
        self.assertEqual((self.picker.section, len(self.titles())), ("", 3))

    def test_selection_keeps_portable_identity_and_preferred_quality(self):
        issue = media(8, naturalKey="pub-jwb_E_202601_3_VIDEO")
        document = media(9, naturalKey="docid-1102023301_E_x_VIDEO")
        self.provider.sections["VODStudio"] += [issue, document]
        self.load()
        node = self.picker.node("pub-jwb_E_202601_3_VIDEO")
        details = node.details
        self.assertEqual((details.key_symbol, details.issue_tag, details.track), ("jwb", 20260100, 3))
        self.assertEqual((details.language, details.meps_language), ("E", 0))
        self.assertTrue(node.path.endswith("8-480.mp4"))
        self.assertEqual((node.media_type, node.duration), ("video", 61400))
        details = self.picker.node("docid-1102023301_E_x_VIDEO").details
        self.assertEqual((details.key_symbol, details.doc_id, details.track), ("", 1102023301, 0))
        self.assertIsNone(self.picker.node("missing"))
        self.library.close()
        self.picker.close()
        self.assertIsNone(self.picker.node("pub-jwb_E_202601_3_VIDEO"))

    def test_cancelled_write_keeps_the_saved_edition(self):
        self.load()
        before = storage.read(self.database, "E", Event())
        stop = Event()
        stop.set()
        storage.save_index(self.database, "E", (), stop)
        storage.save_section(self.database, "E", catalog.Edition(before[0].section, (), 5.0), stop)
        self.assertEqual(storage.read(self.database, "E", Event()), before)

    def test_previous_schema_gains_an_empty_catalog(self):
        with closing(sqlite3.connect(self.database)) as db:
            for table in ("video_files", "video_items", "video_sections"):
                db.execute(f"DROP TABLE {table}")
            db.execute("PRAGMA user_version=35")
            db.commit()
        create_database(self.root)
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], schema._VERSION)
        self.assertEqual(storage.read(self.database, "E", Event()), ())
        self.load()
        self.assertEqual(len(self.titles()), 3)
