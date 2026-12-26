"""Exercise speaker windows with a disposable profile and simulated screen connections."""

from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QObject, QPoint, QPointF, QSize, Qt, QUrl
from PySide6.QtGui import QGuiApplication, QWindow
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtTest import QSignalSpy, QTest

from solin.bootstrap import UI
from solin.features.meetings.weeks import MeetingWeeks
from solin.features.monitors.displays import Display, DisplayTopology
from solin.features.monitors.presenter import Monitors
from solin.features.profiles.model import ProfileData
from solin.features.profiles.preferences import Preferences
from solin.features.profiles.repository import ProfileRepository
from solin.features.timer import commands as cmd
from solin.features.timer.clock_output import ClockOutput
from solin.features.timer.hand_alert import TimerHandAlert
from solin.features.timer.operations import TimerRequest, TimerResult
from solin.features.timer.pacing_models import PacingMode
from solin.features.timer.service import Timers
from tests.support.qml import qml, require_type
from tests.support.qt import owned
from tests.support.signals import wait_until
from tests.support.window_case import WindowTestCase


class Displays(DisplayTopology):
    def __init__(self, parent: QObject):
        QObject.__init__(self, parent)
        self.connected: tuple[Display, ...] = (
            Display("display1", "A", "Projector", 1920, 1080),
            Display("display2", "B", "Stage", 1080, 1920),
        )
        self.fail = False

    def secondary(self) -> tuple[Display, ...]:
        return self.connected

    def place(self, handle: str, window: QWindow) -> bool:
        if self.fail:
            return False
        window.resize(360, 640)
        window.show()
        return True


class Time:
    now = datetime(2026, 12, 16, 19, 0).timestamp()

    def __call__(self) -> float:
        return self.now


