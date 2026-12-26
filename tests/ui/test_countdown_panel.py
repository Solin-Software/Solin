"""Keyboard and compact layout behavior of the countdown tab."""

from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QObject, QPointF, Qt, QUrl
from PySide6.QtQml import QQmlApplicationEngine, QQmlComponent
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtTest import QSignalSpy

from solin.bootstrap import UI
from solin.core.media.assets.service import MediaAssetService
from solin.features.meetings.weeks import MeetingWeeks
from solin.features.monitors.presenter import Monitors
from solin.features.playback.presenter import Playback
from solin.features.profiles.model import ProfileData
from solin.features.profiles.preferences import Preferences
from solin.features.profiles.repository import ProfileRepository
from solin.features.profiles.worker import StorageWorker
from solin.features.timer.countdown_presenter import CountdownPresenter
from solin.features.timer.service import Timers
from solin.features.yeartext.presenter import YearText
from tests.support.playback import simulate_playback
from tests.support.qml import qml, require_type
from tests.support.qt import owned
from tests.support.signals import wait_until
from tests.support.window_case import WindowTestCase


class CountdownPanelTests(WindowTestCase):
    def setUp(self):
        simulate_playback(self)
        root = owned(self, QObject())
        path = Path(self.enterContext(TemporaryDirectory())) / "profiles.db"
        with closing(ProfileRepository(path)) as store:
            key = store.create("Countdown")
        worker = StorageWorker(path, root)
        worker.start()
        self.addCleanup(worker.finish)
        preferences = Preferences(ProfileData(), root)
        self.timers = Timers(key, preferences, MeetingWeeks(root), worker.submit_timer, root)
        self.addCleanup(self.timers.shutdown)
        worker.timerCompleted.connect(self.timers.completed)
        assets = MediaAssetService(None)
        self.addCleanup(assets.close)
        player = Playback(preferences, root, assets)
        self.addCleanup(player.wait_for_shutdown)
        annual = YearText(key, preferences, path, path.parent, root)
        self.addCleanup(annual.shutdown)
        self.presenter = CountdownPresenter(self.timers, player, Monitors(preferences, root), annual, root)
        self.addCleanup(self.presenter.shutdown)
        self.assertTrue(self.timers.load())
        self.wait()
        self.engine = owned(self, QQmlApplicationEngine())
        component = QQmlComponent(self.engine, self.engine)
        component.setData(
            b"""
            import QtQuick
            import "timer"
            import "design"
            InteractionWindow {
                id: window
                required property var presenter
                width: 960
                height: 650
                CountdownPanel { objectName: "panel"; countdown: window.presenter; width: 960; height: 650 }
            }""",
            QUrl.fromLocalFile(UI.as_posix() + "/"),
        )
        self.assertTrue(component.isReady(), component.errorString())
        self.window = owned(
            self,
            require_type(component.createWithInitialProperties({"presenter": self.presenter}), QQuickWindow),
        )
        self.panel = self.item("panel")
        self.polish()

    def item(self, name: str) -> QQuickItem:
        return require_type(self.window.findChild(QQuickItem, name), QQuickItem)

    def polish(self):
        for item in self.visual_items(self.window.contentItem()):
            item.ensurePolished()

    def wait(self):
        self.assertTrue(wait_until(self.timers.saved, lambda: not self.timers.busy))
        self.assertFalse(self.timers.error)

    def test_duration_validity_and_keyboard_start_stop(self):
        self.item("countdownMode").setProperty("currentIndex", 1)
        field = self.item("countdownDuration")
        start = self.item("countdownStart")
        field.setProperty("text", "0:09")
        self.assertFalse(start.isEnabled())
        field.setProperty("text", "1:02:03")
        self.assertTrue(start.isEnabled())
        start.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Space)
        self.assertEqual(self.presenter.property("model")["total"], 3723)
        stop = self.item("countdownStop")
        self.assertTrue(stop.isVisible())
        stop.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Space)
        self.assertFalse(self.presenter.property("model")["active"])

    def test_duration_preview_keeps_its_digit_width_when_started(self):
        self.item("countdownMode").setProperty("currentIndex", 1)
        for value in ("3:00", "1:02:03"):
            with self.subTest(value=value):
                self.item("countdownDuration").setProperty("text", value)
                before = self.panel.property("readout")
                qml(self.panel).start()
                self.assertTrue(self.panel.property("active"))
                active = self.panel.property("readout")
                self.presenter.stop()
                self.assertEqual(active, before)

    def test_preview_digits_keep_their_width_as_seconds_change(self):
        self.item("countdownMode").setProperty("currentIndex", 1)
        field = self.item("countdownDuration")
        field.setProperty("text", "3:08")
        self.polish()
        digits = next(
            item
            for item in self.visual_items(self.panel)
            if item.isVisible() and item.property("text") == self.panel.property("readout")
        )
        widths = []
        for seconds in range(60):
            field.setProperty("text", f"3:{seconds:02}")
            digits.ensurePolished()
            widths.append(digits.property("contentWidth"))
        self.assertGreater(min(widths), 0)
        self.assertLess(max(widths) - min(widths), 0.1)

    def test_lead_commit_and_schedule_navigation_in_short_view(self):
        self.panel.setWidth(270)
        self.panel.setHeight(220)
        self.polish()
        lead = self.item("countdownLead")
        lead.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        lead.setProperty("text", "2:00:01")
        self.key(Qt.Key.Key_Return)
        self.assertFalse(self.timers.busy)
        lead.setProperty("text", "1:00:05")
        self.key(Qt.Key.Key_Return)
        self.wait()
        self.assertEqual(self.timers.countdown.snapshot().settings.lead_seconds, 3605)
        self.polish()
        button = self.item("countdownSchedule")
        requested = QSignalSpy(qml(self.panel).configureMeetingsRequested)
        button.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        # Nested layouts finish wrapping labels after the focus change.
        self.polish()
        self.app.processEvents()
        top = button.mapToItem(self.panel, QPointF())
        self.assertGreaterEqual(top.y(), 0)
        self.assertLessEqual(top.y() + button.height(), self.panel.height())
        self.key(Qt.Key.Key_Space)
        self.assertEqual(requested.count(), 1)

    def test_automation_and_appearance_edits_share_the_committed_snapshot(self):
        auto = self.item("countdownAuto")
        auto.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Space)
        self.wait()
        self.assertTrue(self.timers.countdown.snapshot().settings.enabled)
        appearance = self.item("countdownAppearance")
        appearance.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Down)
        self.wait()
        self.assertTrue(self.presenter.property("model")["annual"])
        self.assertTrue(auto.property("checked"))
