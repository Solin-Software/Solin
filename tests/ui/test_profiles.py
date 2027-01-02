"""Exercise profile changes across the window, storage and feature lifetimes."""

import json
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, get_ident
from unittest.mock import patch
from zipfile import ZipFile

from PySide6.QtCore import QDeadlineTimer, QEvent, QMetaObject, QObject, QRect, Qt, QUrl
from PySide6.QtGui import QColor
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QFileDialog

from solin.features.meetings import lookup
from solin.features.meetings.storage import MeetingCommand, MeetingResult
from solin.features.playback.presenter import Playback
from solin.features.playlists.presenter import Playlists
from solin.features.playlists.transfer import export_native_playlist
from solin.features.profiles.legacy import LegacySource
from solin.features.profiles.model import Changes, Options, ProfileData, WindowPlacement
from solin.features.profiles.repository import ProfileRepository
from solin.features.profiles.session import ProfileSession
from solin.features.profiles.worker import StorageWorker
from solin.platform.file_open import FileOpen
from tests.support.network import Network
from tests.support.playback import Transport, simulate_playback, start_playback, tracks
from tests.support.qml import qml, require_type
from tests.support.qt import owned
from tests.support.signals import wait_for_signal, wait_until
from tests.support.window_case import WindowTestCase
from tests.ui.playlist import open_playlist


