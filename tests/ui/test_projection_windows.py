import os
from unittest.mock import patch

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QCursor, QGuiApplication, QWindow
from PySide6.QtQuick import QQuickWindow
from PySide6.QtTest import QSignalSpy, QTest

from solin.features.monitors.displays import Display, DisplayTopology
from solin.features.monitors.presenter import Monitors
from solin.features.playback.presenter import Playback
from solin.features.profiles.preferences import Preferences
from tests.support.qml import require_type
from tests.support.signals import wait_until
from tests.support.window_case import ShellCase


class DisplayConnectionTests(ShellCase):
    def setUp(self):
        if required := os.environ.get("SOLIN_TEST_SECONDARIES"):
            self.assertEqual(len(self.app.screens()), 1 + int(required))
        if len(self.app.screens()) < 2:
            self.skipTest("Requires a secondary desktop display")
        super().setUp()

    def _verify_placement(self) -> list[QWindow]:
        monitors = require_type(self.engine.findChild(Monitors), Monitors)
        self.assertTrue(monitors.setAll(False))
        self.window.show()
        self.assertTrue(QTest.qWaitForWindowExposed(self.window))
        self.assertTrue(monitors.setAll(True))
        outputs = {
            w.property("handle"): w
            for w in self.app.topLevelWindows()
            if w.isVisible() and w.property("monitors") is monitors
        }
        self.assertCountEqual(outputs, monitors.active_handles())
        for window in outputs.values():
            self.assertTrue(QTest.qWaitForWindowExposed(window))
            self.assertTrue(wait_until(window.opacityChanged, lambda w=window: w.opacity() == 1))
        self.assertCountEqual(
            [w.screen() for w in outputs.values()],
            [s for s in self.app.screens() if s != self.app.primaryScreen()],
        )
        for row in monitors.screen_rows():
            window = outputs[row["handle"]]
            screen = window.screen()
            self.assertEqual(screen.model().strip() or screen.name().strip(), row["name"])
            self.assertEqual(window.geometry(), screen.geometry())
        return list(outputs.values())

    def test_present_each_output_on_its_own_secondary_screen(self):
        self._verify_placement()

    def test_shared_spaces_cover_secondary_displays_without_native_fullscreen(self):
        if self.app.platformName() != "cocoa":
            self.skipTest("Spaces are managed by AppKit")
        with patch("solin.platform.display_output._screens_have_separate_spaces", return_value=False):
            outputs = self._verify_placement()
        for window in outputs:
            self.assertTrue(window.flags() & Qt.WindowType.FramelessWindowHint)
            self.assertNotEqual(window.windowState(), Qt.WindowState.WindowFullScreen)

    def test_enumeration_after_native_window_assignment(self):
        monitors = require_type(self.engine.findChild(Monitors), Monitors)
        handles = monitors.active_handles()
        self.assertTrue(handles)
        self.window.show()
        self.assertTrue(QTest.qWaitForWindowExposed(self.window))
        # Assigning the audience window to another screen can retire the primary's
        # Python wrapper while both screens remain connected.
        monitors.setWindowed(True)
        self.assertEqual(monitors.active_handles(), [*handles, "windowed"])
        monitors.setWindowed(False)
        self.assertEqual(monitors.active_handles(), handles)


