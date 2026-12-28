import sqlite3
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import cast
from uuid import UUID

from PySide6.QtCore import QObject
from PySide6.QtTest import QSignalSpy

from solin.core.jw.quality import DEFAULT_HEIGHT, HEIGHTS
from solin.features.automations.model import Automation, Binding, Rule
from solin.features.meetings.model import Meeting, Schedule
from solin.features.obs.model import ObsSettings
from solin.features.profiles.model import BackgroundSongOptions, Changes, Options, ProfileData, ZoomOptions
from solin.features.profiles.preferences import Preferences
from solin.features.profiles.repository import DuplicateName, ProfileRepository, name_key, normalize_name
from tests.support.qt import owned

SCHEDULE = Schedule(Meeting(3, "19:30"), Meeting(0, "09:00"))
DATA = ProfileData(
    Options("pt_BR", 2, 0.2, 1.25, 2, True),
    SCHEDULE,
    Automation(
        (Binding("mute", "media.mute", "F2"), Binding("pad", "media.next", "gamepad:button:1")),
        (
            Rule("b", "media_started", "F4", False),
            Rule("a", "media_started", "F3", True),
        ),
    ),
)


class ProfileRepositoryTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(directory) / "data" / "profiles.sqlite"
        self.repository = ProfileRepository(self.path)
        self.addCleanup(self.repository.close)

    def test_lazy_open_and_independent_snapshots_across_reopens(self) -> None:
        self.repository.close()
        self.assertFalse(self.path.parent.exists())
        self.assertEqual(self.repository.load_catalog(), {})
        first = self.repository.create("  São   Paulo ", DATA)
        second = self.repository.create("Lisbon", ProfileData(Options(language="en_US")))
        self.assertNotEqual(UUID(first), UUID(second))
        self.repository.rename(first, "São José")
        self.repository.close()
        self.assertEqual(self.repository.load_catalog(), {first: "São José", second: "Lisbon"})
        self.assertEqual(self.repository.load(first), DATA)
        self.assertEqual(self.repository.load(second), ProfileData(Options(language="en_US")))

    def test_monitor_snapshot_rejects_ambiguous_or_invalid_overrides(self) -> None:
        for entries in (
            (("A", "timer"), ("A", "off")),
            (("A", "media"),),
            (("A", "other"),),
            ((" ", "off"),),
        ):
            with self.subTest(entries=entries), self.assertRaises(ValueError):
                ProfileData(monitor_allocations=entries)

    def test_monitor_batch_publishes_once_and_reopens_only_for_its_profile(self) -> None:
        profile = self.repository.create("Hall")
        other = self.repository.create("Other")
        parent = QObject()
        prefs = Preferences(self.repository.load(profile), parent)
        changes = QSignalSpy(prefs.changed)
        allocations = QSignalSpy(prefs.monitorAllocationsChanged)
        panel = "Maker|Panel|A123"
        self.assertEqual(prefs.monitor_owner(panel), "media")
        self.assertFalse(prefs.set_monitor_owners((panel, " "), "off"))
        self.assertFalse(prefs.set_monitor_owners((panel,), "unknown"))
        self.assertFalse(prefs.set_monitor_owners((), "timer"))
        self.assertFalse(prefs.pending)
        self.assertTrue(prefs.set_monitor_owners((panel, "HDMI", panel), "off"))
        self.assertFalse(prefs.set_monitor_owners(("HDMI", panel), "off"))
        self.assertTrue(prefs.set_monitor_owners((panel,), "timer"))
        prefs.frozen = True
        self.assertFalse(prefs.set_monitor_owners(("HDMI",), "media"))
        self.assertEqual((changes.count(), allocations.count()), (2, 2))
        self.repository.update(profile, prefs.take_changes())
        self.repository.close()
        reopened = Preferences(self.repository.load(profile), parent)
        self.assertEqual(reopened.monitor_owner(panel), "timer")
        self.assertEqual(reopened.monitor_owner("HDMI"), "off")
        self.assertEqual(self.repository.load(other).monitor_allocations, ())
        self.assertTrue(reopened.set_monitor_owners(("HDMI", panel), "media"))
        self.repository.update(profile, reopened.take_changes())
        self.assertEqual(self.repository.load(profile), ProfileData())

    def test_monitor_updates_merge_disjoint_edits_and_reject_stale_batches_atomically(self) -> None:
        initial = ProfileData(monitor_allocations=(("A", "off"),))
        profile = self.repository.create("Hall", initial)
        other = self.enterContext(closing(ProfileRepository(self.path)))
        stale = other.load(profile)
        changed = replace(
            initial, options=Options(windowed_preview=True), monitor_allocations=(("A", "timer"),)
        )
        self.repository.update(profile, Changes(initial, changed))
        separate = replace(stale, monitor_allocations=(("A", "off"), ("B", "off")))
        other.update(profile, Changes(stale, separate))
        expected = replace(changed, monitor_allocations=(("A", "timer"), ("B", "off")))
        self.assertEqual(self.repository.load(profile), expected)
        with self.assertRaises(ValueError):
            other.update(profile, Changes(separate, ProfileData(Options(volume=0.2))))
        self.assertEqual(self.repository.load(profile), expected)

        with self.assertRaises(ValueError):
            self.repository.update(
                profile, Changes(changed, replace(changed, monitor_allocations=(("B", "timer"),)))
            )
        self.assertEqual(self.repository.load(profile), expected)

    def test_monitor_retry_includes_newer_edits_after_write_failure(self) -> None:
        profile = self.repository.create("Hall")
        parent = QObject()
        prefs = Preferences(self.repository.load(profile), parent)
        prefs.set_monitor_owners(("A", "B"), "off")
        prefs.set_windowed_preview(True)
        failed = prefs.take_changes()
        prefs.set_monitor_owners(("A",), "timer")
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""CREATE TRIGGER stop BEFORE INSERT ON monitor_allocations
                          BEGIN SELECT RAISE(FAIL, 'storage error'); END""")
            with self.assertRaises(sqlite3.IntegrityError):
                self.repository.update(profile, failed)
            self.assertFalse(self.repository.load(profile).options.windowed_preview)
            db.execute("DROP TRIGGER stop")
        prefs.restore(failed)
        self.repository.update(profile, prefs.take_changes())
        saved = self.repository.load(profile)
        self.assertTrue(saved.options.windowed_preview)
        self.assertEqual(saved.monitor_allocations, (("A", "timer"), ("B", "off")))

    def test_sharing_and_playback_preferences_notify_and_reopen_per_profile(self) -> None:
        key = self.repository.create("Hall", ProfileData(zoom=ZoomOptions(enabled=False)))
        other = self.repository.create("Other")
        prefs = Preferences(self.repository.load(key), owned(self, QObject()))
        self.assertFalse(prefs.autoShare or prefs.announceSongs or prefs.startVideosPaused)
        self.assertEqual((prefs.shareHotkey, prefs.shareX, prefs.shareY), ("", -1, -1))
        changed = QSignalSpy(prefs.changed)
        position = QSignalSpy(prefs.sharePositionChanged)
        zoom = QSignalSpy(prefs.zoomChanged)
        prefs.setAutoShare(True)
        prefs.setShareHotkey(" Ctrl+Shift+S ")
        prefs.setShareHotkey("Ctrl+Shift+S")
        prefs.setSharePosition(0, 240)
        prefs.setSharePosition(0, 240)
        prefs.setSharePosition(-1, 50)
        prefs.setSharePosition(30, -1)
        prefs.setAnnounceSongs(True)
        prefs.setStartVideosPaused(True)
        prefs.frozen = True
        prefs.setSharePosition(30, 50)
        prefs.setAutoShare(False)
        self.assertEqual((changed.count(), position.count(), zoom.count()), (5, 1, 0))
        self.assertTrue(prefs.autoShare and prefs.announceSongs and prefs.startVideosPaused)
        self.assertEqual((prefs.shareHotkey, prefs.shareX, prefs.shareY), ("Ctrl+Shift+S", 0, 240))
        self.repository.update(key, prefs.take_changes())
        self.repository.close()
        self.assertEqual(self.repository.load(key), prefs.data)
        self.assertFalse(self.repository.load(key).zoom.enabled)
        self.assertEqual(self.repository.load(other), ProfileData())

    def test_stale_position_edits_never_combine_coordinates_from_two_targets(self) -> None:
        original = ProfileData(Options(share_x=10, share_y=20))
        key = self.repository.create("Hall", original)
        first = ProfileData(replace(original.options, share_x=30, announce_songs=True))
        second = ProfileData(replace(original.options, share_y=40))
        self.repository.update(key, Changes(original, first))
        self.repository.update(key, Changes(original, second))
        self.assertEqual(self.repository.load(key).options, replace(second.options, announce_songs=True))

    def test_zoom_publishes_only_valid_effective_batches_and_keeps_newer_edits_for_retry(self) -> None:
        owner = QObject()
        prefs = Preferences(ProfileData(), owner)
        zoom = QSignalSpy(prefs.zoomChanged)
        changes = QSignalSpy(prefs.changed)
        initial = prefs.data
        self.assertTrue(prefs.set_zoom(enabled=False, monitoring=True))
        self.assertFalse(prefs.set_zoom(monitoring=True))
        self.assertFalse(prefs.set_zoom(enabled=True, dock=2))
        self.assertFalse(prefs.set_zoom(dock=True))
        self.assertFalse(prefs.set_zoom(enabled=1))
        self.assertFalse(prefs.set_zoom(unknown=True))
        prefs.frozen = True
        self.assertFalse(prefs.set_zoom(timer_integration=True))
        self.assertEqual((zoom.count(), changes.count()), (1, 1))
        self.assertEqual(prefs.data.zoom, ZoomOptions(enabled=False, monitoring=True))
        failed = prefs.take_changes()
        prefs.frozen = False
        self.assertTrue(prefs.set_zoom(dock=1))
        prefs.restore(failed)
        self.assertEqual(initial.zoom, ZoomOptions())
        expected = ZoomOptions(enabled=False, monitoring=True, dock=1)
        self.assertEqual(prefs.take_changes(), Changes(initial, ProfileData(zoom=expected)))

    def test_zoom_merges_disjoint_edits_and_reopens_per_profile(self) -> None:
        initial = ProfileData(zoom=ZoomOptions(enabled=False))
        key = self.repository.create("Hall", initial)
        other = self.repository.create("Other")
        with closing(ProfileRepository(self.path)) as second:
            stale = second.load(key)
            self.assertEqual(stale, initial)
            local = replace(initial, zoom=replace(initial.zoom, dock=1, monitoring=True))
            self.repository.update(key, Changes(initial, local))
            remote = replace(stale, zoom=replace(stale.zoom, mute_during_playback=True))
            second.update(key, Changes(stale, remote))
        self.repository.close()
        self.assertEqual(self.repository.load(key).zoom, replace(local.zoom, mute_during_playback=True))
        self.assertEqual(self.repository.load(other), ProfileData())
        with closing(sqlite3.connect(self.path)) as db, self.assertRaises(sqlite3.IntegrityError):
            db.execute("UPDATE zoom_preferences SET value = 2 WHERE setting = 'dock'")

    def test_later_schedule_edits_do_not_enable_music(self) -> None:
        owner = QObject()
        prefs = Preferences(ProfileData(), owner)
        prefs.setSchedule(SCHEDULE.as_map())
        self.assertEqual(prefs.data, ProfileData(schedule=SCHEDULE))

    def test_song_preferences_validate_atomically_and_merge_independent_writes(self) -> None:
        key = self.repository.create("Hall")
        other = self.repository.create("Other")
        owner = QObject()
        prefs = Preferences(self.repository.load(key), owner)
        songs = QSignalSpy(prefs.backgroundSongChanged)
        changes = QSignalSpy(prefs.changed)
        self.assertFalse(prefs.set_background_song(volume=25))
        self.assertFalse(prefs.set_background_song(enabled=1))
        self.assertFalse(prefs.set_background_song(volume=True))
        self.assertFalse(prefs.set_background_song(fade_seconds=-1))
        self.assertFalse(prefs.set_background_song(enabled=True, stop_before_seconds=301))
        self.assertFalse(prefs.set_background_song(unknown=1))
        self.assertFalse(prefs.set_zoom(background_song_link=1))
        prefs.frozen = True
        self.assertFalse(prefs.set_background_song(volume=0))
        self.assertEqual(prefs.data, ProfileData())
        self.assertFalse(prefs.pending)
        prefs.frozen = False
        self.assertTrue(prefs.set_background_song(enabled=True, volume=0, fade_seconds=30))
        self.assertEqual((songs.count(), changes.count()), (1, 1))
        with closing(ProfileRepository(self.path)) as second:
            stale = second.load(key)
            self.repository.update(key, prefs.take_changes())
            second.update(
                key,
                Changes(
                    stale, replace(stale, background_song=BackgroundSongOptions(stop_before_seconds=300))
                ),
            )
        self.repository.close()
        self.assertEqual(self.repository.load(key).background_song, BackgroundSongOptions(True, 0, 30, 300))
        self.assertEqual(self.repository.load(other), ProfileData())
        with closing(sqlite3.connect(self.path)) as db, self.assertRaises(sqlite3.IntegrityError):
            db.execute("UPDATE background_song_preferences SET value = 101 WHERE setting = 'volume'")

    def test_panel_sizes_accept_only_registered_panels_and_persist_per_profile(self) -> None:
        key = self.repository.create("Hall")
        other = self.repository.create("Other")
        prefs = Preferences(self.repository.load(key), owned(self, QObject()))
        changed = QSignalSpy(prefs.panelSizesChanged)
        prefs.setPanelSize("volume", 1)
        prefs.setPanelSize("layers", -1)
        self.assertEqual(changed.count(), 0)
        prefs.setPanelSize("properties", 310)
        prefs.setPanelSize("properties", 310)
        prefs.setPanelSize("sources", 270)
        self.assertEqual(changed.count(), 2)
        self.repository.update(key, prefs.take_changes())
        self.repository.close()
        self.assertEqual(
            self.repository.load(key).options, Options(properties_panel_width=310, sources_panel_width=270)
        )
        self.assertEqual(self.repository.load(other).options, Options())

    def test_browser_zoom_notifies_on_effective_changes_and_persists_per_profile(self) -> None:
        key = self.repository.create("Hall")
        other = self.repository.create("Other")
        owner = QObject()
        prefs = Preferences(self.repository.load(key), owner)
        self.assertEqual(prefs.property("browserZoom"), 1.0)
        zoom = QSignalSpy(prefs.browserZoomChanged)
        changes = QSignalSpy(prefs.changed)
        for value, expected in ((0.01, 0.25), (99.0, 5.0), (float("nan"), 1.0), (1.375, 1.375)):
            prefs.setBrowserZoom(value)
            prefs.setBrowserZoom(expected)
            self.assertEqual(prefs.property("browserZoom"), expected)
        prefs.frozen = True
        prefs.setBrowserZoom(2.0)
        self.assertEqual((zoom.count(), changes.count()), (4, 4))
        self.repository.update(key, prefs.take_changes())
        self.repository.close()
        self.assertEqual(self.repository.load(key).options.browser_zoom, 1.375)
        self.assertEqual(self.repository.load(other).options.browser_zoom, 1.0)

    def test_video_quality_notifies_once_and_reopens_only_for_its_profile(self) -> None:
        key = self.repository.create("Hall")
        other = self.repository.create("Other")
        prefs = Preferences(self.repository.load(key), owned(self, QObject()))
        quality = QSignalSpy(prefs.videoQualityChanged)
        changes = QSignalSpy(prefs.changed)
        self.assertEqual(prefs.property("videoQuality"), DEFAULT_HEIGHT)
        selected = next(height for height in HEIGHTS if height != DEFAULT_HEIGHT)
        prefs.setVideoQuality(selected)
        prefs.setVideoQuality(selected)
        prefs.setVideoQuality(0)
        prefs.frozen = True
        prefs.setVideoQuality(DEFAULT_HEIGHT)
        self.assertEqual((quality.count(), changes.count()), (1, 1))
        self.assertEqual(prefs.property("videoQuality"), selected)
        self.repository.update(key, prefs.take_changes())
        self.repository.close()
        self.assertEqual(self.repository.load(key).options.video_quality, selected)
        self.assertEqual(self.repository.load(other).options.video_quality, DEFAULT_HEIGHT)

    def test_download_sort_is_per_profile_and_survives_reopen(self):
        key = self.repository.create("First")
        other = self.repository.create("Other")
        prefs = Preferences(self.repository.load(key), owned(self, QObject()))
        self.assertFalse(prefs.set_download_sort("unknown"))
        self.assertTrue(prefs.set_download_sort("-date"))
        self.repository.update(key, prefs.take_changes())
        self.repository.close()
        self.assertEqual(self.repository.load(key).options.download_sort, "-date")
        self.assertEqual(self.repository.load(other).options.download_sort, "name")

    def test_meeting_preferences_signal_once_and_persist_per_profile_after_retry(self) -> None:
        key = self.repository.create("Hall")
        other = self.repository.create("Other")
        owner = QObject()
        prefs = Preferences(self.repository.load(key), owner)
        self.assertFalse(prefs.property("meetingsAutoDownload"))
        self.assertEqual(prefs.property("mediaLanguage"), prefs.interface_media_code)
        language = QSignalSpy(prefs.mediaLanguageChanged)
        automatic = QSignalSpy(prefs.meetingsAutoDownloadChanged)
        for _ in range(2):
            prefs.setMediaLanguage("ASL")
            prefs.setMeetingsAutoDownload(True)
        self.assertEqual((language.count(), automatic.count()), (1, 1))
        failed = prefs.take_changes()
        prefs.setMediaLanguage("T")
        prefs.restore(failed)
        self.assertTrue(prefs.pending)
        self.repository.update(key, Changes(ProfileData(), ProfileData(Options(language="pt_BR"))))
        self.repository.update(key, prefs.take_changes())
        self.repository.close()
        expected = Options(language="pt_BR", media_language="T", meetings_auto_download=True)
        self.assertEqual(self.repository.load(key).options, expected)
        self.assertEqual(self.repository.load(other), ProfileData())
        prefs.setMediaLanguage("")
        self.assertFalse(prefs.pending)
        self.assertEqual(prefs.media_code, "T")

    def test_changing_the_interface_keeps_the_effective_media_language_of_an_old_profile(self) -> None:
        owner = QObject()
        prefs = Preferences(ProfileData(Options(language="en_US")), owner)
        prefs.setLanguage("pt_BR")
        self.assertEqual(prefs.interface_media_code, "T")
        self.assertEqual(prefs.data.options.media_language, "E")
        self.assertEqual(prefs.property("mediaLanguage"), "E")

    def test_name_validation_and_uniqueness_apply_to_create_and_rename(self) -> None:
        self.assertEqual(normalize_name("  Sa\u0303o\t  Paulo "), "São Paulo")
        self.assertEqual(name_key("  Straße\u00a0Ａ"), name_key("STRASSE a"))
        first = self.repository.create("São Paulo", ProfileData(Options(volume=0.2)))
        second = self.repository.create("Porto")
        for name in ("SA\u0303O  PAULO", "  são\tpaulo "):
            with self.subTest(name=name):
                with self.assertRaises(DuplicateName):
                    self.repository.create(name, ProfileData(Options(volume=1)))
                with self.assertRaises(DuplicateName):
                    self.repository.rename(second, name)
        self.assertEqual(self.repository.load_catalog(), {first: "São Paulo", second: "Porto"})
        self.assertEqual(self.repository.load(first), ProfileData(Options(volume=0.2)))
        self.repository.rename(first, "SÃO PAULO")
        self.assertEqual(self.repository.load_catalog()[first], "SÃO PAULO")

    def test_invalid_names_leave_the_catalog_intact(self) -> None:
        name = "🌍" * 80
        profile = self.repository.create(name)
        for invalid in ("", " \n\t", "\u200b", "a\x00b", "\ud800", name + "x", cast(str, None)):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    normalize_name(invalid)
                with self.assertRaises(ValueError):
                    self.repository.create(invalid)
                with self.assertRaises(ValueError):
                    self.repository.rename(profile, invalid)
        self.assertEqual(self.repository.load_catalog(), {profile: name})

    def test_two_connections_preserve_unrelated_changes_from_stale_snapshots(self) -> None:
        key = self.repository.create("Local", DATA)
        other = self.enterContext(closing(ProfileRepository(self.path)))
        initial = other.load(key)
        louder = replace(DATA, options=replace(DATA.options, volume=0.5))
        self.repository.update(key, Changes(DATA, louder))
        other.update(
            key,
            Changes(
                initial,
                replace(
                    initial,
                    schedule=None,
                    options=replace(initial.options, loop=False),
                    automation=replace(initial.automation, rules=()),
                ),
            ),
        )
        self.assertEqual(
            self.repository.load(key),
            ProfileData(replace(louder.options, loop=False), None, replace(DATA.automation, rules=())),
        )

    def test_automation_and_obs_publish_once_and_retain_newer_edits_for_retry(self) -> None:
        key = self.repository.create("Local")
        prefs = Preferences(self.repository.load(key), owned(self, QObject()))
        changed = QSignalSpy(prefs.changed)
        automation = QSignalSpy(prefs.automationChanged)
        obs = QSignalSpy(prefs.obsChanged)
        self.assertTrue(prefs.set_automation(DATA.automation))
        self.assertFalse(prefs.set_automation(DATA.automation))
        first = prefs.take_changes()
        connection = ObsSettings(port=4466)
        self.assertTrue(prefs.set_obs(connection))
        self.assertFalse(prefs.set_obs(connection))
        prefs.restore(first)
        prefs.frozen = True
        self.assertFalse(prefs.set_automation(Automation()))
        self.assertFalse(prefs.set_obs(ObsSettings()))
        self.assertEqual((changed.count(), automation.count(), obs.count()), (2, 1, 1))
        self.repository.update(key, prefs.take_changes())
        self.assertEqual(self.repository.load(key), ProfileData(automation=DATA.automation, obs=connection))

    def test_bindings_can_swap_in_one_batch_and_keep_other_device(self) -> None:
        key = self.repository.create("Local", DATA)
        mute, pad = DATA.automation.bindings
        up = Binding("up", "media.up", "F5")
        modified = replace(DATA, automation=replace(DATA.automation, bindings=(mute, pad, up)))
        self.repository.update(key, Changes(DATA, modified))
        self.assertEqual(self.repository.load(key), modified)
        bindings = (replace(mute, sequence="F5"), pad, replace(up, sequence="F2"))
        swapped = replace(DATA, automation=replace(DATA.automation, bindings=bindings))
        self.repository.update(key, Changes(modified, swapped))
        self.assertEqual(self.repository.load(key), swapped)
        cleared = replace(DATA, automation=Automation())
        self.repository.update(key, Changes(swapped, cleared))
        self.assertEqual(self.repository.load(key), cleared)

    def test_stale_schedule_or_binding_cannot_overwrite_a_newer_edit(self) -> None:
        key = self.repository.create("Local", DATA)
        other = self.enterContext(closing(ProfileRepository(self.path)))
        stale = other.load(key)
        newer = replace(
            DATA,
            schedule=replace(SCHEDULE, midweek=Meeting(3, "20:00")),
            automation=replace(
                DATA.automation, bindings=(Binding("mute", "media.mute", "F3"), DATA.automation.bindings[1])
            ),
        )
        self.repository.update(key, Changes(DATA, newer))
        for edit in (
            replace(stale, schedule=None),
            replace(stale, automation=replace(stale.automation, bindings=())),
        ):
            with self.assertRaises(ValueError):
                other.update(key, Changes(stale, replace(edit, options=Options())))
            self.assertEqual(self.repository.load(key), newer)

    def test_remove_cascades_only_the_selected_profile(self) -> None:
        old = replace(
            DATA,
            monitor_allocations=(("A", "off"),),
            zoom=ZoomOptions(dock=1),
            background_song=BackgroundSongOptions(enabled=True),
        )
        profile = self.repository.create("Old", old)
        other = self.repository.create("Other", DATA)
        self.repository.remove(profile)
        self.repository.close()
        self.assertEqual(self.repository.load(other), DATA)
        with closing(sqlite3.connect(self.path)) as db:
            for table in (
                "bindings",
                "automation_preferences",
                "schedules",
                "event_rules",
                "monitor_allocations",
                "zoom_preferences",
                "background_song_preferences",
            ):
                self.assertIsNone(
                    db.execute(f"SELECT 1 FROM {table} WHERE profile_id=?", (profile,)).fetchone()
                )
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
        replacement = self.repository.create("OLD")
        self.assertNotEqual(profile, replacement)
        with self.assertRaises(KeyError):
            self.repository.load(profile)
        with self.assertRaises(KeyError):
            self.repository.update(profile, Changes(DATA, DATA))
        with self.assertRaises(KeyError):
            self.repository.rename(profile, "New")
        with self.assertRaises(KeyError):
            self.repository.remove(profile)
        self.assertEqual(self.repository.load(replacement), ProfileData())

    def test_scalar_edits_skip_unrelated_storage(self) -> None:
        key = self.repository.create("Local", DATA)
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                CREATE TRIGGER unrelated BEFORE UPDATE OF language, theme, rate, play_order, loop ON profiles
                    BEGIN SELECT RAISE(FAIL, 'unrelated option'); END;
                CREATE TRIGGER rules BEFORE DELETE ON event_rules
                    BEGIN SELECT RAISE(FAIL, 'unrelated rules'); END;
                CREATE TRIGGER schedule BEFORE DELETE ON schedules
                    BEGIN SELECT RAISE(FAIL, 'unrelated schedule'); END;
                CREATE TRIGGER mapping BEFORE DELETE ON bindings
                    BEGIN SELECT RAISE(FAIL, 'unrelated mapping'); END;
            """)
        changed = replace(DATA, options=replace(DATA.options, volume=0.5))
        self.repository.update(key, Changes(DATA, changed))
        self.assertEqual(self.repository.load(key), changed)

    def test_database_failure_rolls_back_all_domains_and_releases_the_write_lock(self) -> None:
        profile = self.repository.create("Local", DATA)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute(
                "CREATE TRIGGER fail_write AFTER DELETE ON event_rules "
                "BEGIN SELECT RAISE(FAIL, 'write failed'); END"
            )
            with self.assertRaises(sqlite3.IntegrityError):
                self.repository.update(profile, Changes(DATA, ProfileData()))
            db.execute("DROP TRIGGER fail_write")
        self.assertEqual(self.repository.load(profile), DATA)
        self.repository.update(profile, Changes(DATA, ProfileData()))
        self.assertEqual(self.repository.load(profile), ProfileData())

    def test_malformed_options_are_rejected_by_model_and_database(self) -> None:
        key = self.repository.create("Local", DATA)
        with closing(sqlite3.connect(self.path)) as db:
            for field, value in (
                ("language", "pt"),
                ("theme", 3),
                ("volume", float("inf")),
                ("volume", -0.1),
                ("rate", 1.7),
                ("play_order", -1),
                ("loop", 2),
                ("auto_share", 2),
                ("share_x", -2),
                ("share_y", 2**31),
                ("announce_songs", -1),
                ("start_videos_paused", 3),
                ("meetings_auto_download", -1),
                ("media_language", "bad/code"),
                ("browser_zoom", 0.24),
                ("browser_zoom", 5.01),
                ("browser_zoom", float("nan")),
                ("right_panel_width", -1),
                ("bottom_panel_height", 2**31),
                ("timer_in_rail", 2),
                ("timer_dock", 3),
                ("media_in_rail", 2),
                ("media_dock", 2),
                ("panel_order", "scenes,timer"),
                ("right_panel_tool", "room zoom"),
                ("bottom_panel_tool", "Timer"),
                ("sidebar_layout", "more|library"),
            ):
                with self.subTest(field=field):
                    with self.assertRaises(ValueError):
                        replace(DATA.options, **{field: value})
                    with self.assertRaises(sqlite3.IntegrityError), db:
                        db.execute(f"UPDATE profiles SET {field} = ?", (value,))
        self.assertEqual(self.repository.load(key), DATA)

    def test_damaged_rule_prevents_loading_and_survives_unrelated_updates(self) -> None:
        key = self.repository.create("Local", DATA)
        with closing(sqlite3.connect(self.path)) as db:
            with db:
                db.execute("UPDATE event_rules SET sequence = 'invalid' WHERE id = 'a'")
            with self.assertRaises(ValueError):
                self.repository.load(key)
            self.repository.update(key, Changes(DATA, replace(DATA, options=Options())))
            self.assertEqual(
                db.execute("SELECT sequence FROM event_rules WHERE id = 'a'").fetchone(), ("invalid",)
            )

    def test_invalid_schedule_and_binding_conflicts_are_rejected(self) -> None:
        for kind, day, time in (
            ("midweek", -1, "19:00"),
            ("weekend", 7, "19:00"),
            ("midweek", 1, "24:00"),
            ("weekend", 0, "9:00"),
        ):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                Schedule.from_map({kind: {"day": day, "time": time}})
        with self.assertRaises(ValueError):
            Schedule()
        with self.assertRaises(ValueError):
            Automation((Binding("1", "media.mute", "F2"), Binding("2", "media.up", "F2")))
        with self.assertRaises(ValueError):
            Binding("pad", "media.mute", "gamepad:button:0")
        with self.assertRaises(ValueError):
            Automation(rules=(DATA.automation.rules[0], DATA.automation.rules[0]))

    def test_corrupt_catalog_is_not_presented_as_empty(self) -> None:
        profile = self.repository.create("Local")
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("PRAGMA ignore_check_constraints = ON")
            for row in (("invalid", "Local", "local"), (profile, " ", ""), (profile, "Local", "wrong")):
                with self.subTest(row=row):
                    with db:
                        db.execute("UPDATE profiles SET id = ?, name = ?, name_key = ?", row)
                    with self.assertRaises(ValueError):
                        self.repository.load_catalog()

    def test_invalid_database_is_preserved_and_open_can_be_retried(self) -> None:
        self.path.parent.mkdir()
        self.path.write_bytes(b"not a database")
        with self.assertRaises(sqlite3.DatabaseError):
            self.repository.load_catalog()
        self.assertEqual(self.path.read_bytes(), b"not a database")
        self.path.unlink()
        self.assertEqual(self.repository.load_catalog(), {})

    def test_incomplete_schema_is_not_reinitialized(self) -> None:
        self.path.parent.mkdir()
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("CREATE TABLE profiles (id TEXT, name TEXT, name_key TEXT)")
        with self.assertRaises(sqlite3.DatabaseError):
            self.repository.load_catalog()

    def test_reopening_rejects_child_tables_without_integrity_constraints(self) -> None:
        key = self.repository.create("Local", DATA)
        self.repository.close()
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("ALTER TABLE bindings RENAME TO old_bindings")
            db.execute("""CREATE TABLE bindings (
                profile_id TEXT NOT NULL, position INTEGER PRIMARY KEY, id TEXT NOT NULL,
                action TEXT NOT NULL, sequence TEXT NOT NULL, enabled INTEGER NOT NULL, UNIQUE(profile_id, id)
            ) STRICT""")
            with db:
                db.execute("INSERT INTO bindings SELECT * FROM old_bindings")
            db.execute("DROP TABLE old_bindings")
            with self.assertRaises(sqlite3.DatabaseError):
                self.repository.remove(key)
            self.assertEqual(db.execute("SELECT id FROM profiles").fetchone(), (key,))

    def test_concurrent_rule_edits_preserve_other_identities_and_initial_order(self) -> None:
        key = self.repository.create("Local", DATA)
        other = self.enterContext(closing(ProfileRepository(self.path)))
        first, second = DATA.automation.rules
        extra = Rule("third", "media_ended", "F3", True)
        appended = replace(DATA.automation, rules=(first, second, extra))
        self.repository.update(key, Changes(DATA, replace(DATA, automation=appended)))
        enabled = replace(first, enabled=True)
        edited = replace(DATA.automation, rules=(enabled, second))
        other.update(key, Changes(DATA, replace(DATA, automation=edited)))
        self.assertEqual(self.repository.load(key).automation.rules, (enabled, second, extra))
        with self.assertRaises(ValueError):
            other.update(key, Changes(DATA, replace(DATA, automation=replace(edited, rules=(second,)))))
        self.assertEqual(self.repository.load(key).automation.rules, (enabled, second, extra))
