"""Run a profile with a controlled wall clock and no window or external audio device."""

from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import get_ident
from unittest import TestCase
from unittest.mock import patch

from PySide6.QtCore import QObject
from PySide6.QtGui import QGuiApplication, QImage

from solin.core.jw.language_catalog import LanguageCatalog
from solin.core.jw.music import MusicCollection, MusicTrack, MusicVariant
from solin.core.media.assets.service import MediaAssetService
from solin.core.media.catalog import MediaCatalog
from solin.core.media.downloads import DownloadService
from solin.features.background_songs.service import BackgroundSongs
from solin.features.meetings.model import Meeting, Schedule
from solin.features.meetings.weeks import MeetingWeeks
from solin.features.music.catalog import Section, Snapshot
from solin.features.music.service import MusicLibrary
from solin.features.music.storage import Edition
from solin.features.playback.presenter import Playback
from solin.features.profiles.model import BackgroundSongOptions, Options, ProfileData
from solin.features.profiles.preferences import Preferences
from tests.support.playback import Transport, simulate_playback, start_playback
from tests.support.qml import require_type
from tests.support.qt import owned
from tests.support.signals import wait_until
from tests.support.storage import create_database

START = datetime(2026, 6, 7, 19)
MEETING = Schedule(weekend=Meeting(0, "19:00"))
AUDIO = Section.AUDIO.key("E", False)
URLS = tuple(f"https://example.org/{number}.mp3" for number in range(1, 5))


def edition(language: str = "E") -> Edition:
    tracks = tuple(
        MusicTrack(str(i), "Title", 1000, i, "", (MusicVariant(0, url),)) for i, url in enumerate(URLS, 1)
    )
    return Edition(MusicCollection(Section.AUDIO.key(language, False), "Songs", tracks), 1)


class BackgroundSongTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        simulate_playback(self)
        root = Path(self.enterContext(TemporaryDirectory()))
        db = create_database(root)
        owner = owned(self, QObject())
        self.now = START - timedelta(hours=12)
        self.settings = Preferences(
            ProfileData(
                Options(language="pt_BR"), MEETING, background_song=BackgroundSongOptions(enabled=True)
            ),
            owner,
        )
        languages = LanguageCatalog(root, owner)
        downloads = DownloadService(db, owner)
        self.addCleanup(downloads.shutdown)
        self.music = MusicLibrary(db, self.settings, languages, downloads, owner)
        self.addCleanup(self.music.tasks.shutdown)
        self.addCleanup(self.music.close)
        self.snapshot: Snapshot | None = Snapshot(AUDIO, edition())
        self.sections: tuple[Section, ...] | None = (Section.VIDEO, Section.AUDIO, Section.CLIPS)
        self.enterContext(patch.object(self.music, "snapshot", side_effect=lambda _: self.snapshot))
        self.enterContext(patch.object(MusicLibrary, "available_sections", property(lambda _: self.sections)))
        self.catalog = MediaCatalog(db)
        assets = MediaAssetService(None)
        self.addCleanup(assets.close)
        self.player = Playback(self.settings, owner, assets)
        self.addCleanup(self.player.wait_for_shutdown)
        self.addCleanup(self.player.shutdown)
        self.transport = require_type(self.player.engine, Transport)
        self.calls = self.transport.background_commands
        self.songs = BackgroundSongs(
            self.settings,
            self.music,
            self.catalog,
            self.player,
            MeetingWeeks(owner),
            owner,
            now=lambda: self.now,
        )
        self.addCleanup(self.songs.tasks.shutdown)
        self.addCleanup(self.songs.close)
        self.stops: list[str] = []
        self.songs.scheduledStopStarted.connect(self.stops.append)

    def report(self, state: str) -> None:
        self.transport.backgroundChanged.emit(self.calls[-1]["serial"], state)

    def advance(self, before_start: float) -> None:
        self.now = START - timedelta(seconds=before_start)
        self.songs.refresh()

    def test_schedule_starts_all_day_and_fades_once_before_cutoff(self):
        self.songs.start()
        self.assertTrue(self.songs.requested)
        self.assertEqual(self.calls[-1]["volume"], 0.25)
        self.assertIn("18:59:10", str(self.songs.stopTime))
        self.assertFalse(self.player.hasSession)
        self.report("playing")
        self.advance(55.001)
        self.assertFalse(self.stops)
        self.advance(55)
        self.assertEqual(self.calls[-1]["fade_ms"], 5000)
        self.assertEqual(self.songs.status, "stopping")
        self.report("stopped")
        self.advance(52)
        self.advance(50)
        self.assertEqual(len(self.stops), 1)
        self.assertFalse(self.songs.execute("background.start"))
        self.advance(0)
        self.assertTrue(self.songs.execute("background.start"))
        self.assertEqual(len(self.calls), 3)

    def test_late_catalog_inside_fade_uses_remaining_budget(self):
        self.snapshot = Snapshot(AUDIO, None, refreshing=True)
        self.now = START - timedelta(seconds=54)
        self.songs.start()
        self.now += timedelta(seconds=1)
        self.snapshot = Snapshot(AUDIO, edition())
        self.music.changed.emit(Section.AUDIO, self.snapshot)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0]["fade_ms"], 3000)
        self.assertEqual(len(self.stops), 1)
        self.report("ended")
        self.assertEqual(len(self.calls), 1)

    def test_loading_does_not_reopen_after_suspend_or_trigger_zoom_late(self):
        self.snapshot = Snapshot(AUDIO, None, refreshing=True)
        self.songs.start()
        self.now = START + timedelta(minutes=5)
        self.snapshot = Snapshot(AUDIO, edition())
        self.music.changed.emit(Section.AUDIO, self.snapshot)
        self.assertFalse(self.calls)
        self.assertFalse(self.stops)
        self.assertFalse(self.songs.requested)

    def test_zero_lead_and_fade_stop_at_start(self):
        self.settings.set_background_song(stop_before_seconds=0, fade_seconds=0)
        self.songs.start()
        self.report("playing")
        self.advance(0)
        self.assertEqual(self.calls[-1]["fade_ms"], 0)
        self.assertEqual(len(self.stops), 1)

    def test_manual_stop_suppresses_one_occurrence_only(self):
        self.songs.start()
        self.report("playing")
        self.assertTrue(self.songs.execute("background.stop"))
        self.assertEqual(self.calls[-1]["fade_ms"], 5000)
        self.report("stopped")
        self.songs.refresh()
        self.assertFalse(self.songs.requested)
        self.now += timedelta(days=7)
        self.songs.refresh()
        self.assertTrue(self.songs.requested)
        self.assertFalse(self.stops)

    def test_track_cycle_and_manual_controls_ignore_stale_replies(self):
        self.settings.setSchedule({})
        self.songs.start()
        self.assertFalse(self.calls)
        self.assertTrue(self.songs.execute("background.start"))
        self.assertTrue(self.songs.execute("background.next"))
        self.transport.backgroundChanged.emit(1, "error")
        self.assertEqual(len(self.calls), 2)
        self.assertTrue(str(self.songs.trackTitle).startswith(Path(self.calls[-1]["path"]).stem + ". "))
        for _ in range(3):
            self.report("ended")
        self.assertEqual({call["path"] for call in self.calls[:4]}, set(URLS))
        self.assertNotEqual(self.calls[3]["path"], self.calls[4]["path"])
        self.songs.close()
        self.report("ended")
        self.assertEqual(self.calls[-1]["action"], "stop")
        self.assertFalse(self.songs.execute("background.start"))

    def test_foreground_ownership_is_independent_of_audio_level_and_pause(self):
        start_playback(self.player)
        self.songs.start()
        self.assertTrue(self.calls[-1]["muted"])
        self.report("playing")
        self.transport.report("playing", silent=True)
        self.transport.report("paused")
        self.player.toggle_mute()
        self.assertEqual(self.songs.status, "muted")
        self.songs.setVolume(70)
        self.assertEqual(self.calls[-1]["volume"], 0.7)
        self.report("ended")
        self.assertTrue(self.calls[-1]["muted"])
        self.report("playing")
        self.player.present("Timer", QImage(8, 8, QImage.Format.Format_RGB32), source="countdown")
        self.assertFalse(self.calls[-1]["muted"])
        start_playback(self.player)
        self.assertTrue(self.calls[-1]["muted"])
        self.advance(54)
        self.player.closeSession()
        self.assertEqual(self.calls[-1]["action"], "stop")
        self.assertEqual(self.calls[-1]["fade_ms"], 4000)

    def test_failure_prefers_cached_tracks_without_losing_streams(self):
        self.songs.start()
        first = self.calls[-1]["path"]
        cached = next(url for url in URLS if url != first)
        threads: list[int] = []

        def available(urls):
            threads.append(get_ident())
            return {cached: "local.mp3"}

        with patch.object(MediaCatalog, "cached_paths", side_effect=available):
            self.report("error")
            self.assertTrue(wait_until(self.songs.changed, lambda: len(self.calls) == 2))
        self.assertNotIn(get_ident(), threads)
        self.assertEqual(self.calls[-1]["path"], cached)
        for _ in range(2):
            self.report("playing")
            self.report("ended")
        self.assertEqual({call["path"] for call in self.calls}, set(URLS))

    def test_sidecar_loss_requires_explicit_retry(self):
        self.songs.start()
        self.report("offline")
        self.songs.refresh()
        self.assertFalse(self.songs.requested)
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(self.songs.execute("background.retry"))
        self.assertEqual(self.calls[-1]["serial"], 2)

    def test_manual_session_waits_for_language_change_without_a_meeting(self):
        self.settings.setSchedule({})
        self.songs.start()
        self.assertTrue(self.songs.execute("background.start"))
        self.report("playing")
        self.sections = None
        self.snapshot = None
        self.music.changed.emit(Section.AUDIO, None)
        self.assertEqual(self.calls[-1]["action"], "stop")
        self.assertEqual(self.songs.status, "loading")
        self.sections = tuple(Section)
        self.snapshot = Snapshot(Section.AUDIO.key("T", False), edition("T"))
        self.music.changed.emit(Section.AUDIO, self.snapshot)
        self.assertEqual(self.calls[-1]["action"], "open")
        self.assertTrue(self.songs.requested)

    def test_edition_notifications_do_not_replace_a_live_decoder(self):
        self.songs.start()
        self.snapshot = Snapshot(AUDIO, edition(), refreshing=True)
        self.music.changed.emit(Section.AUDIO, self.snapshot)
        self.assertEqual(len(self.calls), 1)
        self.snapshot = Snapshot(AUDIO, edition("T"))
        self.music.changed.emit(Section.AUDIO, self.snapshot)
        self.assertTrue(self.songs.fallbackLanguage)
        self.assertEqual(self.calls[-1]["action"], "open")
        self.snapshot = None
        self.sections = (Section.VIDEO, Section.CLIPS)
        self.music.changed.emit(Section.AUDIO, None)
        self.assertEqual(self.calls[-1]["fade_ms"], 0)
        self.assertEqual(self.songs.status, "unavailable")
        self.assertFalse(self.songs.execute("background.start"))

    def test_stop_during_retry_and_disable_cancel_pending_recovery(self):
        self.songs.start()
        self.report("error")
        self.assertTrue(self.songs.execute("background.stop"))
        self.assertTrue(wait_until(self.songs.tasks.idle, lambda: not self.songs.tasks.running))
        self.songs.refresh()
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(self.songs.execute("background.start"))
        self.songs.setEnabled(False)
        self.assertEqual(self.calls[-1]["fade_ms"], 0)
        self.report("playing")
        self.assertFalse(self.songs.playing)