class ProjectionWindowTests(ShellCase):
    def setUp(self):
        self.screens: tuple[Display, ...] = ()
        self.enterContext(patch.object(DisplayTopology, "secondary", side_effect=lambda: self.screens))
        self.enterContext(patch.object(DisplayTopology, "place", side_effect=self.show_test_display))
        super().setUp()
        self.window.show()
        self.monitors = require_type(self.engine.findChild(Monitors), Monitors)

    @staticmethod
    def show_test_display(handle: str, window: QWindow) -> bool:
        window.setGeometry(80, 80, 320, 180)
        window.show()
        return True

    def output(self, handle: str) -> QQuickWindow:
        return require_type(
            next(
                w
                for w in QGuiApplication.topLevelWindows()
                if w.property("handle") == handle and w.isVisible()
            ),
            QQuickWindow,
        )

    def test_windowed_preview_reopens_until_explicitly_closed(self):
        def restart() -> Monitors:
            self.close_window_without_confirmation()
            self.create_window(database=self.database)
            self.window.show()
            return require_type(self.engine.findChild(Monitors), Monitors)

        self.assertFalse(self.monitors.property("windowed"))
        self.monitors.setWindowed(True)
        restored = restart()
        self.assertTrue(restored.property("windowed"))
        self.output("windowed").close()
        self.assertFalse(restored.property("windowed"))

        self.assertNotIn("windowed", restart().active_handles())

    def test_rejected_close_keeps_the_preview_visible_during_profile_changes(self):
        settings = require_type(self.engine.findChild(Preferences), Preferences)
        self.monitors.setWindowed(True)
        preview = self.output("windowed")
        with patch.object(settings, "frozen", True):
            preview.close()
            self.assertTrue(preview.isVisible())
            self.assertTrue(self.monitors.property("windowed"))

    def test_windowed_geometry_resize_and_fullscreen_round_trip(self):
        self.monitors.setWindowed(True)
        output = self.output("windowed")
        self.assertTrue(QTest.qWaitForWindowExposed(output))
        area = QGuiApplication.primaryScreen().availableGeometry()
        self.assertTrue(output.flags() & Qt.WindowType.FramelessWindowHint)
        self.assertEqual(output.screen(), QGuiApplication.primaryScreen())
        if not QGuiApplication.platformName().startswith("wayland"):
            self.assertEqual(output.position(), area.topLeft() + QPoint(50, 50))
        self.assertAlmostEqual(output.height(), area.height() * 0.30, delta=1)
        self.assertAlmostEqual(output.width(), output.height() * 16 / 9, delta=1)

        edge = QPoint(output.width() - 3, output.height() // 2)
        width = output.width()
        QTest.mousePress(output, Qt.MouseButton.LeftButton, pos=edge)
        QTest.mouseMove(output, edge + QPoint(64, 0))
        QTest.mouseRelease(output, Qt.MouseButton.LeftButton, pos=edge + QPoint(64, 0))
        self.assertGreater(output.width(), width)
        self.assertAlmostEqual(output.width(), output.height() * 16 / 9, delta=1)
        restored = output.geometry()

        with self.window_transition(output, Qt.WindowState.WindowFullScreen):
            self.assertEqual(output.geometry(), restored)
            QTest.mouseDClick(output, Qt.MouseButton.LeftButton, pos=QPoint(40, 40))
        self.assertEqual(output.visibility(), QWindow.Visibility.FullScreen)
        # Switching Spaces can invalidate a borrowed QScreen even when the display stays connected.
        self.assertEqual(output.screen(), QGuiApplication.primaryScreen())
        self.assertTrue(QTest.qWaitForWindowFocused(output))

        with self.window_transition(output, Qt.WindowState.WindowNoState):
            QTest.keyClick(output, Qt.Key.Key_Escape)
        self.assertEqual(output.visibility(), QWindow.Visibility.Windowed)
        self.assertTrue(
            wait_until(output.widthChanged, lambda: output.geometry() == restored), output.geometry()
        )
        self.assertEqual(output.geometry(), restored)
        self.assertNotEqual(output.cursor().shape(), Qt.CursorShape.BlankCursor)

    def test_resize_keeps_the_edge_cursor_outside_then_restores_the_previous_cursor(self):
        self.monitors.setWindowed(True)
        output = self.output("windowed")
        self.assertTrue(QTest.qWaitForWindowExposed(output))
        QGuiApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        self.addCleanup(QGuiApplication.restoreOverrideCursor)
        edge = QPoint(output.width() - 2, 60)
        outside = QPoint(edge.x() + 60, output.height() + 140)
        QTest.mousePress(output, Qt.MouseButton.LeftButton, pos=edge)
        try:
            QTest.mouseMove(output, outside)
            self.assertGreater(outside.y(), output.height())
            self.assertGreater(output.width(), edge.x() + 20)
            cursor = require_type(QGuiApplication.overrideCursor(), QCursor)
            self.assertEqual(cursor.shape(), Qt.CursorShape.SizeHorCursor)
        finally:
            QTest.mouseRelease(output, Qt.MouseButton.LeftButton, pos=outside)
        previous = require_type(QGuiApplication.overrideCursor(), QCursor)
        self.assertEqual(previous.shape(), Qt.CursorShape.WaitCursor)

    def test_closing_a_preview_while_resizing_releases_the_cursor(self):
        self.monitors.setWindowed(True)
        output = self.output("windowed")
        self.assertTrue(QTest.qWaitForWindowExposed(output))
        self.assertIsNone(QGuiApplication.overrideCursor())
        edge = QPoint(1, 1)
        QTest.mousePress(output, Qt.MouseButton.LeftButton, pos=edge)
        self.assertIsNotNone(QGuiApplication.overrideCursor())
        self.monitors.setWindowed(False)
        self.assertIsNone(QGuiApplication.overrideCursor())

    def test_successful_retry_clears_placement_failure_on_the_same_display(self):
        self.screens = (Display("display1", "A", "Projector", 320, 180),)
        with patch.object(DisplayTopology, "place", return_value=False):
            self.monitors.setWindowed(True)
            self.assertIn("display1", self.monitors.property("failures"))

        self.monitors.setWindowed(False)
        self.assertFalse(self.output("display1").property("unavailable"))
        self.assertEqual(self.monitors.property("failures"), [])

    def test_placement_and_surface_failures_do_not_clear_each_other(self):
        self.screens = (Display("display1", "A", "Projector", 320, 180),)
        self.monitors.setWindowed(True)
        output = self.output("display1")
        player = require_type(self.engine.findChild(Playback), Playback)
        player.outputFailed.emit("display1", "surface_unavailable")
        self.assertIn("display1", self.monitors.property("failures"))

        with patch.object(DisplayTopology, "place", return_value=False):
            self.monitors.setWindowed(False)
            output.hide()
            self.assertIn("display1", self.monitors.property("failures"))

        self.monitors.setWindowed(True)
        self.assertIs(self.output("display1"), output)
        self.assertIn("display1", self.monitors.property("failures"))

    def test_secondary_hides_pointer_and_closes_on_disconnect_even_during_fade(self):
        self.screens = (Display("display1", "A", "Projector", 320, 180),)
        self.monitors.setWindowed(True)
        output = self.output("display1")
        self.assertTrue(QTest.qWaitForWindowExposed(output))
        QTest.mouseMove(output, QPoint(120, 80))
        self.assertEqual(output.cursor().shape(), Qt.CursorShape.BlankCursor)
        self.monitors.setMedia("display1", False)
        self.screens = ()
        self.monitors.setWindowed(False)
        self.assertFalse(output.isVisible())

    def test_reenable_reverses_the_fade_without_replacing_the_window(self):
        self.screens = (Display("display1", "A", "Projector", 320, 180),)
        self.monitors.setWindowed(True)
        output = self.output("display1")
        if not output.property("fadeEnabled"):
            self.skipTest("Window fades disabled on this backend or by accessibility settings")
        changed = QSignalSpy(output.opacityChanged)
        if output.opacity() == 0:
            self.assertTrue(changed.wait(2000))
        self.monitors.setMedia("display1", False)
        self.monitors.setMedia("display1", True)
        self.assertIs(self.output("display1"), output)
        hidden = QSignalSpy(output.visibleChanged)
        self.monitors.setMedia("display1", False)
        self.assertTrue(hidden.wait(2000))
        self.assertEqual(hidden.at(0), [False])