class ProfileTests(WindowTestCase):
    @property
    def session(self) -> ProfileSession:
        return require_type(self.profiles.property("session"), ProfileSession)

    @property
    def catalog(self) -> dict[str, str]:
        return {row["name"]: row["key"] for row in self.profiles.property("catalog")}

    def test_meeting_destinations_are_available_when_the_catalog_returns_immediately(self) -> None:
        def reply(worker: StorageWorker, command: MeetingCommand) -> None:
            worker.meetingCompleted.emit(MeetingResult(command))

        with patch.object(StorageWorker, "submit_meeting", reply):
            self.create_window()
        meetings = self.session.coordinator
        self.assertTrue(wait_until(meetings.cardsChanged, lambda: bool(meetings.destination_weeks())))

    def test_invalid_registry_allows_startup_without_marking_import_complete(self) -> None:
        directory = Path(self.enterContext(TemporaryDirectory()))
        registry = directory / "profiles.json"
        registry.write_text("broken", encoding="utf-8")
        database = directory / "desktop" / "solin.sqlite3"
        with closing(ProfileRepository(database)) as store:
            existing = store.create("Local")
        self.create_window(database=database, legacy=LegacySource(lambda: registry, lambda *_: {}))
        self.activate_window()
        button = require_type(self.window.findChild(QQuickItem, "skipProfileImport"), QQuickItem)
        self.assertTrue(button.isVisible() and button.isEnabled())
        qml(button).click()
        self.wait_for_profiles()
        self.assertEqual(self.session.profile_id, existing)
        self.assertEqual(registry.read_text(encoding="utf-8"), "broken")
        with closing(ProfileRepository(database)) as store:
            self.assertTrue(store.needs_profile_import())

    def test_import_runs_off_gui_before_single_profile_activation(self) -> None:
        directory = Path(self.enterContext(TemporaryDirectory()))
        registry = directory / "profiles.json"
        registry.write_text('{"profiles":[{"id":"hall","name":"North"}]}', encoding="utf-8")
        readers = []

        def preferences(organization: str, app: str) -> dict[str, object]:
            readers.append(get_ident())
            return {"meeting_schedule/weekend_day": 6, "meeting_schedule/weekend_time": "10:00"}

        self.create_window(
            database=directory / "new.sqlite3", legacy=LegacySource(lambda: registry, preferences)
        )
        self.assertEqual(len(readers), 1)
        self.assertNotIn(get_ident(), readers)
        self.assertEqual(self.session.profile_id, self.catalog["North"])
        self.assertFalse(self.session.settings.data.background_song.enabled)
        self.assertEqual(self.workspace.property("schedule"), {"weekend": {"day": 0, "time": "10:00"}})

    def choose_media(self, code: str = "E") -> None:
        catalog = self.profiles.property("languageCatalog")
        picker = next(i for i in self.visual_items(self.workspace) if i.property("catalog") is catalog)
        combo = next(i for i in self.visual_items(picker) if i.property("currentValue") is not None)
        qml(combo).chosen.emit(code)
        self.assertEqual(combo.property("currentValue"), code)

    def test_setup_previews_then_saves_both_steps_together(self) -> None:
        self.create_window(names=())
        current = self.window.property("systemLanguage")
        language = "en_US" if current == "pt_BR" else "pt_BR"
        items = list(self.visual_items(self.workspace))
        interface = next(i for i in items if i.property("currentValue") == current)
        qml(interface).chosen.emit(language)
        theme = Qt.ColorScheme.Dark.value
        qml(next(i for i in items if i.property("scheme") == theme)).click()
        self.assertEqual(self.window.property("locale").name(), language)
        self.assertEqual(self.window.property("themePreference"), theme)
        advance = qml(next(i for i in items if i.objectName() == "setupNext"))
        advance.click()
        name = self.key(Qt.Key.Key_A).property("text")
        catalog = self.profiles.property("languageCatalog")
        if catalog.property("languageStatus") == "loading":
            wait_for_signal(catalog.loaded)
        self.choose_media("ASL")
        qml(next(i for i in items if i.objectName() == "setupAutoDownload")).click()
        self.key(Qt.Key.Key_Escape)
        self.assertTrue(advance.isVisible())
        self.assertFalse(self.catalog)
        self.key(Qt.Key.Key_Return)
        self.assertEqual(self.window.activeFocusItem().property("text"), name)
        self.key(Qt.Key.Key_Return)
        self.wait_for_profiles()
        with closing(ProfileRepository(self.database)) as store:
            saved = store.load(self.catalog[name]).options
        self.assertEqual(saved.language, language)
        self.assertEqual(saved.theme, theme)
        self.assertEqual(saved.media_language, "ASL")
        self.assertTrue(saved.meetings_auto_download)

    def test_cancel_setup_discards_pending_theme_and_language_previews(self) -> None:
        self.create_window(names=("East", "West"))
        self.window.show()
        self.assertTrue(QTest.qWaitForWindowExposed(self.window))
        system = self.window.property("systemLanguage")
        scheme = self.app.styleHints().colorScheme()
        alternate = Qt.ColorScheme.Light if scheme == Qt.ColorScheme.Dark else Qt.ColorScheme.Dark
        entry = qml(self.workspace)
        entry.createRequested.emit()
        entry.languageChosen.emit("en_US" if system == "pt_BR" else "pt_BR")
        entry.themeChosen.emit(alternate.value)
        self.assertEqual(self.window.property("themePreference"), alternate.value)
        self.back(Qt.FocusReason.ShortcutFocusReason)
        self.window.grabWindow()
        self.app.processEvents()
        self.assertEqual(self.window.property("locale").name(), system)
        self.assertEqual(self.window.property("themePreference"), Qt.ColorScheme.Unknown.value)
        self.assertEqual(self.app.styleHints().colorScheme(), scheme)
        self.assertEqual(len(self.catalog), 2)

    def test_setup_offline_can_select_a_shipped_media_language(self) -> None:
        with patch("solin.core.jw.languages.read_json", side_effect=OSError("offline")):
            self.create_window(names=())
            catalog = self.profiles.property("languageCatalog")
            if catalog.property("languageStatus") == "loading":
                wait_for_signal(catalog.loaded)
        self.assertEqual(catalog.property("languageStatus"), "error")
        self.key(Qt.Key.Key_Return)
        field = self.key(Qt.Key.Key_A)
        self.key(Qt.Key.Key_Return)
        self.key(Qt.Key.Key_P)
        self.key(Qt.Key.Key_T)
        self.key(Qt.Key.Key_Return)
        field.forceActiveFocus()
        self.key(Qt.Key.Key_Return)
        self.wait_for_profiles()
        self.assertEqual(self.session.settings.media_code, "T")

    def test_first_run_requires_name_and_media_language_then_reopens_directly(self) -> None:
        self.create_window(names=())
        self.assertFalse(self.window.property("canGoBack"))
        self.key(Qt.Key.Key_Return)
        self.assertTrue(self.window.property("canGoBack"))
        self.key(Qt.Key.Key_Space)
        self.key(Qt.Key.Key_Return)
        self.assertFalse(self.profiles.busy)
        self.assertFalse(self.catalog)
        name = self.key(Qt.Key.Key_A)
        self.key(Qt.Key.Key_Return)
        self.assertFalse(self.profiles.busy)
        self.assertFalse(self.catalog)
        self.assertEqual(self.window.activeFocusItem().property("currentValue"), "")
        self.key(Qt.Key.Key_Down)
        self.key(Qt.Key.Key_E)
        self.key(Qt.Key.Key_N)
        self.key(Qt.Key.Key_Return)
        name.forceActiveFocus()
        self.key(Qt.Key.Key_Return)
        self.wait_for_profiles()
        key = self.session.profile_id
        self.assertEqual(len(self.catalog), 1)
        self.assertFalse(self.session.settings.data.background_song.enabled)
        self.assertEqual(self.session.settings.media_code, "E")
        self.assertFalse(self.session.settings.data.options.meetings_auto_download)
        self.open_section("settings")
        self.create_window(database=self.database)
        self.assertEqual(self.session.profile_id, key)
        self.assertTrue(self.icon("meetings").property("current"))

    def test_first_schedule_suggests_name_without_writing_a_partial_profile(self) -> None:
        network = Network()
        self.enterContext(patch.object(lookup, "_DEBOUNCE_MS", 0))
        with patch.object(lookup, "QNetworkAccessManager", return_value=network):
            self.create_window(names=())
        service = require_type(self.engine.findChild(lookup.MeetingLookup), lookup.MeetingLookup)
        self.key(Qt.Key.Key_Return)
        field = self.window.activeFocusItem()
        picker = self.key(Qt.Key.Key_Tab)
        dialog = qml(next(item for item in picker.findChildren(QObject) if hasattr(item, "submitted")))
        for index, name in enumerate(("East", "West", "South")):
            qml(picker).click()
            if not dialog.property("opened"):
                wait_for_signal(dialog.opened)
            for letter in name.upper():
                self.key(Qt.Key(ord(letter)))
            if service.status == "typing":
                wait_for_signal(service.statusChanged)
            network.requests[-1].respond([{"congregationGuid": "selected", "name": name}])
            self.key(Qt.Key.Key_Down)
            self.key(Qt.Key.Key_Return)
            self.assertEqual(service.status, "loading")
            self.assertFalse(dialog.property("canSave"))
            network.requests[-1].respond(
                {
                    "items": [
                        {
                            "congregationMeetings": [
                                {
                                    "id": "selected",
                                    "midweekMeetingDay": index + 1,
                                    "midweekMeetingTime": "20:15:00",
                                    "weekendMeetingDay": 6,
                                    "weekendMeetingTime": "11:45:00",
                                }
                            ]
                        }
                    ]
                }
            )
            self.assertTrue(dialog.property("canSave"))
            dialog.accept()
            if dialog.property("visible"):
                wait_for_signal(dialog.closed)
            self.assertFalse(self.catalog)
            if index < 2:
                self.assertEqual(field.property("text"), name)
            if index == 1:
                field.setProperty("text", "Custom")
        self.assertEqual(field.property("text"), "Custom")
        self.choose_media()
        field.forceActiveFocus()
        self.key(Qt.Key.Key_Return)
        self.wait_for_profiles()
        with closing(ProfileRepository(self.database)) as store:
            data = store.load(self.catalog["Custom"])
        self.assertTrue(data.background_song.enabled)
        schedule = data.schedule
        assert schedule is not None
        self.assertEqual(
            schedule.as_map(),
            {"midweek": {"day": 3, "time": "20:15"}, "weekend": {"day": 6, "time": "11:45"}},
        )
        self.assertEqual(self.workspace.property("schedule"), schedule.as_map())

    def test_selection_is_explicit_and_applies_preferences_before_opening(self) -> None:
        path = Path(self.enterContext(TemporaryDirectory())) / "profiles.sqlite"
        with closing(ProfileRepository(path)) as store:
            last = store.create(
                "Zone 10", ProfileData(Options(theme=Qt.ColorScheme.Dark.value, language="pt_BR"))
            )
            store.create("Zone 2")
        self.create_window(database=path)
        self.assertFalse(self.window.property("canGoBack"))
        self.assertEqual(self.window.property("themePreference"), Qt.ColorScheme.Unknown.value)
        self.assertEqual(list(self.catalog), ["Zone 2", "Zone 10"])
        self.key(Qt.Key.Key_End)
        self.assertIsNone(self.profiles.property("session"))
        self.key(Qt.Key.Key_Return)
        self.wait_for_profiles()
        self.assertEqual(self.session.profile_id, last)
        self.assertEqual(self.window.property("locale").name(), "pt_BR")
        self.assertEqual(self.window.property("themePreference"), Qt.ColorScheme.Dark.value)

    def open_second_profile(self) -> None:
        self.create_window(names=("First", "Second"))
        self.profiles.activate(self.catalog["Second"])
        self.wait_for_profiles()

    def test_rename_and_delete_preserve_unaffected_session(self) -> None:
        self.open_second_profile()
        first = self.catalog["First"]
        active = self.session
        self.open_section("library")
        self.profiles.rename(active.profile_id, "North")
        self.wait_for_profiles()
        self.assertIs(self.session, active)
        self.assertEqual(self.catalog["North"], active.profile_id)
        self.assertEqual(self.workspace.property("footerText"), "North")
        self.assertTrue(self.icon("library").property("current"))
        self.profiles.rename(first, " NORTH ")
        self.assertEqual(len(self.catalog), 2)
        self.profiles.remove(first)
        self.wait_for_profiles()
        self.assertIs(self.session, active)
        self.assertEqual(list(self.catalog), ["North"])

    def test_deleting_active_requires_explicit_selection_even_with_one_left(self) -> None:
        self.open_second_profile()
        first = self.catalog["First"]
        self.profiles.remove(self.session.profile_id)
        self.wait_for_profiles()
        self.assertIsNone(self.profiles.property("session"))
        self.assertFalse(self.window.property("canGoBack"))
        self.assertEqual(list(self.catalog.values()), [first])
        self.key(Qt.Key.Key_Return)
        self.wait_for_profiles()
        self.assertEqual(self.session.profile_id, first)
        self.profiles.remove(first)
        self.wait_for_profiles()
        self.assertFalse(self.catalog)
        self.key(Qt.Key.Key_Return)
        self.choose_media()
        self.key(Qt.Key.Key_B)
        self.key(Qt.Key.Key_Return)
        self.wait_for_profiles()
        self.assertNotEqual(self.session.profile_id, first)

    def test_switch_preserves_preferences_and_replaces_temporary_state(self) -> None:
        self.open_second_profile()
        first = self.session.profile_id
        self.session.commands.adjustVolume(0.3)
        self.session.commands.adjustVolume(0.7)
        self.assertTrue(self.session.commands.execute("mute"))
        self.assertTrue(self.session.player.silent)
        self.session.settings.setLoop(True)
        self.session.settings.setOrder(2)
        self.session.settings.setRate(1.5)
        qml(self.workspace).languageChosen.emit("pt_BR")
        qml(self.workspace).themeChosen.emit(Qt.ColorScheme.Dark.value)
        automation = qml(self.session).automation
        automation.setBackground(False)
        automation.setEnabled(False)
        chord = "Ctrl+Alt+K"
        rule = automation.saveRule("", "media_started", "shortcut", chord, False, "", True)
        self.assertTrue(rule)
        open_playlist(self, temporary=True)
        self.assertTrue(self.window.property("canGoBack"))
        before = self.window.size()
        self.profiles.activate(self.catalog["First"])
        self.wait_for_profiles()
        # A profile without a saved layout gets the initial size fitted to the work area.
        area = self.window.screen().availableGeometry().marginsRemoved(self.window.frameMargins())
        self.assertEqual(self.window.size(), before.boundedTo(area.size()))
        self.assertFalse(self.window.property("canGoBack"))
        self.assertFalse(qml(self.session).automation.rules)
        self.assertEqual(self.window.property("themePreference"), Qt.ColorScheme.Unknown.value)
        self.assertTrue(self.icon("meetings").property("current"))
        self.profiles.activate(first)
        self.wait_for_profiles()
        self.assertFalse(qml(self.session).playlists.hasTemporary)
        self.assertFalse(self.session.player.hasSession)
        self.assertEqual(
            [
                (row["id"], row["event"], row["sequence"], row["enabled"])
                for row in qml(self.session).automation.rules
            ],
            [(rule, "media_started", chord, True)],
        )
        self.assertEqual(self.window.property("locale").name(), "pt_BR")
        self.assertEqual(self.window.property("themePreference"), Qt.ColorScheme.Dark.value)
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertFalse(self.session.player.silent)
        settings = self.session.settings
        self.assertAlmostEqual(settings.property("volume"), 0.7)
        self.assertTrue(settings.property("loop"))
        self.assertEqual(settings.property("order"), 2)
        self.assertEqual(settings.property("rate"), 1.5)
        self.assertEqual(len(self.engine.findChildren(ProfileSession)), 1)
        self.assertEqual(len(self.engine.findChildren(Playback)), 1)

    def test_assignments_follow_the_profile_through_removal_and_reactivation(self) -> None:
        self.enterContext(patch("solin.features.automations.input.create_gamepad", return_value=None))
        self.open_second_profile()
        configured = self.session.profile_id
        other = self.catalog["First"]
        automation = qml(self.session).automation
        automation.setBackground(False)
        keyboard = automation.saveBinding("", "media.mute", "F8", True)
        gamepad = automation.saveBinding("", "media.next", "gamepad:button:1", True)
        self.assertTrue(keyboard)
        self.assertTrue(gamepad)

        expected = {
            keyboard: ("media.mute", "F8"),
            gamepad: ("media.next", "gamepad:button:1"),
        }
        for profile, rows in ((other, {}), (configured, expected)):
            self.profiles.activate(profile)
            self.wait_for_profiles()
            automation = qml(self.session).automation
            self.assertEqual(
                {row["id"]: (row["action"], row["sequence"]) for row in automation.bindings}, rows
            )
        self.assertFalse(automation.background)
        self.assertTrue(automation.remove(True, keyboard))
        self.assertTrue(automation.remove(True, gamepad))

        for profile in (other, configured):
            self.profiles.activate(profile)
            self.wait_for_profiles()
            self.assertFalse(qml(self.session).automation.bindings)
        with closing(ProfileRepository(self.database)) as store:
            self.assertFalse(store.load(configured).automation.bindings)

    def open_flyout(self) -> QQuickItem:
        trigger = next(
            item
            for item in self.visual_items(self.workspace)
            if item.property("text") == self.workspace.property("footerText") and hasattr(item, "click")
        )
        trigger.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        self.assertTrue(self.window.property("popupBlocking"))
        return trigger

    def test_flyout_blocks_hover_and_dismisses_without_selecting_the_underlying_section(self) -> None:
        self.create_window()
        self.open_section("playlists")
        target = self.icon("settings")
        target.setProperty("hoverEnabled", True)
        point = target.mapToScene(target.boundingRect().center()).toPoint()
        QTest.mouseMove(self.window, point)
        self.assertTrue(target.property("hovered"))
        self.open_flyout()
        point.setY(point.y() + 1)
        QTest.mouseMove(self.window, point)
        self.assertFalse(target.property("hovered"))
        QTest.mouseClick(self.window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point)
        self.wait_for_dismissal()
        self.assertTrue(self.icon("playlists").property("current"))

    def test_flyout_commands_share_the_profile_rows_hover_overlay(self) -> None:
        self.create_window()
        self.open_flyout()
        for item in self.visual_items(self.window.contentItem()):
            item.ensurePolished()

        def hover(item: QQuickItem) -> QColor:
            item.setProperty("hoverEnabled", True)
            QTest.mouseMove(self.window, item.mapToScene(item.boundingRect().center()).toPoint())
            self.assertTrue(item.property("hovered"))
            background = require_type(item.property("background"), QQuickItem)
            # Compare the settled colors even if the style animates pointer entry.
            target = require_type(background.property("hoverColor"), QColor)
            changed = QSignalSpy(qml(background).colorChanged)
            deadline = QDeadlineTimer(1500)
            while background.property("color") != target and not deadline.hasExpired():
                changed.wait(deadline.remainingTime())
            self.assertEqual(background.property("color"), target)
            return target

        overlay = hover(self.window.activeFocusItem())
        self.assertGreater(overlay.alpha(), 0)
        for action in ("create", "leave"):
            with self.subTest(action=action):
                self.assertEqual(hover(self.key(Qt.Key.Key_Tab)), overlay)

    def test_flyout_tab_reaches_each_action_then_returns_to_list(self) -> None:
        self.create_window()
        self.open_flyout()
        row = self.window.activeFocusItem()
        create = self.key(Qt.Key.Key_Tab)
        self.assertIsNot(create, row)
        leave = self.key(Qt.Key.Key_Tab)
        manage = self.key(Qt.Key.Key_Tab)
        self.assertEqual(len({row, create, manage, leave}), 4)
        self.assertIs(self.key(Qt.Key.Key_Tab), row)
        for expected in (manage, leave, create, row):
            self.assertIs(self.key(Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier), expected)
        self.key(Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier)
        self.key(Qt.Key.Key_Return)
        self.assertTrue(
            any(
                item.property("managing") and item.isVisible()
                for item in self.visual_items(self.window.contentItem())
            )
        )
        self.key(Qt.Key.Key_Escape)
        self.wait_for_dismissal()

    def control(self, name: str):
        return qml(require_type(self.window.findChild(QObject, name), QObject))

    def opened(self, name: str):
        panel = self.control(name)
        self.assertTrue(wait_until(panel.opened, lambda: bool(panel.property("opened"))))
        return panel

    def file_picker(self, name: str):
        picker = self.control(name)
        self.assertTrue(picker.setProperty("options", QFileDialog.Option.DontUseNativeDialog.value))
        picker.setProperty("currentFolder", QUrl.fromLocalFile(str(self.database.parent)))
        return picker

    def select_file(self, picker: QObject, path: Path) -> None:
        self.assertTrue(picker.property("visible"))
        # Qt's fallback dialog replaces selectedFile from its own editor on accept().
        self.assertTrue(QMetaObject.invokeMethod(picker, "close"))
        self.assertTrue(picker.setProperty("selectedFile", QUrl.fromLocalFile(str(path))))
        self.assertTrue(QMetaObject.invokeMethod(picker, "accepted"))
        self.wait_for_profiles()
        # A hidden fallback popup can still own keyboard focus while its parent is active.
        if self.app.focusWindow() is not self.window:
            self.window.requestActivate()
            self.assertTrue(
                wait_until(self.app.focusWindowChanged, lambda: self.app.focusWindow() is self.window)
            )

    def test_profile_menu_targets_the_current_row_and_restores_focus(self) -> None:
        self.create_window(names=("East", "West"))
        self.activate_window()
        qml(self.workspace).manageRequested.emit()
        members = self.opened("profileManager").property("contentItem")
        self.key(Qt.Key.Key_End)
        row = require_type(members.property("currentItem"), QQuickItem)
        self.key(Qt.Key.Key_F10, Qt.KeyboardModifier.ShiftModifier)
        menu = self.opened("profileMenu")
        self.assertIs(self.key(Qt.Key.Key_Tab), self.control("editProfile"))
        self.assertIs(self.key(Qt.Key.Key_Tab), self.control("exportProfile"))
        self.assertIs(
            self.key(Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier), self.control("editProfile")
        )
        self.key(Qt.Key.Key_Escape)
        self.assertTrue(wait_until(menu.closed, lambda: not menu.property("visible")))
        self.assertTrue(row.hasActiveFocus())
        point = row.mapToScene(row.boundingRect().center()).toPoint()
        QTest.mouseClick(self.window, Qt.MouseButton.RightButton, Qt.KeyboardModifier.NoModifier, point)
        self.opened("profileMenu")
        self.control("editProfile").click()
        self.opened("profileEditor")
        self.assertEqual(self.window.activeFocusItem().property("text"), "West")
        self.key(Qt.Key.Key_Escape)
        self.opened("profileManager")
        QTest.mouseClick(self.window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point)
        self.opened("profileEditor")
        self.assertEqual(self.window.activeFocusItem().property("text"), "West")
        self.assertIsNone(self.profiles.property("session"))

    def test_export_and_import_from_manage_keep_the_active_session(self) -> None:
        self.create_window()
        self.activate_window()
        active = self.session
        self.open_flyout()
        self.key(Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier)
        self.key(Qt.Key.Key_Return)
        manager = self.opened("profileManager")
        row = require_type(manager.property("contentItem").property("currentItem"), QQuickItem)
        more = next(i for i in self.visual_items(row) if i.property("glyph") == "more")
        point = more.mapToScene(more.boundingRect().center()).toPoint()
        QTest.mouseClick(self.window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point)
        self.opened("profileMenu")
        self.control("exportProfile").click()
        review = self.opened("profileReview")
        self.assertFalse(review.property("skipped"))
        exporter = self.file_picker("profileExport")
        self.control("confirmProfileTransfer").click()
        path = self.database.parent / "East #1.solinprofile"
        active.settings.setVolume(0.42)
        self.select_file(exporter, path)
        self.assertTrue(path.is_file())
        feedback = self.control("profileFeedback")
        self.assertTrue(feedback.property("visible"))
        feedback.close()
        self.opened("profileManager")
        importer = self.file_picker("profileImport")
        self.control("manageImport").click()
        self.select_file(importer, path)
        self.opened("profileReview")
        name = review.property("profileName")
        self.assertNotIn(name, self.catalog)
        self.assertFalse(review.property("skipped"))
        self.control("confirmProfileTransfer").click()
        self.wait_for_profiles()
        self.opened("profileManager")
        self.assertIs(active, self.session)
        self.assertNotEqual(self.catalog[name], active.profile_id)
        with closing(ProfileRepository(self.database)) as store:
            self.assertEqual(store.load(self.catalog[name]).options.volume, 0.42)
        self.assertTrue(feedback.property("visible"))
        self.assertIn(name, feedback.property("text"))

    def test_failed_flush_prevents_exporting_stale_settings(self) -> None:
        self.create_window()
        path = self.database.parent / "Existing.solinprofile"
        path.write_bytes(b"previous export")
        session = self.session
        exported = QSignalSpy(self.profiles.profileExported)
        with (
            self.assertLogs("solin.features.profiles.worker"),
            patch.object(ProfileRepository, "update", side_effect=OSError),
        ):
            session.settings.setVolume(0.33)
            self.profiles.exportProfile(session.profile_id, QUrl.fromLocalFile(str(path)))
            self.wait_for_profiles()
        self.assertEqual(self.opened("profileFailure").property("reason"), "save")
        self.assertIs(self.session, session)
        self.assertTrue(session.settings.pending)
        self.assertEqual(exported.count(), 0)
        self.assertEqual(path.read_bytes(), b"previous export")

    def test_failed_close_keeps_the_reviewed_profile_available_for_confirmation(self) -> None:
        self.create_window()
        self.activate_window()
        path = self.database.with_suffix(".solinprofile")
        active = self.session
        with closing(ProfileRepository(self.database)) as store:
            store.export_profile(active.profile_id, path)
        self.profiles.inspectProfile(QUrl.fromLocalFile(str(path)))
        self.wait_for_profiles()
        review = self.opened("profileReview")
        name = review.property("profileName")
        with (
            self.assertLogs("solin.features.profiles.worker"),
            patch.object(ProfileRepository, "update", side_effect=OSError),
        ):
            active.settings.setVolume(0.33)
            self.assertFalse(self.window.close())
            self.wait_for_profiles()
        failure = self.opened("profileFailure")
        self.assertEqual(failure.property("reason"), "close")
        self.key(Qt.Key.Key_Escape)
        self.assertTrue(wait_until(failure.closed, lambda: not failure.property("visible")))
        self.assertTrue(review.property("opened"))
        self.control("confirmProfileTransfer").click()
        self.wait_for_profiles()
        self.assertIn(name, self.catalog)
        self.assertIs(self.session, active)
        self.assertFalse(active.settings.pending)

    def test_first_import_previews_omissions_and_waits_for_explicit_selection(self) -> None:
        self.create_window(names=())
        self.activate_window()
        path = self.database.parent / "Future.solinprofile"
        with closing(ProfileRepository(self.database.with_name("source.sqlite3"))) as store:
            store.export_profile(store.create("North"), path)
        with ZipFile(path) as archive:
            entries = {name: archive.read(name) for name in archive.namelist()}
        manifest = json.loads(entries["manifest.json"])
        manifest["profile"]["settings"]["options"].update({f"future_{i}": True for i in range(50)})
        entries["manifest.json"] = json.dumps(manifest).encode()
        with ZipFile(path, "w") as archive:
            for name, data in entries.items():
                archive.writestr(name, data)
        # Load the lazy flow before the setup button opens the platform dialog.
        self.assertTrue(QMetaObject.invokeMethod(self.window, "actions"))
        picker = self.file_picker("profileImport")
        for cancel in (True, False):
            self.control("setupImport").click()
            self.select_file(picker, path)
            review = self.opened("profileReview")
            self.assertFalse(self.catalog)
            self.assertEqual(review.property("profileName"), "North")
            pane = require_type(review.property("contentItem"), QQuickItem)
            labels = "\n".join(
                i.property("text") for i in self.visual_items(pane) if i.isVisible() and i.property("text")
            ).casefold()
            self.assertIn("future 0", labels)
            self.assertIn("future 49", labels)
            self.assertIs(self.key(Qt.Key.Key_Tab), pane)
            self.key(Qt.Key.Key_PageDown)
            self.assertGreater(pane.property("contentY"), 0)
            if cancel:
                self.key(Qt.Key.Key_Escape)
                self.wait_for_dismissal()
                self.profiles.confirmImport()
                self.assertFalse(self.profiles.busy)
                self.assertFalse(self.catalog)
        self.control("confirmProfileTransfer").click()
        self.wait_for_profiles()
        self.wait_for_dismissal()
        self.assertIsNone(self.profiles.property("session"))
        self.key(Qt.Key.Key_Return)
        self.wait_for_profiles()
        self.assertEqual(self.session.profile_id, self.catalog["North"])

    def test_desktop_profiles_are_reviewed_individually_before_session_selection(self) -> None:
        directory = Path(self.enterContext(TemporaryDirectory()))
        first = directory / "First #1.SOLINPROFILE"
        second = directory / "Second.solinprofile"
        playlist = directory / "Songs.solinplaylist"
        export_native_playlist({"name": "Songs", "items": []}, playlist)
        with closing(ProfileRepository(directory / "source.sqlite3")) as source:
            source.export_profile(source.create("First"), first)
            source.export_profile(source.create("Second"), second)
        router = owned(self, FileOpen(self.app))
        self.addCleanup(router.close)
        self.assertTrue(router.enqueue((str(playlist), str(first), str(second))))
        self.create_window(names=(), file_open=router)
        self.activate_window()
        self.assertTrue(wait_until(self.profiles.importReady, lambda: self.window.property("popupBlocking")))
        review = self.opened("profileReview")
        self.assertEqual(review.property("profileName"), "First")
        self.assertFalse(self.catalog)
        self.key(Qt.Key.Key_Escape)
        self.assertTrue(
            wait_until(self.profiles.importReady, lambda: review.property("profileName") == "Second")
        )
        self.opened("profileReview")
        self.assertFalse(self.catalog)
        self.control("confirmProfileTransfer").click()
        self.wait_for_profiles()
        self.wait_for_dismissal()
        self.assertEqual(set(self.catalog), {"Second"})
        self.assertIsNone(self.profiles.property("session"))
        self.profiles.activate(self.catalog["Second"])
        self.wait_for_profiles()
        active = self.session
        playlists = require_type(active.property("playlists"), Playlists)
        self.assertTrue(wait_until(playlists.saved, lambda: bool(playlists.items)))
        self.assertEqual([entry.name for entry in playlists.items.values()], ["Songs"])
        self.assertTrue(router.enqueue((str(first),)))
        self.assertTrue(
            wait_until(self.profiles.importReady, lambda: review.property("profileName") == "First")
        )
        self.opened("profileReview")
        self.control("confirmProfileTransfer").click()
        self.wait_for_profiles()
        self.assertIs(self.session, active)
        self.assertEqual(set(self.catalog), {"First", "Second"})

    def test_invalid_profile_returns_to_manage_without_legacy_import_actions(self) -> None:
        self.create_window(names=("East", "West"))
        self.activate_window()
        qml(self.workspace).manageRequested.emit()
        manager = self.opened("profileManager")
        path = self.database.parent / "Invalid.solinprofile"
        path.write_bytes(b"broken")
        picker = self.file_picker("profileImport")
        self.control("manageImport").click()
        with self.assertLogs("solin.features.profiles.worker"):
            self.select_file(picker, path)
        failure = self.opened("profileFailure")
        self.assertEqual(failure.property("reason"), "profileRead")
        self.assertFalse(self.control("skipProfileImport").isVisible())
        self.assertFalse(self.control("profileReview").property("visible"))
        self.key(Qt.Key.Key_Escape)
        self.assertTrue(wait_until(failure.closed, lambda: not failure.property("visible")))
        self.assertTrue(manager.property("activeFocus"))
        self.assertEqual(set(self.catalog), {"East", "West"})

    def test_flyout_dismissal_and_switch_confirmation_keep_selection(self) -> None:
        self.open_second_profile()
        open_playlist(self, temporary=True)
        original = self.session
        trigger = self.open_flyout()
        self.key(Qt.Key.Key_Escape)
        self.wait_for_dismissal()
        self.assertTrue(trigger.hasActiveFocus())
        self.assertTrue(self.icon("playlists").property("current"))
        qml(trigger).click()
        self.key(Qt.Key.Key_Home)
        self.key(Qt.Key.Key_Return)
        self.assertTrue(self.window.property("popupBlocking"))
        self.key(Qt.Key.Key_Escape)
        self.wait_for_dismissal()
        self.assertIs(self.session, original)
        self.assertTrue(qml(original).playlists.hasTemporary)
        qml(trigger).click()
        self.key(Qt.Key.Key_Home)
        self.key(Qt.Key.Key_Return)
        self.accept_confirmation()
        self.assertEqual(self.session.profile_id, self.catalog["First"])

    def accept_confirmation(self) -> None:
        confirmation = next(
            item for item in self.window.findChildren(QObject) if item.property("deleting") is not None
        )
        self.assertTrue(confirmation.property("visible"))
        qml(confirmation).accept()
        self.wait_for_profiles()

    def request_new_profile(self) -> None:
        self.open_flyout()
        self.key(Qt.Key.Key_Tab)
        self.key(Qt.Key.Key_Return)

    def test_new_profile_confirms_before_teardown_and_back_returns_to_picker(self) -> None:
        self.create_window()
        open_playlist(self, temporary=True)
        original = self.session
        key = original.profile_id
        self.request_new_profile()
        self.assertTrue(self.window.property("popupBlocking"))
        self.key(Qt.Key.Key_Escape)
        self.wait_for_dismissal()
        self.assertIs(self.session, original)
        self.assertTrue(self.icon("playlists").property("current"))
        self.assertTrue(qml(original).playlists.hasTemporary)

        self.request_new_profile()
        self.accept_confirmation()
        self.wait_for_dismissal()
        self.assertIsNone(self.profiles.property("session"))
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertFalse(self.engine.findChildren(ProfileSession))
        self.assertFalse(self.engine.findChildren(Playback))
        self.assertTrue(self.window.property("canGoBack"))
        self.key(Qt.Key.Key_Return)
        self.assertTrue(self.key(Qt.Key.Key_B).property("text"))
        self.back(Qt.FocusReason.ShortcutFocusReason)
        self.assertTrue(self.window.property("canGoBack"))
        self.back(Qt.FocusReason.ShortcutFocusReason)
        self.assertFalse(self.window.property("canGoBack"))
        self.assertIsNone(self.profiles.property("session"))
        self.assertEqual(list(self.catalog.values()), [key])
        self.key(Qt.Key.Key_Return)
        self.wait_for_profiles()
        self.assertEqual(self.session.profile_id, key)
        self.assertFalse(qml(self.session).playlists.hasTemporary)
        self.assertTrue(self.icon("meetings").property("current"))

    def test_clean_new_profile_starts_with_system_preferences_and_no_session(self) -> None:
        self.create_window()
        system = self.window.property("systemLanguage")
        language = "en_US" if system == "pt_BR" else "pt_BR"
        qml(self.workspace).languageChosen.emit(language)
        qml(self.workspace).themeChosen.emit(Qt.ColorScheme.Dark.value)
        self.request_new_profile()
        self.wait_for_profiles()
        self.wait_for_dismissal()
        self.assertIsNone(self.profiles.property("session"))
        self.assertEqual(self.window.property("locale").name(), system)
        self.assertEqual(self.window.property("themePreference"), Qt.ColorScheme.Unknown.value)
        self.assertTrue(self.window.property("canGoBack"))
        self.key(Qt.Key.Key_Return)
        self.choose_media()
        self.key(Qt.Key.Key_B)
        self.key(Qt.Key.Key_Return)
        self.profiles.create("Ignored", {})
        self.wait_for_profiles()
        self.assertEqual(len(self.catalog), 2)
        self.assertNotEqual(self.session.profile_id, self.catalog["First"])
        self.assertTrue(self.icon("meetings").property("current"))

    def test_failed_creation_keeps_the_draft_without_reopening_the_old_session(self) -> None:
        self.create_window()
        self.request_new_profile()
        self.wait_for_profiles()
        self.wait_for_dismissal()
        self.key(Qt.Key.Key_Return)
        self.choose_media("T")
        field = self.key(Qt.Key.Key_B)
        draft = field.property("text")
        with (
            self.assertLogs("solin.features.profiles.worker"),
            patch.object(ProfileRepository, "create", side_effect=OSError),
        ):
            self.key(Qt.Key.Key_Return)
            self.wait_for_profiles()
        self.assertTrue(self.window.property("popupBlocking"))
        self.key(Qt.Key.Key_Escape)
        self.wait_for_dismissal()
        self.assertIsNone(self.profiles.property("session"))
        self.assertEqual(len(self.catalog), 1)
        self.assertTrue(self.window.property("canGoBack"))
        self.assertEqual(field.property("text"), draft)
        field.forceActiveFocus()
        self.key(Qt.Key.Key_Return)
        self.wait_for_profiles()
        self.assertEqual(self.session.profile_id, self.catalog[draft])
        self.assertEqual(self.session.settings.media_code, "T")

    def test_create_cannot_replace_an_active_session(self) -> None:
        self.create_window()
        original = self.session
        self.profiles.create("Blocked", {})
        self.wait_for_profiles()
        self.assertIs(self.session, original)
        self.assertEqual(len(self.catalog), 1)

    def request_leave(self) -> None:
        self.open_flyout()
        self.key(Qt.Key.Key_Tab)
        self.key(Qt.Key.Key_Tab)
        self.key(Qt.Key.Key_Return)

    def test_leave_returns_to_picker_with_a_single_profile(self) -> None:
        self.create_window()
        key = self.session.profile_id
        qml(self.workspace).themeChosen.emit(Qt.ColorScheme.Dark.value)
        self.request_leave()
        self.wait_for_profiles()
        self.assertIsNone(self.profiles.property("session"))
        self.assertEqual(list(self.catalog.values()), [key])
        self.assertEqual(self.window.property("themePreference"), Qt.ColorScheme.Unknown.value)
        self.key(Qt.Key.Key_Return)
        self.wait_for_profiles()
        self.assertEqual(self.session.profile_id, key)
        self.assertEqual(self.window.property("themePreference"), Qt.ColorScheme.Dark.value)

    def test_leave_warns_before_discarding_temporary_data(self) -> None:
        self.create_window()
        open_playlist(self, temporary=True)
        original = self.session
        for cancel in (True, False):
            self.request_leave()
            self.assertIs(self.session, original)
            if cancel:
                self.key(Qt.Key.Key_Escape)
                self.wait_for_dismissal()
                self.assertTrue(qml(original).playlists.hasTemporary)
            else:
                self.accept_confirmation()
        self.assertIsNone(self.profiles.property("session"))
        self.wait_for_dismissal()
        self.key(Qt.Key.Key_Return)
        self.wait_for_profiles()
        self.assertFalse(self.session.player.hasSession)

    def wait_for_dismissal(self) -> None:
        if self.window.property("popupBlocking"):
            self.assertTrue(QSignalSpy(qml(self.window).popupBlockingChanged).wait(1500))
        self.assertFalse(self.window.property("popupBlocking"))

    def test_save_error_keeps_keyboard_focus_when_the_profile_flyout_finishes_closing(self) -> None:
        self.create_window()
        self.open_flyout()
        flyout = require_type(self.window.findChild(QObject, "profileFlyout"), QObject)
        dialog = require_type(self.window.findChild(QObject, "profileFailure"), QObject)
        self.key(Qt.Key.Key_Escape)
        # Deliver the storage error before the event loop can finish the flyout's exit.
        self.profiles.failed.emit("save")
        self.assertTrue(wait_until(qml(flyout).closed, lambda: not flyout.property("visible")))
        self.assertTrue(wait_until(qml(dialog).opened, lambda: bool(dialog.property("opened"))))
        self.assertTrue(dialog.property("activeFocus"))
        self.key(Qt.Key.Key_Escape)
        self.wait_for_dismissal()

    def test_write_failure_stops_switch_and_retains_changes_for_retry(self) -> None:
        self.create_window()
        session = self.session
        session.settings.setVolume(0.9)
        failed = QSignalSpy(self.profiles.failed)
        with (
            self.assertLogs("solin.features.profiles.worker"),
            patch.object(ProfileRepository, "update", side_effect=OSError),
        ):
            self.request_new_profile()
            self.wait_for_profiles()
        self.assertEqual(failed.count(), 1)
        self.assertIs(self.session, session)
        self.assertTrue(self.icon("meetings").property("current"))
        self.key(Qt.Key.Key_Escape)
        self.wait_for_dismissal()
        session.settings.setLoop(True)
        self.profiles.leave()
        self.wait_for_profiles()
        self.assertIsNone(self.profiles.property("session"))
        self.assertFalse(self.window.property("canGoBack"))
        with closing(ProfileRepository(self.database)) as store:
            saved = store.load(session.profile_id)
        self.assertEqual(saved.options.volume, 0.9)
        self.assertTrue(saved.options.loop)

    def test_no_automatic_replacement_on_corrupt_database(self) -> None:
        path = Path(self.enterContext(TemporaryDirectory())) / "invalid.sqlite"
        path.write_bytes(b"broken catalog")
        with self.assertLogs("solin.features.profiles.worker"):
            self.create_window(database=path)
        self.assertFalse(self.catalog)
        self.assertIsNone(self.profiles.property("session"))
        self.assertTrue(self.window.property("popupBlocking"))
        self.assertEqual(path.read_bytes(), b"broken catalog")

    def test_confirmed_switch_discards_import_while_destination_is_loading(self) -> None:
        self.open_second_profile()
        first = self.catalog["First"]
        original = self.session
        original.settings.setVolume(0.4)
        reading, release_scan, release_store = Event(), Event(), Event()
        self.addCleanup(release_store.set)
        self.addCleanup(release_scan.set)
        tree = open_playlist(self)
        published = QSignalSpy(tree.imported)
        load = ProfileRepository.load

        def delayed_load(store: ProfileRepository, key: str) -> ProfileData:
            if key == first:
                release_store.wait(5)
            return load(store, key)

        def scan(source: str) -> None:
            reading.set()
            release_scan.wait(5)

        with (
            patch("solin.features.media_tree.scanner.read_file", scan),
            patch.object(ProfileRepository, "load", delayed_load),
        ):
            tree.addFiles([QUrl("file:///pending.wav")], "", "")
            self.assertTrue(reading.wait(5))
            self.profiles.activate(first)
            original.settings.setVolume(0.9)
            release_scan.set()
            wait_for_signal(tree.scanChanged)
            self.assertEqual(published.count(), 0)
            self.assertTrue(self.profiles.busy)
            self.assertEqual(original.settings.data.options.volume, 0.4)
            release_store.set()
            self.wait_for_profiles()
        self.assertEqual(self.session.profile_id, first)

    def test_switch_vetoes_a_pending_play_request_before_destination_load(self) -> None:
        simulate_playback(self)
        self.open_second_profile()
        player = self.session.player
        transport = require_type(player.findChild(Transport), Transport)
        player.request(tracks(1), "0")
        self.profiles.activate(self.catalog["First"])
        self.wait_for_profiles()
        self.assertIsNot(self.session.player, player)
        self.assertFalse(transport.commands)

    def test_switch_waits_for_transport_exit_after_successful_storage(self) -> None:
        simulate_playback(self)
        self.open_second_profile()
        player = self.session.player
        start_playback(player, 1, 0)
        transport = require_type(player.findChild(Transport), Transport)
        self.assertTrue(transport.running)
        self.profiles.activate(self.catalog["First"])
        wait_for_signal(self.profiles.retiring)
        self.assertTrue(self.profiles.busy)
        self.assertTrue(transport.closing)
        self.assertIs(self.session.player, player)
        transport.finish()
        self.wait_for_profiles()
        self.assertIsNot(self.session.player, player)
        self.assertFalse(self.session.player.hasSession)

    def test_close_waits_asynchronously_for_the_active_transport(self) -> None:
        simulate_playback(self)
        self.create_window()
        player = self.session.player
        start_playback(player)
        transport = require_type(player.findChild(Transport), Transport)
        ready = QSignalSpy(self.profiles.closeReady)
        self.assertFalse(self.profiles.requestClose())
        self.assertTrue(transport.closing)
        self.assertFalse(self.profiles.requestClose())
        self.assertEqual(ready.count(), 0)
        transport.finish()
        self.wait_for_profiles()
        self.assertEqual(ready.count(), 1)
        self.assertTrue(self.profiles.requestClose())

    def test_idle_window_closes_without_confirmation(self) -> None:
        self.create_window()
        self.window.show()
        self.close_window_without_confirmation()

    def test_profile_switch_restores_window_without_mixing_layouts(self) -> None:
        self.open_second_profile()
        self.window.show()
        self.window.setGeometry(QRect(45, 54, 700, 534))
        self.app.processEvents()
        second = self.window.geometry()
        self.profiles.activate(self.catalog["First"])
        self.wait_for_profiles()
        self.window.setGeometry(QRect(65, 68, 712, 548))
        first = self.window.geometry()
        self.profiles.activate(self.catalog["Second"])
        self.wait_for_profiles()
        self.assertEqual(self.window.geometry(), second)
        self.profiles.activate(self.catalog["First"])
        self.wait_for_profiles()
        self.assertEqual(self.window.geometry(), first)

    def test_missing_display_restores_oversized_window_inside_the_primary_work_area(self) -> None:
        path = Path(self.enterContext(TemporaryDirectory())) / "profiles.sqlite"
        placement = WindowPlacement("offline", -4000, 600, 12000, 8000, "normal")
        with closing(ProfileRepository(path)) as store:
            store.create("Local", ProfileData(window=placement))
        self.create_window(database=path, native_frame=True)
        self.window.show()
        area = self.app.primaryScreen().availableGeometry()
        self.assertTrue(area.contains(self.window.geometry()))
        self.assertGreaterEqual(self.window.width(), self.window.minimumWidth())
        self.assertGreaterEqual(self.window.height(), self.window.minimumHeight())

    def move_before_reopening(self) -> QRect:
        self.create_window()
        self.window.show()
        self.window.setGeometry(QRect(40, 51, 712, 548))
        prefs = self.session.settings
        self.assertTrue(wait_until(prefs.changed, lambda: prefs.data.window is not None))
        return self.window.geometry()

    def test_reopen_maximized_preserves_the_normal_bounds(self) -> None:
        normal = self.move_before_reopening()
        self.window.showMaximized()
        self.close_window_without_confirmation()
        self.create_window(database=self.database)
        self.window.show()
        self.assertEqual(self.window.windowState(), Qt.WindowState.WindowMaximized)
        self.window.showNormal()
        self.app.processEvents()
        self.assertEqual(self.window.geometry(), normal)

    def test_reopen_after_minimize_preserves_the_last_visible_window(self) -> None:
        normal = self.move_before_reopening()
        self.window.showMinimized()
        self.close_window_without_confirmation()
        self.create_window(database=self.database)
        self.window.show()
        self.assertEqual(self.window.windowState(), Qt.WindowState.WindowNoState)
        self.assertEqual(self.window.geometry(), normal)

    def test_window_close_with_temporary_playlist_allows_cancel(self) -> None:
        self.create_window()
        self.window.show()
        open_playlist(self, temporary=True)
        current = self.session
        self.assertFalse(self.window.close())
        self.assertTrue(self.window.property("popupBlocking"))
        self.assertFalse(self.profiles.busy)
        self.assertFalse(self.window.close())
        self.assertTrue(self.window.isVisible())
        self.key(Qt.Key.Key_Escape)
        self.wait_for_dismissal()
        self.assertIs(self.session, current)
        self.assertTrue(self.window.isVisible())
        current.settings.setVolume(0.42)
        self.confirm_window_close()
        self.assertFalse(self.window.isVisible())

    def test_new_playback_requires_review_before_close(self) -> None:
        simulate_playback(self)
        self.create_window()
        self.window.show()
        open_playlist(self, temporary=True)
        self.assertFalse(self.window.close())
        dialog = require_type(self.window.findChild(QObject, "sessionConfirmation"), QObject)
        body = require_type(dialog.property("contentItem"), QQuickItem)
        prior = body.property("text")
        start_playback(self.session.player)
        qml(dialog).accept()
        self.assertTrue(wait_until(qml(dialog).opened, lambda: bool(dialog.property("opened"))))
        self.assertNotEqual(body.property("text"), prior)
        self.assertTrue(self.window.isVisible())
        self.assertFalse(self.profiles.busy)
        qml(dialog).reject()
        self.wait_for_dismissal()
        self.assertTrue(self.session.player.hasSession)

    def test_closing_flushes_coalesced_edits(self) -> None:
        path = Path(self.enterContext(TemporaryDirectory())) / "profiles.sqlite"
        with closing(ProfileRepository(path)) as store:
            key = store.create("Local")
            self.create_window(database=path)
            preferences = self.session.settings
            self.assertIs(preferences.data.options.loop, False)
            preferences.setLoop(True)
            preferences.setVolume(0.2)
            preferences.setVolume(0.7)
            ready = QSignalSpy(self.profiles.closeReady)
            self.assertFalse(self.profiles.requestClose())
            self.wait_for_profiles()
            self.assertEqual(ready.count(), 1)
            self.assertIs(store.load(key).options.loop, True)
            self.assertEqual(store.load(key).options.volume, 0.7)

    def test_shutdown_retries_an_unacknowledged_write_with_newer_changes(self) -> None:
        self.create_window()
        profile = self.session.profile_id
        settings = self.session.settings
        update = ProfileRepository.update
        started = Event()

        def fail_once(store: ProfileRepository, key: str, changes: Changes) -> None:
            if not started.is_set():
                started.set()
                raise OSError("first write failed")
            update(store, key, changes)

        with (
            self.assertLogs("solin.features.profiles.worker"),
            patch.object(ProfileRepository, "update", fail_once),
        ):
            settings.setLoop(True)
            settings.setVolume(0.25)
            self.profiles.retrySave()
            self.assertTrue(started.wait(5))
            settings.setVolume(0.75)
            self.profiles.shutdown()
        with closing(ProfileRepository(self.database)) as store:
            saved = store.load(profile)
        self.assertTrue(saved.options.loop)
        self.assertEqual(saved.options.volume, 0.75)

    def test_shutdown_cannot_activate_a_prepared_profile_during_cancellation(self) -> None:
        self.open_second_profile()
        reading, release = Event(), Event()
        changed = QSignalSpy(self.profiles.sessionChanged)

        def scan(source: str) -> None:
            reading.set()
            release.wait(5)

        tree = open_playlist(self)
        with patch("solin.features.media_tree.scanner.read_file", scan):
            tree.addFiles([QUrl("file:///slow.wav")], "", "")
            self.assertTrue(reading.wait(5))
            self.profiles.retiring.connect(release.set)
            tree.scanChanged.connect(self.profiles.shutdown)
            self.profiles.activate(self.catalog["First"])
            wait_for_signal(tree.scanChanged)
            self.assertFalse(tree.scanning)
            self.assertEqual(changed.count(), 0)
