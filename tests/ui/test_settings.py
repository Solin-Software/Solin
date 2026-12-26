from unittest.mock import patch

from PySide6.QtCore import QObject, QPointF, Qt
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QSignalSpy

from solin.core.jw.quality import DEFAULT_HEIGHT, HEIGHTS
from solin.features.profiles.session import ProfileSession
from tests.support.qml import QQmlListReference, qml, require_type
from tests.support.signals import wait_for_signal
from tests.support.window_case import ShellCase

_MEETING_EDITOR = b"""
    Item {
        property QtObject editor: MeetingDialog {
            id: dialog
            lookup: ApplicationWindow.window.meetingLookup
            enter: null
            exit: null
        }
        readonly property string summary: MeetingPreferences.summary(dialog.schedule)
    }
"""


class SettingsTests(ShellCase):
    @staticmethod
    def select_category(page: QQuickItem, glyph: str) -> QObject:
        categories = QQmlListReference(page, "categories")
        index = next(i for i in range(categories.count()) if categories.at(i).property("glyph") == glyph)
        qml(page).selectCategory(index, False)
        return categories.at(index)

    def test_settings_scroll_to_the_header_divider_in_both_layouts(self) -> None:
        wide = self.window.size()
        self.resize_window(self.window, self.window.minimumSize())
        self.open_section("settings")
        page = next(i for i in self.visual_items(self.window.contentItem()) if hasattr(i, "selectCategory"))
        header = page.property("header")
        navigation = next(i for i in self.visual_items(page) if i.property("searching") is not None)
        self.assertEqual(navigation.mapToItem(header, QPointF()).y(), header.height())

        category = self.select_category(page, "automation")
        # A long description exercises scrolling independently of the number of preferences.
        group = QQmlListReference(category, "groups").at(0)
        entry = QQmlListReference(group, "entries").at(0)
        entry.setProperty("description", "Multiline setting\n" * 48)
        for size in (self.window.minimumSize(), wide):
            with self.subTest(size=size):
                self.resize_window(self.window, size)
                items = list(self.visual_items(self.window.contentItem()))
                for item in reversed(items):
                    item.ensurePolished()
                for item in items:
                    item.ensurePolished()
                pane = next(
                    i for i in self.visual_items(page) if hasattr(i, "resetPosition") and i.isVisible()
                )
                distance = pane.property("contentHeight") - pane.height()
                self.assertGreater(distance, 0)
                pane.setProperty("contentY", distance / 2)
                self.assertEqual(pane.mapToItem(header, QPointF()).y(), header.height())

    def test_search_preserves_the_settings_header_and_editor_focus(self) -> None:
        settings = self.open_section("settings")
        settings.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        editor = self.key(Qt.Key.Key_Tab)
        page = next(
            item
            for item in self.visual_items(self.window.contentItem())
            if item.isVisible() and hasattr(item, "backRequested")
        )
        header = page.property("header")
        toggle = self.icon("menu")
        self.assertEqual(header.height(), toggle.height())
        origin = editor.mapToScene(QPointF())
        try:
            self.key(Qt.Key.Key_A)
            for item in self.visual_items(header):
                item.ensurePolished()
            self.assertEqual(header.height(), toggle.height())
            self.assertTrue(self.window.property("canGoBack"))
            self.assertEqual(editor.mapToScene(QPointF()), origin)
            self.assertTrue(editor.hasActiveFocus())
        finally:
            self.key(Qt.Key.Key_Escape)
        header.ensurePolished()
        self.assertEqual(header.height(), toggle.height())

    def test_settings_is_a_root_and_arrows_only_preview_categories(self) -> None:
        settings = self.open_section("settings")
        self.assertFalse(self.window.property("canGoBack"))
        settings.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Tab)  # Search
        original = self.key(Qt.Key.Key_Tab)
        candidate = self.key(Qt.Key.Key_Down)
        self.assertIsNot(candidate, original)
        self.assertTrue(original.property("selected"))
        self.assertFalse(candidate.property("selected"))
        self.key(Qt.Key.Key_Tab)
        self.assertIs(self.key(Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier), original)
        self.key(Qt.Key.Key_Down)
        self.key(Qt.Key.Key_Return)
        self.assertTrue(candidate.property("selected"))
        self.key(Qt.Key.Key_Up)
        self.key(Qt.Key.Key_Space)
        self.assertTrue(original.property("selected"))
        self.assertFalse(self.window.property("canGoBack"))

    def test_round_trip_retranslates_loaded_sections(self) -> None:
        sections = QQmlListReference(self.workspace, "sections")
        self.open_section("settings")
        page = next(
            item for item in self.visual_items(self.window.contentItem()) if hasattr(item, "languageChosen")
        )

        def select(locale: str) -> list[str]:
            qml(page).languageChosen.emit(locale)
            self.assertEqual(self.window.property("locale").name(), locale)
            return [sections.at(i).property("title") for i in range(sections.count())]

        source = select("en_US")
        for _ in range(2):
            self.assertNotEqual(select("pt_BR"), source)
            self.assertEqual(select("en_US"), source)

    def test_language_search_only_commits_an_explicit_choice(self) -> None:
        with self.controls(b"""
            LanguagePicker {
                language: "en_US"
                onChosen: code => language = code
            }
        """) as (picker,):
            picker.forceActiveFocus(Qt.FocusReason.TabFocusReason)
            for key, expected in ((Qt.Key.Key_Escape, "en_US"), (Qt.Key.Key_Return, "pt_BR")):
                self.key(Qt.Key.Key_Down)
                self.key(Qt.Key.Key_P)
                self.key(Qt.Key.Key_T)
                self.key(key)
                self.assertEqual(picker.property("currentValue"), expected)

    def test_meeting_media_choices_are_independent_and_survive_catalog_retry(self) -> None:
        session = require_type(self.profiles.property("session"), ProfileSession)
        preferences = session.settings
        catalog = session.language_catalog
        with patch("solin.core.jw.languages.read_json", side_effect=OSError("Offline")):
            self.open_section("settings")
            page = next(i for i in self.visual_items(self.workspace) if hasattr(i, "scheduleEdited"))
            self.select_category(page, "settings")
            preferences.setMediaLanguage("ASL")
            if catalog.property("languageStatus") == "loading":
                wait_for_signal(catalog.languagesChanged)
        picker = next(i for i in self.visual_items(page) if i.property("catalog") is catalog)
        self.assertTrue(picker.isVisible())
        combo = next(i for i in self.visual_items(picker) if i.property("currentValue") is not None)
        retry = next(i for i in self.visual_items(picker) if i.property("glyph") == "cloud-download")
        self.assertTrue(retry.isVisible())
        self.assertEqual(combo.property("displayText"), "ASL")
        qml(retry).click()
        if catalog.property("languageStatus") == "loading":
            wait_for_signal(catalog.languagesChanged)
        self.assertFalse(retry.isVisible())
        self.assertEqual(combo.property("currentValue"), "ASL")
        original = page.property("language")
        combo.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        for key in (Qt.Key.Key_P, Qt.Key.Key_T, Qt.Key.Key_Return):
            self.key(key)
        self.assertEqual(preferences.property("mediaLanguage"), "T")
        for key in (Qt.Key.Key_A, Qt.Key.Key_S, Qt.Key.Key_L, Qt.Key.Key_Return):
            self.key(key)
        self.assertEqual(preferences.property("mediaLanguage"), "ASL")
        self.key(Qt.Key.Key_Home)
        self.key(Qt.Key.Key_Return)
        self.assertIn(
            preferences.property("mediaLanguage"), {row["code"] for row in catalog.property("languages")}
        )
        self.assertEqual(page.property("language"), original)
        self.select_category(page, "meetings")
        self.assertFalse(picker.isVisible())
        schedule = next(i for i in self.visual_items(page) if i.isVisible() and hasattr(i, "submitted"))
        schedule.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.assertFalse(preferences.property("meetingsAutoDownload"))
        self.assertEqual(self.key(Qt.Key.Key_Tab).objectName(), "backgroundSongEnabled")
        self.key(Qt.Key.Key_Tab)
        self.key(Qt.Key.Key_Space)
        self.assertTrue(preferences.property("meetingsAutoDownload"))

    def test_background_song_setting_controls_a_temporary_tool_with_focus_return(self) -> None:
        self.open_section("settings")
        page = next(i for i in self.visual_items(self.workspace) if hasattr(i, "scheduleEdited"))
        self.select_category(page, "meetings")
        toggle = next(i for i in self.visual_items(page) if i.objectName() == "backgroundSongEnabled")
        rail_button = next(i for i in self.visual_items(self.workspace) if i.objectName() == "quick_audio")
        self.assertFalse(rail_button.isVisible())
        toggle.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Space)
        self.assertTrue(rail_button.isVisible())
        rail_button.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        self.assertTrue(self.window.property("popupBlocking"))
        visible = [i for i in self.visual_items(self.window.contentItem()) if i.isVisible()]
        self.assertTrue(any(i.objectName() == "backgroundSongPanel" for i in visible))
        self.assertFalse(any(i.property("glyph") in ("dock-right", "dock-bottom") for i in visible))
        self.key(Qt.Key.Key_Escape)
        if self.window.property("popupBlocking"):
            wait_for_signal(qml(self.window).popupBlockingChanged)
        self.assertIs(self.window.activeFocusItem(), rail_button)
        qml(toggle).click()
        self.assertFalse(rail_button.isVisible())

    def test_media_and_files_exposes_independent_playback_preferences(self) -> None:
        prefs = require_type(self.profiles.property("session"), ProfileSession).settings
        self.open_section("settings")
        page = next(i for i in self.visual_items(self.workspace) if hasattr(i, "scheduleEdited"))
        self.select_category(page, "library")
        for name in ("startVideosPaused", "announceSongs", "playbackProtection"):
            with self.subTest(name=name):
                switch = next(i for i in self.visual_items(page) if i.objectName() == name)
                self.assertTrue(switch.isVisible())
                before = prefs.property(name)
                switch.forceActiveFocus(Qt.FocusReason.TabFocusReason)
                self.key(Qt.Key.Key_Space)
                self.assertEqual(prefs.property(name), not before)
        self.assertTrue(prefs.startVideosPaused)
        self.assertTrue(prefs.announceSongs)
        self.assertFalse(prefs.playbackProtection)

    def test_video_quality_selector_applies_without_automatic_downloads(self) -> None:
        prefs = require_type(self.profiles.property("session"), ProfileSession).settings
        self.open_section("settings")
        page = next(i for i in self.visual_items(self.workspace) if hasattr(i, "scheduleEdited"))
        self.select_category(page, "library")
        selector = next(i for i in self.visual_items(page) if i.objectName() == "videoQuality")
        self.assertTrue(selector.isVisible())
        self.assertEqual(selector.property("currentValue"), DEFAULT_HEIGHT)
        self.assertEqual(selector.property("count"), len(HEIGHTS))
        selector.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Home)
        self.assertEqual(prefs.property("videoQuality"), HEIGHTS[0])
        self.assertFalse(prefs.property("meetingsAutoDownload"))
        prefs.setVideoQuality(HEIGHTS[-1])
        self.assertEqual(selector.property("currentValue"), HEIGHTS[-1])

    def test_compact_settings_reselection_resets_local_navigation(self) -> None:
        self.resize_window(self.window, self.window.minimumSize())
        tab = self.open_section("settings")
        page = next(i for i in self.visual_items(self.workspace) if hasattr(i, "selectCategory"))
        qml(page).selectCategory(0, True)
        self.open_section("library")
        self.open_section("settings")
        self.assertTrue(self.window.property("canGoBack"))
        qml(tab).click()
        self.assertTrue(page.property("showingList"))
        self.assertFalse(self.window.property("canGoBack"))

    def test_compact_settings_back_exits_search_then_restores_category_focus(self) -> None:
        self.addCleanup(self.resize_window, self.window, self.window.size())
        self.resize_window(self.window, self.window.minimumSize())
        settings = self.open_section("settings")
        page = next(i for i in self.visual_items(self.window.contentItem()) if hasattr(i, "selectCategory"))
        qml(page).selectCategory(0, True)
        settings.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        editor = self.key(Qt.Key.Key_Tab)
        self.key(Qt.Key.Key_A)
        self.key(Qt.Key.Key_B)
        self.key(Qt.Key.Key_Backspace)
        self.assertEqual(len(editor.property("text")), 1)
        self.back(Qt.FocusReason.ShortcutFocusReason)
        self.assertFalse(editor.property("text"))
        self.assertFalse(page.property("showingList"))
        self.assertTrue(self.window.property("canGoBack"))
        self.back(Qt.FocusReason.ShortcutFocusReason)
        self.assertTrue(page.property("showingList"))
        self.assertFalse(self.window.property("canGoBack"))
        navigation = next(i for i in self.visual_items(page) if i.property("searching") is not None)
        self.assertTrue(navigation.hasActiveFocus())

    def test_empty_or_unmatched_search_does_not_gate_manual_times(self) -> None:
        with self.controls(_MEETING_EDITOR) as (host,):
            editor = qml(host.property("editor"))
            submissions = QSignalSpy(editor.submitted)
            editor.open()
            self.assertTrue(editor.property("canSave"))
            self.key(Qt.Key.Key_A)
            self.assertTrue(editor.property("canSave"))
            editor.reject()
            self.assertEqual(submissions.count(), 0)
            editor.open()
            self.assertEqual(self.window.activeFocusItem().property("text"), "")
            editor.accept()
            self.assertEqual(submissions.count(), 1)
            self.assertEqual(submissions.at(0)[1], "")

    def test_meeting_times_follow_the_active_profile(self) -> None:
        def picker() -> QQuickItem:
            self.open_section("settings")
            page = next(i for i in self.visual_items(self.workspace) if hasattr(i, "scheduleEdited"))
            self.select_category(page, "meetings")
            return next(i for i in self.visual_items(page) if hasattr(i, "submitted"))

        original = require_type(self.profiles.property("activeId"), str)
        button = picker()
        editor = qml(next(i for i in button.findChildren(QObject) if hasattr(i, "submitted")))
        submissions = QSignalSpy(editor.submitted)
        qml(button).click()
        if not editor.property("opened"):
            self.assertTrue(QSignalSpy(editor.opened).wait(1500))
        self.assertTrue(editor.property("canSave"))
        editor.accept()
        if editor.property("visible"):
            self.assertTrue(QSignalSpy(editor.closed).wait(1500))
        self.assertEqual(submissions.count(), 1)
        saved = submissions.at(0)[0].toVariant()
        self.assertEqual(set(saved), {"midweek", "weekend"})

        self.profiles.leave()
        self.wait_for_profiles()
        self.profiles.create(
            "Second", dict(language="en_US", mediaLanguage="E", theme=0, meetingsAutoDownload=False)
        )
        self.wait_for_profiles()
        self.assertFalse(picker().property("schedule"))
        self.profiles.activate(original)
        self.wait_for_profiles()
        self.assertEqual(picker().property("schedule"), saved)

    def test_meeting_draft_preserves_partial_schedule_and_cancels_lookup(self) -> None:
        schedule = {"weekend": {"day": 6, "time": "00:05"}}
        with self.controls(_MEETING_EDITOR) as (host,):
            editor = qml(host.property("editor"))
            submissions = QSignalSpy(editor.submitted)
            empty = host.property("summary")
            editor.setProperty("schedule", schedule)
            self.assertNotEqual(host.property("summary"), empty)
            editor.open()
            service = qml(editor.property("lookup"))
            service.resolved.emit("Demo", {"midweek": {"day": 1, "time": "11:45"}})
            editor.reject()
            self.assertEqual(submissions.count(), 0)
            self.assertEqual(service.property("status"), "idle")
            editor.open()
            self.assertEqual(self.window.activeFocusItem().property("text"), "")
            editor.accept()
            self.assertEqual(submissions.at(0)[0].toVariant(), schedule)
            self.assertEqual(submissions.at(0)[1], "")
            editor.open()
            service.resolved.emit("Example", {"midweek": {"day": 4, "time": "21:15"}})
            editor.accept()
            self.assertEqual(submissions.at(1)[0].toVariant(), {"midweek": {"day": 4, "time": "21:15"}})
