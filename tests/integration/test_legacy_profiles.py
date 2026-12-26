import json
import struct
import sys
import tempfile
import unittest
from contextlib import nullcontext
from dataclasses import replace
from datetime import date
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QByteArray, QRect, QSettings, QStandardPaths

from solin.features.meetings.model import Meeting, Schedule
from solin.features.meetings.records import MeetingKey
from solin.features.monitors.displays import DisplayArea
from solin.features.profiles import legacy
from solin.features.profiles.legacy import LegacyProfile, LegacySource
from solin.features.profiles.model import BackgroundSongOptions, WindowPlacement, ZoomOptions

_DISPLAYS = (
    DisplayArea("main", QRect(0, 0, 1920, 1080), QRect(0, 0, 1920, 1040)),
    DisplayArea("side", QRect(-1280, 0, 1280, 720), QRect(-1280, 40, 1280, 680)),
)


def _geometry(
    frame: QRect, normal: QRect, *, maximized: bool = False, fullscreen: bool = False, magic: int = 0x1D9D0CB
) -> bytes:
    """Encode the QWidget.saveGeometry() layout stored by the installed application."""

    def edges(rect: QRect) -> tuple[int, ...]:
        return rect.left(), rect.top(), rect.right(), rect.bottom()

    header = struct.pack(">IHH", magic, 3, 0)
    bounds = struct.pack(">8i", *edges(frame), *edges(normal))
    return header + bounds + struct.pack(">iBBi4i", 0, maximized, fullscreen, 1920, *edges(frame))


class LegacyProfileTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.registry = self.root / "profiles.json"
        self.enterContext(patch.object(legacy, "QSettings", side_effect=self.settings))
        self.source = LegacySource(lambda: self.registry, legacy._QtPreferences())

    def settings(self, organization: str, application: str) -> QSettings:
        return QSettings(str(self.root / f"{organization}.{application}.ini"), QSettings.Format.IniFormat)

    def profiles(self, *entries: tuple[str, str]) -> None:
        profiles = [{"id": key, "name": name, "created_at": 1.0} for key, name in entries]
        self.registry.write_text(json.dumps({"profiles": profiles}, ensure_ascii=False), encoding="utf-8")

    def schedule(self, key: str, **values: object) -> None:
        settings = self.settings(f"Solin_{key}", "ProjectionPrefs")
        for field, value in values.items():
            settings.setValue(f"meeting_schedule/{field}", value)
        settings.sync()
        self.assertEqual(settings.status(), QSettings.Status.NoError)

    def test_installed_defers_lookup_and_uses_production_app_data(self) -> None:
        paths = self.enterContext(patch.object(legacy, "QStandardPaths"))
        paths.StandardLocation = QStandardPaths.StandardLocation
        paths.writableLocation.return_value = str(self.root / "Solin" / "Solin")
        source = LegacySource.installed()
        paths.writableLocation.assert_not_called()
        self.registry = self.root / "Solin" / "Solin" / "profiles.json"
        self.registry.parent.mkdir(parents=True)
        self.profiles(("north", "North"))
        with patch.object(legacy, "winreg", create=True) as registry:
            registry.OpenKey.side_effect = FileNotFoundError
            self.assertEqual(source.read().profiles, (LegacyProfile("north", "North", None, 1.0),))
        paths.writableLocation.assert_called_once_with(QStandardPaths.StandardLocation.AppDataLocation)

    def test_development_import_reads_only_development_settings(self) -> None:
        self.profiles(("north", "North"))
        for name, channel, volume in (("Solin", "stable", 0.1), ("SolinDev", "beta", 0.75)):
            self.settings(name, "App").setValue("updates/channel", channel)
            self.settings(f"{name}_north", "ProjectionPrefs").setValue("volume", volume)
        with patch.object(legacy, "sys", platform="linux"), patch.object(legacy, "QStandardPaths") as paths:
            paths.writableLocation.return_value = str(self.root)
            imported = LegacySource.installed("SolinDev").read()
        self.assertTrue(imported.receive_beta)
        self.assertEqual(imported[0].choices["volume"], 0.75)

    def test_absent_and_empty_registry_do_not_create_files(self) -> None:
        self.assertEqual(self.source.read().profiles, ())
        self.assertEqual(list(self.root.iterdir()), [])
        self.profiles()
        self.assertEqual(self.source.read().profiles, ())

    def test_distinct_ids_with_shared_name_round_trip_in_registry_order_without_writes(self) -> None:
        self.profiles((" 東京-2 ", "  São José  "), ("alpha", "São José"), ("empty", "West"))
        self.schedule("東京-2", midweek_day="0", midweek_time=" 9:5 ", weekend_day=6, weekend_time="00:00")
        self.schedule("alpha", midweek_day=-1, midweek_time="", weekend_day="5", weekend_time="23:59")
        before = {path: path.read_bytes() for path in self.root.iterdir()}
        expected = (
            LegacyProfile("東京-2", "São José", Schedule(Meeting(1, "09:05"), Meeting(0, "00:00")), 1.0),
            LegacyProfile("alpha", "São José", Schedule(None, Meeting(6, "23:59")), 1.0),
            LegacyProfile("empty", "West", None, 1.0),
        )
        self.assertEqual(self.source.read().profiles, expected)
        self.assertEqual(self.source.read().profiles, expected)
        self.assertEqual({path: path.read_bytes() for path in self.root.iterdir()}, before)

    def test_invalid_or_incomplete_slot_does_not_hide_a_configured_meeting(self) -> None:
        self.profiles(("east", "East"), ("west", "West"), ("off", "Off"))
        self.schedule("east", midweek_day=4, midweek_time="18:45", weekend_day=6, weekend_time="24:00")
        self.schedule("west", midweek_day="7", midweek_time="19:00", weekend_day=5, weekend_time="10:30")
        self.schedule("off", midweek_day=3, weekend_time="10:30")
        east, west, off = self.source.read()
        self.assertEqual(east.schedule, Schedule(Meeting(5, "18:45"), None))
        self.assertEqual(west.schedule, Schedule(None, Meeting(6, "10:30")))
        self.assertIsNone(off.schedule)

    def test_both_meeting_kinds_preserve_every_weekday_even_when_shared(self) -> None:
        self.profiles(*((f"hall_{day}", f"Hall {day}") for day in range(7)))
        for day in range(7):
            self.schedule(
                f"hall_{day}", midweek_day=day, midweek_time="19:00", weekend_day=day, weekend_time="10:00"
            )
        expected = [Schedule(Meeting(day, "19:00"), Meeting(day, "10:00")) for day in (1, 2, 3, 4, 5, 6, 0)]
        self.assertEqual([profile.schedule for profile in self.source.read()], expected)

    def test_corrupt_or_ambiguous_registry_is_not_a_successful_empty_or_partial_read(self) -> None:
        for invalid in ("{", "[]", '{"profiles":{}}', '{"profiles":[null]}'):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.registry.write_text(invalid, encoding="utf-8")
                self.source.read()
        for entry in (("../other", "West"), ("CON", "West"), ("west", " "), ("east", "Duplicate ID")):
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                self.profiles(("east", "East"), entry)
                self.source.read()
        self.profiles(("east", "East"))
        self.assertEqual(len(self.source.read()), 1)

    def test_unreadable_settings_are_distinct_from_no_schedule(self) -> None:
        self.profiles(("north", "North"))
        path = self.root / "Solin_north.ProjectionPrefs.ini"
        path.write_text("[broken\n", encoding="utf-8")
        for attempt in range(2):
            with self.subTest(attempt=attempt), self.assertRaises(OSError):
                self.source.read()
        path.write_text("[meeting_schedule]\nmidweek_day=3\nmidweek_time=19:00\n", encoding="utf-8")
        self.assertEqual(self.source.read()[0].schedule, Schedule(Meeting(4, "19:00"), None))

    def test_profile_media_language_precedes_legacy_fallback_without_mutating_settings(self) -> None:
        self.profiles(("east", "East"), ("west", "West"))
        for key, auto in (("east", True), ("west", "false")):
            prefs = self.settings(f"Solin_{key}", "ProjectionPrefs")
            prefs.setValue("jw_language", "T")
            prefs.setValue("meetings_auto_download", auto)
            prefs.sync()
        app = self.settings("Solin_east", "App")
        app.setValue("media_language_code", "ASL")
        app.sync()
        before = {path: path.read_bytes() for path in self.root.iterdir()}
        east, west = self.source.read()
        self.assertEqual((east.media_language, east.meetings_auto_download), ("ASL", True))
        self.assertEqual((west.media_language, west.meetings_auto_download), ("T", False))
        self.assertEqual({path: path.read_bytes() for path in self.root.iterdir()}, before)

    def test_basic_preferences_carry_only_saved_choices(self) -> None:
        self.profiles(("east", "East"), ("west", "West"))
        app = self.settings("Solin_east", "App")
        app.setValue("language", "tl")
        app.setValue("theme", "light")
        app.setValue("toolbar/scenes_panel_docked", True)
        app.sync()
        prefs = self.settings("Solin_east", "ProjectionPrefs")
        for key, value in (("volume", 0.0), ("speed", 1.7), ("playback_order", "random"), ("loop", True)):
            prefs.setValue(key, value)
        prefs.sync()
        east, west = self.source.read()
        self.assertEqual(
            east.choices,
            {"language": "fil_PH", "theme": 1, "volume": 0.0, "rate": 1.5, "play_order": 2, "loop": True},
        )
        self.assertTrue(east.scenes_docked)
        self.assertEqual(west.choices, {})
        self.assertFalse(west.scenes_docked)
        self.assertIsNone(west.window)

    def test_beta_updates_come_only_from_the_installation_settings(self) -> None:
        self.profiles(("east", "East"))
        unrelated = self.settings("Solin_east", "App")
        unrelated.setValue("updates/channel", "beta")
        unrelated.sync()
        self.assertFalse(self.source.read().receive_beta)
        settings = self.settings("Solin", "App")
        for channel in ("stable", "beta", "unknown"):
            with self.subTest(channel):
                settings.setValue("updates/channel", channel)
                settings.sync()
                self.assertEqual(self.source.read().receive_beta, channel == "beta")

    def test_unusable_basic_preferences_are_left_to_the_destination(self) -> None:
        self.profiles(("east", "East"))
        app = self.settings("Solin_east", "App")
        app.setValue("language", "unknown")
        app.setValue("theme", "sepia")
        app.sync()
        prefs = self.settings("Solin_east", "ProjectionPrefs")
        for key, value in (("volume", "nan"), ("speed", "fast"), ("playback_order", "last"), ("loop", "?")):
            prefs.setValue(key, value)
        prefs.sync()
        self.assertEqual(self.source.read()[0].choices, {})

    def test_window_geometry_becomes_a_placement_on_the_display_that_showed_it(self) -> None:
        self.profiles(("east", "East"))
        source = replace(self.source, displays=_DISPLAYS)
        settings = self.settings("Solin_east", "MainWindowGeometry")
        normal = QRect(100, 131, 1200, 700)
        side = QRect(-1200, 111, 900, 500)
        cases = (
            (
                "normal",
                _geometry(normal.adjusted(-1, -31, 1, 1), normal),
                WindowPlacement("main", 100, 131, 1200, 700, "normal"),
            ),
            (
                "maximized",
                _geometry(QRect(-1280, 40, 1280, 680), side, maximized=True),
                WindowPlacement("side", 80, 71, 900, 500, "maximized"),
            ),
            (
                "fullscreen",
                _geometry(QRect(0, 0, 1920, 1080), normal, fullscreen=True),
                WindowPlacement("main", 100, 131, 1200, 700, "fullscreen"),
            ),
            # The window centers on the primary display when its own display is gone.
            (
                "disconnected",
                _geometry(QRect(5000, 0, 900, 500), QRect(5000, 0, 900, 500)),
                WindowPlacement("", 0, 0, 900, 500, "normal"),
            ),
            ("truncated", _geometry(normal, normal)[:20], None),
            ("foreign", _geometry(normal, normal, magic=1), None),
            ("empty", _geometry(QRect(), QRect()), None),
        )
        for name, geometry, expected in cases:
            with self.subTest(name):
                settings.setValue("geometry", QByteArray(geometry))
                settings.sync()
                self.assertEqual(source.read()[0].window, expected)

    def test_projection_preferences_are_profile_local_and_default_off(self):
        self.profiles(("east", "East"), ("west", "West"))
        prefs = self.settings("Solin_east", "ProjectionPrefs")
        prefs.setValue("image_projection/match_projection_aspect", True)
        prefs.setValue("image_projection/constrain_to_frame", "1")
        prefs.sync()
        east, west = self.source.read()
        self.assertTrue(east.match_projection_aspect and east.constrain_to_frame)
        self.assertFalse(west.match_projection_aspect or west.constrain_to_frame)

    def test_integration_values_are_read_only_from_profile_projection_preferences(self) -> None:
        self.profiles(("a", "East"), ("b", "West"))
        settings = self.settings("Solin_a", "ProjectionPrefs")
        values = {"control_keys/shortcuts": "[]", "auto_keys/actions": "[]", "obs/password": "private"}
        for key, value in values.items():
            settings.setValue(key, value)
        settings.sync()
        other = self.settings("Solin_b", "App")
        other.setValue("obs/password", "unrelated")
        other.sync()
        a, b = self.source.read()
        self.assertEqual(a.integration_values, values)
        self.assertFalse(b.integration_values)

    def test_monitor_overrides_come_only_from_the_profile_monitors_namespace(self) -> None:
        self.profiles(("east", "East"), ("west", "West"))
        settings = self.settings("Solin_east", "Monitors")
        settings.setValue(
            "allocation",
            json.dumps(
                {
                    "Maker|Panel|123": "timer",
                    "HDMI|0,0,1920,1080": "off",
                    "default": "media",
                    "": "off",
                    "invalid": ["off"],
                    "unknown": "other",
                }
            ),
        )
        settings.sync()
        before = {path: path.read_bytes() for path in self.root.iterdir()}
        east, west = self.source.read()
        self.assertEqual(
            east.monitor_allocations, (("HDMI|0,0,1920,1080", "off"), ("Maker|Panel|123", "timer"))
        )
        self.assertFalse(west.monitor_allocations)
        self.assertEqual({path: path.read_bytes() for path in self.root.iterdir()}, before)

    def test_unreadable_monitor_map_cannot_be_marked_imported(self) -> None:
        self.profiles(("east", "East"))
        settings = self.settings("Solin_east", "Monitors")
        for raw in ("{", "[]"):
            settings.setValue("allocation", raw)
            settings.sync()
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                self.source.read()

    def test_zoom_reads_only_supported_profile_flags_with_independent_defaults(self) -> None:
        self.profiles(("east", "East"), ("west", "West"))
        prefs = self.settings("Solin_east", "ProjectionPrefs")
        prefs.setValue("zoom/enabled", "false")
        prefs.setValue("zoom/mute_during_playback", True)
        prefs.setValue("zoom/raised_hands/monitoring", 1)
        prefs.setValue("zoom/raised_hands/timer_integration", "true")
        prefs.setValue("zoom/dock", 1)
        prefs.sync()
        east, west = self.source.read()
        self.assertEqual(east.zoom, ZoomOptions(False, True, True, True))
        self.assertEqual(west.zoom, ZoomOptions())

    def test_share_shortcut_priority_and_playback_flags_use_projection_prefs(self) -> None:
        self.profiles(("a", "A"), ("b", "B"), ("c", "C"))
        for key, current, start in (("a", " Alt+S ", "F1"), ("b", " ", " F2 "), ("c", "", "")):
            prefs = self.settings(f"Solin_{key}", "ProjectionPrefs")
            prefs.setValue("share/hotkey", current)
            prefs.setValue("share/start_hotkey", start)
            prefs.setValue("share/stop_hotkey", " F3 ")
            prefs.sync()
        prefs = self.settings("Solin_a", "ProjectionPrefs")
        prefs.setValue("zoom/enabled", False)
        prefs.setValue("share/enabled", "true")
        prefs.setValue("share/click_x", "0")
        prefs.setValue("share/click_y", 250)
        prefs.setValue("sjjm_announce_mode", 1)
        prefs.setValue("start_videos_paused", "true")
        prefs.sync()
        bad = self.settings("Solin_b", "ProjectionPrefs")
        bad.setValue("share/click_x", "invalid")
        bad.setValue("share/click_y", "4294967295")
        bad.setValue("start_videos_paused", "1")
        bad.sync()
        before = {path: path.read_bytes() for path in self.root.iterdir()}
        a, b, c = self.source.read()
        self.assertEqual((a.share_hotkey, b.share_hotkey, c.share_hotkey), ("Alt+S", "F2", "F3"))
        self.assertTrue(a.auto_share and a.announce_songs and a.start_videos_paused)
        self.assertFalse(a.zoom.enabled)
        self.assertEqual((a.share_x, a.share_y), (0, 250))
        self.assertEqual((b.share_x, b.share_y), (-1, -1))
        self.assertTrue(b.start_videos_paused)
        self.assertFalse(b.auto_share or b.announce_songs or c.start_videos_paused)
        self.assertEqual({path: path.read_bytes() for path in self.root.iterdir()}, before)

    def test_song_and_zoom_settings_use_distinct_namespaces_and_normalize_legacy_values(self) -> None:
        self.profiles(("east", "East"), ("west", "West"))
        prefs = self.settings("Solin_east", "ProjectionPrefs")
        prefs.setValue("zoom/enabled", False)
        prefs.setValue("zoom/background_song_link", "true")
        prefs.setValue("background_song/enabled", "1")
        prefs.setValue("background_song/volume", "76")
        prefs.setValue("background_song/fade_seconds", "-1")
        prefs.setValue("background_song/stop_before_seconds", 600)
        prefs.sync()
        other = self.settings("Solin_west", "ProjectionPrefs")
        other.setValue("background_song/enabled", "false")
        other.setValue("background_song/volume", "invalid")
        other.sync()
        east, west = self.source.read()
        self.assertEqual(east.zoom, ZoomOptions(enabled=False, background_song_link=True))
        self.assertEqual(east.background_song, BackgroundSongOptions(True, 76, 0, 300))
        self.assertEqual(west.zoom, ZoomOptions())
        self.assertEqual(west.background_song, BackgroundSongOptions())

    def test_composition_colors_are_profile_local_and_aspect_is_shared(self) -> None:
        self.profiles(("east", "East"), ("west", "West"))
        settings = self.settings("Solin_east", "ProjectionPrefs")
        settings.setValue("talk_theme/custom_text_colors", ["#112233", "#445566"])
        settings.sync()
        global_settings = self.settings("Solin", "GlobalApp")
        global_settings.setValue("talk_theme/follow_output_aspect", False)
        global_settings.sync()
        east, west = self.source.read()
        self.assertEqual(east.composition_palette, ("#112233", "#445566"))
        self.assertEqual(west.composition_palette, ())
        self.assertFalse(east.composition_automatic or west.composition_automatic)

    def test_browser_zoom_uses_the_profile_group_and_normalizes_invalid_values(self) -> None:
        self.profiles(("east", "East"), ("west", "West"), ("empty", "Empty"))
        for key, factor in (("east", "1.375"), ("west", "inf")):
            prefs = self.settings(f"Solin_{key}", "ProjectionPrefs")
            prefs.setValue("browser/zoom_factor", factor)
            prefs.sync()
        self.assertEqual([profile.browser_zoom for profile in self.source.read()], [1.375, 1.0, 1.0])

    def test_tree_selection_keeps_latest_issue_per_destination_and_event_day(self) -> None:
        self.profiles(("east", "East"), ("west", "West"))
        path = self.root / "profiles" / "east" / "meeting_trees.json"
        path.parent.mkdir(parents=True)
        source = LegacySource(lambda: self.registry, self.source.preferences, lambda: date(2026, 3, 29))
        edited = {"nodes": [], "deleted_source_keys": ["song"], "overview": {"title": "Edited"}}
        trees = {
            "mwb:2026-03-02:T:1": {"nodes": []},
            "mwb:2026-03-09:T:10": edited,
            "mwb:2026-03-09:T:9": {"nodes": []},
            "mwb:2026-03-09:T:sign:2": {"nodes": []},
            "mwb:2026-03-09:E:2": {"nodes": []},
            "wt:2026-03-10:T:1": {"nodes": []},
            "memorial:2026-04-02:T:2026": {"nodes": []},
            "wt:2026-04-27:T:1": {"nodes": []},
            "memorial:2026-05-03:E:2026": {"nodes": []},
            "wt:2026-05-04:T:1": {"nodes": []},
            "mwb:invalid:T:2": {"nodes": []},
        }
        raw = json.dumps({"version": 6, "trees": trees})
        path.write_text(raw, encoding="utf-8")
        east, west = source.read()
        self.assertFalse(west.meetings)
        chosen = {m.key: m for m in east.meetings}
        first = date(2026, 3, 9)
        self.assertEqual(
            set(chosen),
            {
                MeetingKey("mwb", first, "T", False),
                MeetingKey("mwb", first, "T", True),
                MeetingKey("mwb", first, "E", False),
                MeetingKey("wt", date(2026, 4, 27), "T", False),
                MeetingKey("memorial", date(2026, 4, 2), "T", False),
                MeetingKey("memorial", date(2026, 5, 3), "E", False),
            },
        )
        selected = chosen[MeetingKey("mwb", first, "T", False)]
        self.assertEqual((selected.issue, selected.record), ("10", edited))
        self.assertEqual(path.read_text(encoding="utf-8"), raw)

    def test_unreadable_or_future_tree_store_cannot_be_marked_imported(self) -> None:
        self.profiles(("east", "East"))
        path = self.root / "profiles" / "east" / "meeting_trees.json"
        path.parent.mkdir(parents=True)
        for text in ("{", '{"trees":[]}', '{"version":99,"trees":{}}'):
            path.write_text(text, encoding="utf-8")
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.source.read()

    def test_windows_reads_only_profile_values_and_propagates_access_failures(self) -> None:
        if sys.platform != "win32":
            self.skipTest("Windows QSettings registry backend")

        self.profiles(("east", "East"))
        source = LegacySource(lambda: self.registry, legacy._windows_preferences, displays=_DISPLAYS)
        bounds = QRect(100, 131, 1200, 700)
        values = {
            "language": "pt_BR",
            "theme": "dark",
            "volume": "0.6",
            "scenes_panel_docked": "true",
            # Qt stores a byte array with null characters as UTF-16 text in a binary value.
            "geometry": f"@ByteArray({_geometry(bounds, bounds).decode('latin-1')})".encode("utf-16-le"),
            "midweek_day": 2,
            "midweek_time": "19:30",
            "meetings_auto_download": 1,
            "media_language_code": "T",
            "allocation": '{"A": "off"}',
            "zoom_factor": "6.25",
            "enabled": 0,
            "mute_during_playback": "1",
            "monitoring": "true",
            "timer_integration": 1,
        }

        def query(key: object, name: str) -> tuple[object, int]:
            if key == r"Software\Solin_east\ProjectionPrefs\talk_theme" and name == "custom_colors":
                return ["#112233", "#445566"], 7
            if key == r"Software\Solin\GlobalApp\talk_theme" and name == "follow_output_aspect":
                return "false", 1
            if key == r"Software\Solin\App\updates" and name == "channel":
                return "beta", 1
            if key == r"Software\Solin_east\App\remote_control":
                return {"enabled": 1, "timer_enabled": "true", "location_name": "East"}.get(name, ""), 0
            if key == r"Software\Solin_east\ProjectionPrefs\hosted_meeting" and name == "provider":
                return "solin", 1
            if key == r"Software\Solin_east\ProjectionPrefs\background_song":
                return {"enabled": 1, "volume": 65, "fade_seconds": 30, "stop_before_seconds": 0}[name], 0
            if key == r"Software\Solin_east\ProjectionPrefs\share":
                return {"enabled": 1, "hotkey": "Alt+S", "click_x": 10, "click_y": 20}.get(name, ""), 0
            if key == r"Software\Solin_east\ProjectionPrefs" and name in (
                "sjjm_announce_mode",
                "start_videos_paused",
            ):
                return 1, 0
            if name not in values:
                raise FileNotFoundError
            return values[name], 0

        with patch.object(legacy, "winreg") as winreg:
            winreg.OpenKey.side_effect = lambda _, path: nullcontext(path)
            winreg.QueryValueEx.side_effect = query
            winreg.QueryInfoKey.return_value = (0, 0, 0)
            registry = source.read()
            (profile,) = registry
            self.assertTrue(registry.receive_beta)
            self.assertEqual(profile.schedule, Schedule(Meeting(3, "19:30"), None))
            self.assertTrue(profile.meetings_auto_download)
            self.assertEqual(profile.media_language, "T")
            self.assertEqual(profile.choices, {"language": "pt_BR", "theme": 2, "volume": 0.6})
            self.assertEqual(profile.window, WindowPlacement("main", 100, 131, 1200, 700, "normal"))
            self.assertTrue(profile.scenes_docked)
            self.assertEqual(profile.monitor_allocations, (("A", "off"),))
            self.assertEqual(profile.browser_zoom, 5.0)
            self.assertTrue(profile.auto_share and profile.announce_songs and profile.start_videos_paused)
            self.assertEqual((profile.share_hotkey, profile.share_x, profile.share_y), ("Alt+S", 10, 20))
            self.assertEqual(profile.room_values["provider"], "solin")
            self.assertEqual(profile.zoom, ZoomOptions(False, True, True, True))
            self.assertEqual(profile.background_song, BackgroundSongOptions(True, 65, 30, 0))
            self.assertTrue(profile.remote.enabled and profile.remote.timer_enabled)
            self.assertFalse(profile.remote.media_enabled)
            self.assertEqual(profile.remote.location_name, "East")
            self.assertEqual(profile.composition_palette, ("#112233", "#445566"))
            self.assertFalse(profile.composition_automatic)
            self.assertEqual(
                {call.args[1] for call in winreg.OpenKey.call_args_list},
                {
                    r"Software\Solin_east\ProjectionPrefs\talk_theme",
                    r"Software\Solin\GlobalApp\talk_theme",
                    r"Software\Solin\App\updates",
                    r"Software\Solin_east\ProjectionPrefs\watched_folder",
                    r"Software\Solin_east\ProjectionPrefs\meeting_schedule",
                    r"Software\Solin_east\Timer",
                    r"Software\Solin_east\Timer\schedule",
                    r"Software\Solin_east\ProjectionPrefs\media_countdown",
                    r"Software\Solin_east\ProjectionPrefs\browser",
                    r"Software\Solin_east\ProjectionPrefs\hosted_meeting",
                    r"Software\Solin_east\ProjectionPrefs\zoom",
                    r"Software\Solin_east\ProjectionPrefs\control_keys",
                    r"Software\Solin_east\ProjectionPrefs\auto_keys",
                    r"Software\Solin_east\ProjectionPrefs\obs",
                    r"Software\Solin_east\ProjectionPrefs\share",
                    r"Software\Solin_east\ProjectionPrefs\background_song",
                    r"Software\Solin_east\ProjectionPrefs\zoom\raised_hands",
                    r"Software\Solin_east\ProjectionPrefs\image_projection",
                    r"Software\Solin_east\ProjectionPrefs",
                    r"Software\Solin_east\Monitors",
                    r"Software\Solin_east\App",
                    r"Software\Solin_east\App\remote_control",
                    r"Software\Solin_east\App\toolbar",
                    r"Software\Solin_east\MainWindowGeometry",
                },
            )
            winreg.CreateKey.assert_not_called()
            winreg.OpenKey.side_effect = PermissionError
            with self.assertRaises(PermissionError):
                source.read()
