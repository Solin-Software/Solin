"""Tool availability, keyboard docking and settings are driven by the profile."""

from unittest.mock import patch

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest

from solin.features.profiles.session import ProfileSession
from solin.features.timer.clock_output import ClockOutput
from solin.features.timer.workbook import WorkbookLookup
from solin.platform import screen_share
from tests.support.qml import QQmlListReference, qml, require_type
from tests.support.signals import wait_for_signal, wait_until
from tests.support.window_case import WindowTestCase


class ZoomWorkspaceTests(WindowTestCase):
    def find(self, name: str):
        self.engine.incubationController().incubateFor(1000)
        return next(
            (
                qml(item)
                for item in self.visual_items(self.window.contentItem())
                if item.isVisible() and (item.objectName() == name or item.property("glyph") == name)
            ),
            None,
        )

    def settings(self):
        self.open_section("settings")
        page = next(
            item for item in self.visual_items(self.window.contentItem()) if hasattr(item, "openShortcuts")
        )
        categories = QQmlListReference(page, "categories")
        index = next(
            i for i in range(categories.count()) if categories.at(i).property("glyph") == "automation"
        )
        qml(page).selectCategory(index, False)
        return self.find("zoomEnabled")

    def test_unsupported_platform_omits_tool_and_setting(self):
        with patch("solin.features.profiles.session.sys") as platform:
            platform.platform = "linux"
            self.create_window()
        self.window.show()
        self.assertIsNone(self.find("quick_zoom"))
        self.assertIsNone(self.settings())

    def raise_timer_hand(self, platform_name: str):
        self.enterContext(patch.object(WorkbookLookup, "request"))
        with patch("solin.features.profiles.session.sys") as platform:
            platform.platform = platform_name
            self.create_window()
        self.window.show()
        session = require_type(self.profiles.property("session"), ProfileSession)
        clock = require_type(session.findChild(ClockOutput), ClockOutput)
        clock.set_remote_hand_available(True)
        self.open_section("timer")
        self.assertTrue(wait_until(session.timers.saved, lambda: session.timers.plan is not None))
        hand = self.find("timerManualHandButton")
        assert hand is not None
        hand.click()
        self.assertTrue(clock.hand_alert.manual)
        return hand

    def test_remote_timer_hand_works_without_zoom(self):
        self.raise_timer_hand("linux")
        self.assertIsNone(self.find("quick_zoom"))

    def test_timer_and_windows_zoom_panel_control_the_same_manual_hand(self):
        hand = self.raise_timer_hand("win32")
        zoom = self.find("quick_zoom")
        assert zoom is not None
        zoom.click()
        tabs = self.find("zoomTabs")
        assert tabs is not None
        button = self.find("manualHand")
        assert button is not None
        self.assertTrue(button.property("checked"))
        tabs.setCurrentIndex(1)
        button.click()
        self.assertFalse(hand.property("checked"))

    def test_share_setup_is_independent_of_the_windows_tool(self):
        with (
            patch("solin.features.profiles.session.sys") as platform,
            patch.object(screen_share, "supported", return_value=True),
            patch.object(screen_share, "macos_accessibility_trusted", return_value=True),
        ):
            platform.platform = "linux"
            self.create_window()
        self.window.show()
        self.assertIsNone(self.settings())
        settings = require_type(self.profiles.property("session"), ProfileSession).settings
        enable, shortcut, target = (self.find(name) for name in ("autoShare", "shareShortcut", "shareTarget"))
        assert enable and shortcut and target
        self.assertFalse(enable.isEnabled())
        shortcut.click()
        QTest.keyClick(self.window, Qt.Key.Key_S, Qt.KeyboardModifier.AltModifier)
        QTest.keyClick(self.window, Qt.Key.Key_Return)
        self.assertEqual(settings.shareHotkey, "Alt+S")
        self.assertFalse(enable.isEnabled())
        target.click()
        picker = next(w for w in QGuiApplication.topLevelWindows() if w.objectName() == "shareTargetPicker")
        self.assertTrue(QTest.qWaitForWindowExposed(picker))
        point = QPoint(100, 200)
        scale = picker.property("scaleFactor")
        QTest.mouseClick(picker, Qt.MouseButton.LeftButton, pos=point)
        self.assertEqual((settings.shareX, settings.shareY), (round(100 * scale), round(200 * scale)))
        self.assertTrue(enable.isEnabled())
        enable.click()
        self.assertTrue(settings.autoShare)

    def test_song_link_tracks_the_profile_without_reopening_the_tool(self):
        with patch("solin.features.profiles.session.sys") as platform:
            platform.platform = "win32"
            self.create_window()
        self.window.show()
        button = self.find("quick_zoom")
        assert button is not None
        button.click()
        settings = require_type(self.profiles.property("session"), ProfileSession).settings
        self.assertIsNone(self.find("backgroundSongLink"))
        settings.set_background_song(enabled=True)
        link = self.find("backgroundSongLink")
        assert link is not None
        self.assertFalse(link.property("checked"))
        link.click()
        self.assertTrue(settings.data.zoom.background_song_link)
        settings.set_background_song(enabled=False)
        self.assertIsNone(self.find("backgroundSongLink"))
        settings.set_background_song(enabled=True)
        self.assertTrue(link.isVisible())
        self.assertTrue(link.property("checked"))

    def test_disabled_tool_unmounts_and_restores_its_dock(self):
        with patch("solin.features.profiles.session.sys") as platform:
            platform.platform = "win32"
            self.create_window()
        self.show_wide_workspace()
        button = self.find("quick_zoom")
        assert button is not None
        button.click()
        pin = self.find("dock-right")
        assert pin is not None
        pin.click()
        if self.window.property("popupBlocking"):
            wait_for_signal(qml(self.window).popupBlockingChanged)
        self.assertIsNotNone(self.find("zoomPanel"))
        toggle = self.settings()
        assert toggle is not None
        self.assertTrue(toggle.property("checked"))
        toggle.click()
        self.assertIsNone(self.find("zoomPanel"))
        self.assertIsNone(self.find("quick_zoom"))
        toggle.click()
        self.assertIsNotNone(self.find("zoomPanel"))
        self.assertTrue(self.expanded(button))