class TimerClockOutputTests(WindowTestCase):
    def setUp(self):
        self.root = owned(self, QObject())
        self.store = ProfileRepository(Path(self.enterContext(TemporaryDirectory())) / "test.db")
        self.addCleanup(self.store.close)
        self.preferences = Preferences(ProfileData(monitor_allocations=(("B", "timer"),)), self.root)
        self.topology = Displays(self.root)
        self.media = Monitors(self.preferences, self.root, self.topology)
        self.requests: list[TimerRequest] = []
        self.time = Time()
        self.timers = Timers(
            self.store.create("Test"),
            self.preferences,
            MeetingWeeks(self.root),
            self.requests.append,
            self.root,
            now=self.time,
        )
        self.addCleanup(self.timers.shutdown)
        self.output = ClockOutput(self.timers, self.media, self.preferences, self.root)
        self.addCleanup(self.output.close)
        self.assertFalse(self.output.canToggle)
        self.timers.load()
        self.complete()

    def complete(self, *, failed: bool = False):
        (request,) = self.requests
        self.requests.clear()
        result = TimerResult(request, error="storage") if failed else self.store.timer(request)
        self.timers.completed(result)

    def mount(self):
        self.engine = QQmlApplicationEngine()
        self.addCleanup(self.dispose_engine, self.engine)
        self.engine.setInitialProperties({"output": self.output})
        self.engine.loadData(
            b"""import QtQuick
                import "design"
                import "timer"
                InteractionWindow {
                    id: host
                    required property var output
                    width: 820; height: 720
                    visible: true
                    ClockOutputs { output: host.output }
                    ClockSettingsDialog { output: host.output }
                }""",
            QUrl.fromLocalFile(UI.as_posix() + "/"),
        )
        self.assertTrue(self.engine.rootObjects())
        self.window = require_type(self.engine.rootObjects()[0], QQuickWindow)
        self.dialog = require_type(self.window.findChild(QObject, "clockSettingsDialog"), QObject)

    def windows(self):
        QGuiApplication.processEvents()
        return {
            w.property("handle"): w
            for w in QGuiApplication.topLevelWindows()
            if w.isVisible() and w.property("output") is self.output and w.property("handle")
        }

    def test_hand_queues_retire_independently(self):
        first, second = object(), object()
        self.output.set_hand_names(("Ana",), owner=first)
        self.output.set_hand_names(("Sam",), owner=second)
        self.assertEqual(self.output.property("handAlert")["count"], 2)
        self.output.set_hand_names((), owner=first)
        self.assertEqual(self.output.property("handAlert")["names"], ["Sam"])
        self.output.set_hand_names((), owner=second)
        self.assertFalse(self.output.property("handAlert"))

    def test_hand_alert_availability_tracks_connected_reservations_and_floating(self):
        self.assertTrue(self.output.property("handAlertsAvailable"))
        changes = QSignalSpy(self.output.handAlertsAvailableChanged)
        self.output.set_hand_names(("Ana",), owner=self)
        self.assertFalse(self.output.showing)
        self.assertFalse(self.timers.parts.scheduled)
        self.output.setFloating(True)
        self.output.reserve("display2", False)
        self.assertTrue(self.output.handAlertsAvailable)
        self.assertEqual(changes.count(), 0)
        self.output.setFloating(False)
        self.assertFalse(self.output.handAlertsAvailable)
        self.output.set_hand_names(("Late",), owner=self)
        self.output.reserve("display2", True)
        self.assertTrue(self.output.handAlertsAvailable)
        self.assertFalse(self.output.property("handAlert"))
        connected = self.topology.connected
        self.topology.connected = ()
        self.topology.changed.emit()
        self.assertFalse(self.output.handAlertsAvailable)
        self.topology.connected = connected
        self.topology.changed.emit()
        self.assertTrue(self.output.handAlertsAvailable)
        self.output.close()
        self.assertFalse(self.output.handAlertsAvailable)
        self.assertEqual(changes.count(), 5)

    def test_remote_only_hand_and_last_destination_loss_without_clock_demand(self):
        self.output.reserve("display2", False)
        self.output.setManualHand(True)
        self.assertFalse(self.output.manualHandRaised)
        self.output.set_remote_hand_available(True)
        changes = QSignalSpy(self.output.handAlertChanged)
        self.output.setManualHand(True)
        self.output.setManualHand(True)
        self.assertTrue(self.output.hand_alert.manual)
        self.assertFalse(self.output.showing)
        self.assertFalse(self.timers.parts.scheduled)
        self.output.setFloating(True)
        self.output.set_remote_hand_available(False)
        self.assertTrue(self.output.manualHandRaised)
        self.output.setFloating(False)
        self.output.set_remote_hand_available(True)
        self.assertFalse(self.output.manualHandRaised)
        self.assertFalse(self.output.hand_alert.manual)
        self.assertEqual(changes.count(), 2)
        self.output.setManualHand(True)
        self.output.close()
        self.output.set_remote_hand_available(True)
        self.assertFalse(self.output.handAlertsAvailable)
        self.assertFalse(self.output.hand_alert.manual)

    def test_names_beyond_the_speaker_rows_are_published_and_manual_survives_the_queue(self):
        self.output.setManualHand(True)
        self.preferences.frozen = True
        self.output.setManualHand(False)
        self.preferences.frozen = False
        names = tuple(str(index) for index in range(9))
        self.output.set_hand_names(names, owner=self)
        speaker = self.output.property("handAlert")
        changes = QSignalSpy(self.output.handAlertChanged)
        updated = (*names[:-1], "Another")
        self.output.set_hand_names(updated, owner=self)
        self.assertEqual(changes.count(), 1)
        self.assertEqual(self.output.hand_alert, TimerHandAlert(names=updated))
        self.assertEqual(self.output.property("handAlert"), speaker)
        self.output.set_hand_names((), owner=self)
        self.assertEqual(self.output.hand_alert, TimerHandAlert(manual=True))

    def test_hand_alerts_share_outputs_without_replacing_the_clock(self):
        self.mount()
        self.output.setManualHand(True)
        self.output.toggle()
        self.output.setFloating(True)
        windows = self.windows()
        stage = require_type(windows["display2"], QQuickWindow)
        self.resize_window(stage, QSize(960, 540))
        floating = require_type(windows["floating"], QQuickWindow)
        self.resize_window(floating, QSize(200, 120))
        for window in (stage, floating):
            hand = require_type(window.findChild(QQuickItem, "clockHandAlertManual"), QQuickItem)
            self.assertTrue(hand.isVisible())
            self.assertGreater(hand.width(), window.height() * 0.38)
            center = hand.mapToScene(hand.boundingRect().center())
            self.assertAlmostEqual(center.x(), window.width() / 2, delta=1)
            self.assertAlmostEqual(center.y(), window.height() / 2, delta=1)

        names = ("<b>Ana</b>", "B" * 100, "Carla", "Dan", "Eli", "Fay", "Gus", "Hugo", "Ivy")
        changes = QSignalSpy(self.output.handAlertChanged)
        self.output.set_hand_names(names, owner=self)
        self.assertEqual(self.output.hand_alert, TimerHandAlert(names=names))
        self.assertTrue(self.output.manualHandRaised)
        self.output.setManualHand(False)
        self.output.set_hand_names(names, owner=self)
        self.assertEqual(changes.count(), 1)
        for window in (stage, floating):
            card = require_type(window.findChild(QQuickItem, "clockHandAlertCard"), QQuickItem)
            self.assertTrue(
                window.contentItem().boundingRect().contains(card.mapRectToScene(card.boundingRect()))
            )
            rows = sorted(
                (i for i in self.visual_items(card) if i.property("text") in names),
                key=lambda i: i.mapToScene(QPointF()).y(),
            )
            if window is stage:
                self.assertEqual(len(rows), 7)
                self.assertTrue(rows[1].property("truncated"))
            else:
                self.assertTrue(0 < len(rows) < 7)
            self.assertEqual(tuple(row.property("text") for row in rows), names[: len(rows)])
            texts = {i.property("text") for i in self.visual_items(card)}
            self.assertIn(f"+{len(names) - len(rows)}", texts)
            self.assertIn("19:00", texts)
        self.output.set_hand_names(("João",), owner=self)
        texts = {i.property("text") for i in self.visual_items(stage.contentItem()) if i.isVisible()}
        self.assertIn("João", texts)
        self.assertTrue(texts.isdisjoint(names))
        self.output.set_hand_names((), owner=self)
        self.assertFalse(self.output.property("handAlert"))

        def alerts_cleared():
            return not any(
                item.objectName() in {"clockHandAlertCard", "clockHandAlertManual"}
                for item in self.visual_items(stage.contentItem())
            )

        self.assertTrue(wait_until(stage.afterAnimating, alerts_cleared))
        self.assertEqual(self.windows(), windows)
        self.assertFalse(self.requests)

    def test_hand_alert_readout_follows_analog_time_and_dual_timer_overrun(self):
        self.mount()
        self.output.setClock("mode", "analog")
        self.complete()
        self.output.setClock("part_timer_display", "clock_timer")
        self.complete()
        self.output.toggle()
        stage = require_type(self.windows()["display2"], QQuickWindow)
        self.output.set_hand_names(("Ana",), owner=self)
        card = require_type(stage.findChild(QQuickItem, "clockHandAlertCard"), QQuickItem)
        readout = next(i for i in self.visual_items(card) if i.property("primary"))
        self.assertEqual(readout.property("primary"), "19:00")
        self.time.now += 3
        self.timers.parts.refresh()
        self.assertEqual(readout.property("seconds"), "03")
        plan = self.timers.plan
        assert plan
        part = next(plan.parts())
        self.timers.execute(cmd.Run("start", part.id))
        self.complete()
        normal = readout.property("ink")
        self.time.now += part.planned_seconds + 2
        self.timers.parts.refresh()
        self.assertEqual(readout.property("primary"), "−00:02")
        self.assertNotEqual(readout.property("ink"), normal)

    def test_explicit_activation_hotplug_and_media_takeover(self):
        self.mount()
        self.assertFalse(self.windows())
        self.assertFalse(self.timers.parts.scheduled)
        self.output.toggle()
        stage = self.windows()["display2"]
        self.assertTrue(self.timers.parts.scheduled)
        conflict = QSignalSpy(self.output.takeoverRequested)
        self.output.reserve("display1", True)
        self.assertEqual(conflict.count(), 1)
        self.assertEqual(self.media.active_handles(), ["display1"])
        self.output.confirmTakeover("display1")
        self.assertFalse(self.media.active_handles())
        self.assertEqual(set(self.windows()), {"display1", "display2"})
        self.assertIs(self.windows()["display2"], stage)
        self.media.confirmTakeover("display1")
        self.assertEqual(self.media.active_handles(), ["display1"])
        self.assertEqual(self.windows(), {"display2": stage})
        self.topology.connected = ()
        self.topology.changed.emit()
        self.assertFalse(stage.isVisible())
        self.assertFalse(self.timers.parts.scheduled)
        self.topology.connected = (Display("display3", "B", "Stage", 1080, 1920),)
        self.topology.changed.emit()
        self.assertEqual(set(self.windows()), {"display3"})
        self.output.toggle()
        self.complete()
        self.assertFalse(self.windows())
        self.assertFalse(self.timers.parts.scheduled)
        self.assertEqual(self.preferences.monitor_owner("B"), "timer")
        self.output.toggle()
        self.complete(failed=True)
        self.assertFalse(self.windows())
        self.assertTrue(self.output.error)
        self.output.toggle()
        self.complete()
        self.assertEqual(set(self.windows()), {"display3"})
        self.output.setFloating(True)
        self.assertEqual(set(self.windows()), {"display3", "floating"})
        self.output.close()
        self.assertFalse(self.windows())
        self.assertFalse(self.timers.parts.scheduled)

    def test_floating_clock_restores_free_geometry_after_fullscreen(self):
        self.mount()
        self.output.setFloating(True)
        clock = require_type(self.windows()["floating"], QQuickWindow)
        self.assertTrue(clock.flags() & Qt.WindowType.FramelessWindowHint)
        self.assertFalse(clock.flags() & Qt.WindowType.WindowStaysOnTopHint)
        clock.resize(411, 312)
        restored = clock.geometry()
        for escape in (False, True):
            with self.window_transition(clock, Qt.WindowState.WindowFullScreen):
                self.assertEqual(clock.geometry(), restored)
                QTest.mouseDClick(clock, Qt.MouseButton.LeftButton, pos=QPoint(40, 40))
            self.assertEqual(clock.visibility(), QWindow.Visibility.FullScreen)
            self.assertEqual(clock.screen(), QGuiApplication.primaryScreen())
            with self.window_transition(clock, Qt.WindowState.WindowNoState):
                if escape:
                    QTest.keyClick(clock, Qt.Key.Key_Escape)
                else:
                    QTest.mouseDClick(clock, Qt.MouseButton.LeftButton, pos=QPoint(40, 40))
            self.assertEqual(clock.visibility(), QWindow.Visibility.Windowed)
            self.assertTrue(
                wait_until(clock.widthChanged, lambda: clock.geometry() == restored), clock.geometry()
            )
            self.assertEqual(clock.geometry(), restored)
        QTest.keyClick(clock, Qt.Key.Key_Escape)
        self.assertNotIn("floating", self.windows())

    def test_stale_takeover_and_session_only_floating_fallback(self):
        self.mount()
        self.output.reserve("display1", True)
        self.media.setMedia("display1", False)
        self.output.confirmTakeover("display1")
        self.assertEqual(self.preferences.monitor_owner("A"), "off")
        self.output.reserve("display2", False)
        self.output.toggle()
        floating = self.windows()["floating"]
        self.assertTrue(floating.close())
        self.assertFalse(self.output.showing)
        self.assertFalse(self.timers.parts.scheduled)
        self.assertFalse(self.requests)
        self.output.reserve("display1", True)
        self.assertFalse(self.output.showing)
        self.topology.fail = True
        self.output.toggle()
        self.assertFalse(self.windows())
        self.assertFalse(self.timers.parts.scheduled)
        self.assertTrue(self.output.error)
        self.topology.fail = False
        self.topology.changed.emit()
        self.assertEqual(set(self.windows()), {"display1"})
        self.window.close()
        self.assertFalse(self.windows())
        self.assertFalse(self.timers.parts.scheduled)

    def test_hide_releases_the_screen_even_if_the_preference_write_fails(self):
        self.mount()
        self.output.toggle()
        self.assertTrue(self.windows())
        self.output.toggle()
        self.assertFalse(self.windows())
        self.complete(failed=True)
        self.assertFalse(self.windows())
        self.assertFalse(self.output.showing)
        self.assertTrue(self.output.error)
        self.assertEqual(self.preferences.monitor_owner("B"), "timer")

    def test_clock_and_pacing_edits_publish_only_after_commit(self):
        self.mount()
        warnings: list[str] = []
        self.engine.warnings.connect(lambda errors: warnings.extend(e.toString() for e in errors))
        self.resize_window(self.window, QSize(490, 490))
        qml(self.dialog).open()
        self.assertTrue(wait_until(qml(self.dialog).opened, lambda: self.dialog.property("opened")))
        items = list(self.visual_items(self.window.contentItem()))
        display = next(item for item in items if item.property("key") == "part_timer_display")
        self.assertFalse(display.isVisible())
        pacing = next(item for item in items if item.property("key") == "pacing")
        pacing.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Down)
        self.assertEqual(self.requests[0].command, cmd.SetPacing(PacingMode.MONITOR))
        self.complete(failed=True)
        self.assertEqual(pacing.property("currentIndex"), 0)
        qml(pacing).activated.emit(2)
        self.assertEqual(self.requests[0].command, cmd.SetPacing(PacingMode.AUTOMATIC))
        self.assertEqual(self.output.pacing, "off")
        self.complete()
        self.assertEqual(self.output.pacing, "automatic")
        tabs = next(item for item in items if item.property("titles"))
        tabs.setProperty("currentIndex", 1)
        self.assertTrue(display.isVisible())
        self.assertTrue(self.timers.parts.scheduled)
        mode = next(item for item in items if item.property("key") == "mode")
        mode.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Space)
        self.key(Qt.Key.Key_End)
        self.key(Qt.Key.Key_Return)
        self.assertTrue(wait_until(self.window.afterAnimating, lambda: bool(self.requests)))
        self.assertFalse([w for w in warnings if "TypeError" in w or "Binding loop" in w])
        self.complete()
        self.assertIn("hourAngle", self.output.property("preview"))
        self.assertIn("time", self.output.property("preview"))
        qml(mode).activated.emit(0)
        self.complete(failed=True)
        self.assertEqual(mode.property("currentIndex"), 2)
        self.assertTrue(self.output.error)
        tabs.setProperty("currentIndex", 0)
        self.assertFalse(self.timers.parts.scheduled)
        self.assertFalse(self.windows())

    def test_drag_changes_every_clock_before_one_commit_and_rolls_back_on_failure(self):
        self.mount()
        self.output.toggle()
        self.output.setFloating(True)
        displays = self.windows()
        self.assertEqual(len(displays), 2)
        qml(self.dialog).open()
        self.assertTrue(wait_until(qml(self.dialog).opened, lambda: self.dialog.property("opened")))
        items = list(self.visual_items(self.window.contentItem()))
        tabs = next(item for item in items if item.property("titles"))
        tabs.setProperty("currentIndex", 1)
        slider = next(item for item in items if item.property("from") == 10)
        self.assertTrue(wait_until(self.window.afterAnimating, None))
        slider.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.app.processEvents()
        before = slider.property("value")
        faces = [
            next(
                item for item in self.visual_items(qml(window).contentItem()) if item.property("scalePercent")
            )
            for window in displays.values()
        ]
        changes = QSignalSpy(self.output.faceChanged)

        def point(fraction: float):
            return slider.mapToScene(QPointF(slider.width() * fraction, slider.height() / 2)).toPoint()

        QTest.mousePress(self.window, Qt.MouseButton.LeftButton, pos=point(0.9))
        QTest.mouseMove(self.window, point(0.5))
        self.assertTrue(slider.property("pressed"))
        value = slider.property("value")
        self.assertLess(value, before)
        self.assertEqual([face.property("scalePercent") for face in faces], [value, value])
        self.assertFalse(self.requests)
        self.assertEqual(changes.count(), 0)
        QTest.mouseRelease(self.window, Qt.MouseButton.LeftButton, pos=point(0.5))
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.requests[0].command, cmd.SetClock("text_scale_pct", int(value)))
        self.assertEqual(faces[0].property("scalePercent"), value)
        self.complete(failed=True)
        self.assertEqual([face.property("scalePercent") for face in faces], [before, before])
        self.assertEqual(slider.property("value"), before)

    def test_leaving_settings_discards_only_uncommitted_scale(self):
        self.output.setPreviewing(True)
        initial = self.output.displayScale
        self.output.previewScale(40)
        self.output.setPreviewing(False)
        self.assertEqual(self.output.displayScale, initial)
        self.assertFalse(self.requests)
        self.output.setPreviewing(True)
        self.output.commitScale(65)
        self.output.setPreviewing(False)
        self.assertEqual(self.output.displayScale, 65)
        self.complete()
        self.assertEqual(self.output.displayScale, 65)
        self.assertEqual(self.output.property("config")["text_scale_pct"], 65)

    def settled_face(self, stage: QQuickWindow):
        face = next(i for i in self.visual_items(stage.contentItem()) if i.property("scalePercent"))
        self.assertTrue(
            wait_until(qml(face).transitioningChanged, lambda: not face.property("transitioning"))
        )
        return face

    def test_clock_transitions_coalesce_edits_and_keep_live_seconds(self):
        self.mount()
        self.output.toggle()
        stage = qml(self.windows()["display2"])
        face = self.settled_face(stage)
        self.output.setClock("mode", "analog")
        self.complete()
        self.assertEqual(face.property("transitioning"), face.property("animate"))
        self.output.setClock("mode", "analog_digital")
        self.complete()
        self.time.now += 2
        self.timers.parts.refresh()
        self.settled_face(stage)

        def readout():
            return next(i for i in self.visual_items(stage.contentItem()) if i.property("primary"))

        self.assertEqual(readout().property("seconds"), "02")
        self.assertTrue(any(i.property("diameter") for i in self.visual_items(stage.contentItem())))
        self.time.now += 1
        self.timers.parts.refresh()
        self.assertFalse(face.property("transitioning"))
        self.assertEqual(readout().property("seconds"), "03")

    def test_digital_clock_keeps_digits_in_place_as_seconds_change(self):
        self.mount()
        self.output.toggle()
        stage = qml(self.windows()["display2"])
        stage.resize(1920, 1080)

        def verify_minute(small_seconds: bool):
            self.settled_face(stage)
            readout = next(
                item for item in self.visual_items(stage.contentItem()) if item.property("primary")
            )
            primary = next(
                i for i in self.visual_items(readout) if i.property("text") == readout.property("primary")
            )
            seconds = next((i for i in self.visual_items(readout) if i.property("text") == "00"), None)
            starts = []
            for second in range(60):
                self.timers.parts.refresh()
                self.assertEqual(
                    (readout.property("seconds") if small_seconds else readout.property("primary")[-2:]),
                    f"{second:02d}",
                )
                primary.ensurePolished()
                # Check the rendered position and scale, not just the font's nominal advance.
                point = primary.mapToScene(QPointF(100, 0))
                starts.append((point.x(), point.y(), seconds.mapToScene(QPointF()).x() if seconds else 0))
                self.time.now += 1
            for coordinates in zip(*starts, strict=True):
                self.assertLess(max(coordinates) - min(coordinates), 0.1)

        verify_minute(True)
        self.output.setClock("direction", "up")
        self.complete()
        plan = self.timers.plan
        assert plan
        self.timers.execute(cmd.Run("start", next(plan.parts()).id))
        self.complete()
        verify_minute(False)

    def test_clock_seconds_are_optional_but_timer_seconds_are_always_readable(self):
        self.mount()
        self.output.toggle()
        stage = qml(self.windows()["display2"])
        self.time.now += 67
        self.timers.parts.refresh()

        def readout():
            self.settled_face(stage)
            return next(item for item in self.visual_items(stage.contentItem()) if item.property("primary"))

        self.assertEqual(readout().property("primary"), "19:01")
        self.assertEqual(readout().property("seconds"), "07")
        self.output.setClock("show_seconds", False)
        self.complete()
        self.assertFalse(readout().property("seconds"))
        self.output.setClock("direction", "up")
        self.complete()
        plan = self.timers.plan
        assert plan
        self.timers.execute(cmd.Run("start", next(plan.parts()).id))
        self.complete()
        self.time.now += 3599
        self.timers.parts.refresh()
        self.assertEqual(readout().property("primary"), "59:59")
        self.assertFalse(readout().property("seconds"))
        self.time.now += 1
        self.timers.parts.refresh()
        self.assertEqual(readout().property("primary"), "1:00")
        self.assertEqual(readout().property("seconds"), "00")

    def test_keyboard_scale_edit_reverts_a_failed_write(self):
        self.mount()
        qml(self.dialog).open()
        self.assertTrue(wait_until(qml(self.dialog).opened, lambda: self.dialog.property("opened")))
        items = list(self.visual_items(self.window.contentItem()))
        tabs = next(item for item in items if item.property("titles"))
        tabs.setProperty("currentIndex", 1)
        slider = next(item for item in items if item.property("from") == 10)
        slider.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        before = slider.property("value")
        self.key(Qt.Key.Key_Left)
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.requests[0].command, cmd.SetClock("text_scale_pct", int(before - 5)))
        self.complete(failed=True)
        self.assertEqual(slider.property("value"), before)
        self.key(Qt.Key.Key_Left)
        self.complete()
        self.assertEqual(self.output.property("config")["text_scale_pct"], before - 5)

    def test_running_overrun_hold_and_wall_time_share_a_single_reading(self):
        self.output.setMounted(True)
        self.output.toggle()
        self.output.setClock("part_timer_display", "clock_timer")
        self.complete()
        self.output.setClock("mode", "analog_digital")
        self.complete()
        plan = self.timers.plan
        assert plan
        part = next(plan.parts())
        self.timers.execute(cmd.Run("start", part.id))
        self.complete()
        initial = self.output.property("face")["duration"]
        self.time.now += 0.85
        self.timers.parts.refresh()
        self.assertEqual(self.output.property("face")["duration"], initial)
        self.time.now += part.planned_seconds + 2
        self.timers.parts.refresh()
        self.assertEqual(self.output.property("face")["duration"], -2)
        self.assertTrue(self.output.property("face")["overrun"])
        self.assertLess(self.output.property("face")["sweep"], 0)
        self.output.setClock("direction", "up")
        self.complete()
        self.assertEqual(self.output.property("face")["duration"], part.planned_seconds + 2)
        self.timers.execute(cmd.Run("stop"))
        self.complete()
        result = self.output.property("face")["duration"]
        self.assertEqual(result, part.planned_seconds + 3)
        self.assertEqual(self.output.property("face")["sweep"], 0)
        self.time.now += 2
        self.timers.parts.refresh()
        self.assertEqual(self.output.property("face")["duration"], result)
        self.time.now += 1
        self.timers.parts.refresh()
        self.assertNotIn("duration", self.output.property("face"))
        self.assertIn("time", self.output.property("face"))
