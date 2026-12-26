"""The docked and temporary timer, driven together with the Timer page and the remote control."""

import sqlite3
from contextlib import closing
from unittest.mock import patch
from uuid import uuid4

from PySide6.QtCore import QObject, QRectF, QSize, Qt
from PySide6.QtQuick import QQuickItem

from solin.core.remote_control.timer import contracts as wire
from solin.features.profiles.preferences import Preferences
from solin.features.profiles.session import ProfileSession
from solin.features.remote.timer_commands import translate
from solin.features.timer import commands as cmd
from solin.features.timer.presenter import TimerPresenter
from solin.features.timer.workbook import WorkbookLookup
from tests.support.playback import simulate_playback
from tests.support.qml import QQmlListReference, qml, require_type
from tests.support.signals import wait_until
from tests.support.window_case import ShellCase

TEMPORARY, RIGHT, BOTTOM = 0, 1, 2
CONTROLS = (
    "partPrevious",
    "partFollowing",
    "partAdjust-60",
    "partReadout",
    "partAdjust60",
    "partPrimary",
    "partReset",
    "partNext",
)


class TimerPanelTests(ShellCase):
    def setUp(self) -> None:
        simulate_playback(self)
        self.enterContext(patch.object(WorkbookLookup, "request"))
        self.create_window(names=("First", "Second"))
        self.resize_window(self.window, QSize(1280, 800))
        self.open_profile("First")

    def open_profile(self, name: str) -> None:
        catalog = {row["name"]: row["key"] for row in self.profiles.property("catalog")}
        self.profiles.activate(catalog[name])
        self.wait_for_profiles()
        self.connect_session()

    def connect_session(self) -> None:
        self.session = require_type(self.workspace.property("session"), ProfileSession)
        self.service = self.session.timers
        self.preferences = require_type(self.session.preferences, Preferences)
        self.parts = qml(require_type(self.session.findChild(TimerPresenter), TimerPresenter))

    def ready(self) -> None:
        self.assertTrue(
            wait_until(self.service.saved, lambda: not self.service.busy and self.service.plan is not None)
        )
        self.assertFalse(self.service.error)
        self.settle()

    def settle(self) -> None:
        self.app.processEvents()
        for item in self.visual_items(self.window.contentItem()):
            item.ensurePolished()

    def visible(self, name: str) -> list[QQuickItem]:
        return [
            item
            for item in self.visual_items(self.window.contentItem())
            if item.objectName() == name and item.isVisible()
        ]

    def item(self, name: str) -> QQuickItem:
        (item,) = self.visible(name)
        return item

    def press(self, name: str) -> None:
        button = self.item(name)
        self.assertTrue(button.isEnabled())
        qml(button).click()
        self.ready()

    def pin(self, dock: int) -> None:
        self.preferences.setTimerInRail(True)
        self.preferences.setTimerDock(dock)
        self.ready()

    def dismiss(self) -> None:
        self.assertTrue(
            wait_until(
                qml(self.window).popupBlockingChanged, lambda: not self.window.property("popupBlocking")
            )
        )
        self.settle()

    def show_tab(self, index: int) -> None:
        buttons = QQmlListReference(self.item("timerTabs"), "contentChildren")
        qml(require_type(buttons.at(index), QQuickItem)).click()
        self.settle()

    def remote(self, command: wire.TimerRemoteCommand) -> None:
        plan = self.service.plan
        assert plan is not None
        translated = translate(command, plan)
        assert not isinstance(translated, wire.TimerCommandError)
        self.assertTrue(self.service.execute(translated))
        self.ready()

    def scene(self, name: str) -> QRectF:
        item = self.item(name)
        return item.mapRectToScene(QRectF(0, 0, item.width(), item.height()))

    def test_rail_option_is_off_by_default_and_the_settings_enable_it(self) -> None:
        self.assertFalse(self.visible("quick_timer"))
        self.open_section("settings")
        option = self.item("timerInRail")
        self.assertFalse(option.property("checked"))
        qml(option).toggle()
        qml(option).toggled.emit()
        self.assertTrue(self.preferences.timerInRail)
        self.assertTrue(self.item("quick_timer").isEnabled())

    def test_rail_opens_a_temporary_panel_and_returns_focus_on_escape(self) -> None:
        self.preferences.setTimerInRail(True)
        area = self.stack().size()
        rail = self.item("quick_timer")
        rail.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        self.ready()
        self.assertTrue(self.window.property("popupBlocking"))
        self.assertEqual(self.stack().size(), area)
        self.press("partPrimary")
        self.assertTrue(self.service.parts.scheduled)
        self.key(Qt.Key.Key_Escape)
        self.dismiss()
        self.assertFalse(self.visible("timerPanel"))
        self.assertIs(self.window.activeFocusItem(), rail)
        self.assertTrue(self.parts.summary["running"])
        self.assertFalse(self.service.parts.scheduled)

    def test_option_and_dock_survive_a_restart(self) -> None:
        self.preferences.setTimerInRail(True)
        qml(self.item("quick_timer")).click()
        self.ready()
        (button,) = (
            item
            for item in self.visual_items(self.window.contentItem())
            if item.isVisible() and item.property("glyph") == "dock-bottom"
        )
        qml(button).click()
        self.dismiss()
        self.assertEqual(self.preferences.timerDock, BOTTOM)
        self.close_window_without_confirmation()
        self.create_window(database=self.database)
        self.resize_window(self.window, QSize(1280, 800))
        self.open_profile("First")
        self.assertTrue(self.preferences.timerInRail)
        self.ready()
        self.assertTrue(self.item("timerPanel"))
        self.assertGreater(self.scene("timerPanel").width(), self.scene("timerPanel").height())

    def test_turning_the_option_off_hides_a_pinned_panel_without_stopping_the_part(self) -> None:
        area = self.stack().width()
        self.pin(RIGHT)
        self.press("partPrimary")
        self.assertLess(self.stack().width(), area)
        self.preferences.setTimerInRail(False)
        self.settle()
        self.assertFalse(self.visible("timerPanel"))
        self.assertFalse(self.visible("quick_timer"))
        self.assertTrue(self.parts.summary["running"])
        self.assertFalse(self.service.parts.scheduled)
        self.preferences.setTimerInRail(True)
        self.settle()
        self.assertTrue(self.item("timerPanel"))
        self.assertTrue(self.service.parts.scheduled)

    def test_arrows_choose_a_part_without_starting_it(self) -> None:
        self.pin(RIGHT)
        keys = [row["key"] for row in self.parts.rows.entries if not row["heading"]]
        previous, following = self.item("partPrevious"), self.item("partFollowing")
        self.assertEqual(self.parts.selected["key"], keys[0])
        self.assertTrue(previous.property("unavailable"))
        self.assertFalse(following.property("unavailable"))
        following.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        for key in keys[1:]:
            self.key(Qt.Key.Key_Return)
            self.assertEqual(self.parts.selected["key"], key)
        self.assertFalse(self.parts.summary["running"])
        # The ends explain themselves instead of dropping the keyboard focus.
        self.assertTrue(following.property("unavailable"))
        self.assertTrue(following.property("unavailableReason"))
        self.assertTrue(following.hasActiveFocus())
        self.key(Qt.Key.Key_Space)
        self.assertEqual(self.parts.selected["key"], keys[-1])
        qml(previous).click()
        self.assertEqual(self.parts.selected["key"], keys[-2])
        self.press("partPrimary")
        self.assertEqual(self.parts.selected["key"], keys[-2])
        self.assertEqual(self.parts.selected["state"], "running")

    def test_a_running_part_locks_the_selection(self) -> None:
        for dock in (RIGHT, BOTTOM):
            with self.subTest(dock=dock):
                self.pin(dock)
                self.press("partFollowing")
                self.press("partPrimary")
                running = self.parts.selected["key"]
                for name in ("partPrevious", "partFollowing"):
                    button = self.item(name)
                    self.assertTrue(button.property("unavailable"))
                    button.forceActiveFocus(Qt.FocusReason.TabFocusReason)
                    self.assertTrue(button.hasActiveFocus())
                    self.key(Qt.Key.Key_Return)
                    self.assertEqual(self.parts.selected["key"], running)
                self.press("partPrimary")
                self.assertFalse(self.item("partFollowing").property("unavailable"))

    def test_remote_commands_reach_an_open_panel(self) -> None:
        self.pin(BOTTOM)
        plan = self.service.plan
        assert plan is not None
        target = tuple(plan.parts())[1]
        self.remote(wire.StartPartCommand(str(uuid4()), plan.revision, target.id))
        self.assertEqual(self.parts.selected["key"], target.id)
        self.assertTrue(self.item("partPrevious").property("unavailable"))
        self.remote(wire.StopPartCommand(str(uuid4())))
        self.assertEqual(self.parts.selected["state"], "stopped")
        self.assertFalse(self.item("partPrevious").property("unavailable"))
        detail = self.item("timerSchedule").property("detail")
        self.remote(wire.NavigateWeekCommand(str(uuid4()), wire.TimerWeekTarget.NEXT))
        self.assertNotEqual(self.item("timerSchedule").property("detail"), detail)

    def test_timer_page_replaces_the_dock_and_keeps_the_same_part(self) -> None:
        self.pin(RIGHT)
        self.press("partFollowing")
        self.press("partPrimary")
        chosen = self.parts.selected["key"]
        self.open_section("timer")
        self.settle()
        self.assertFalse(self.visible("timerPanel"))
        self.assertEqual(len(self.visible("partPanel")), 1)
        self.assertEqual(self.parts.selected["key"], chosen)
        self.assertTrue(self.service.parts.scheduled)
        self.show_tab(2)
        self.assertFalse(self.service.parts.scheduled)
        self.assertFalse(self.expanded(self.item("quick_timer")))
        qml(self.item("quick_timer")).click()
        self.settle()
        self.assertEqual(self.item("timerTabs").property("currentIndex"), 0)
        self.assertTrue(self.expanded(self.item("quick_timer")))
        self.press("partPrimary")
        self.open_section("library")
        self.settle()
        self.assertTrue(self.item("timerPanel"))
        self.assertEqual(self.parts.selected["key"], chosen)
        self.assertEqual(self.parts.selected["state"], "stopped")

    def test_schedule_link_opens_the_tab_of_the_current_schedule(self) -> None:
        self.preferences.setTimerInRail(True)
        self.assertTrue(self.service.load())
        self.ready()
        for custom, dock in ((False, TEMPORARY), (True, RIGHT)):
            with self.subTest(custom=custom):
                if custom:
                    self.assertTrue(self.service.execute(cmd.CreateSchedule("Workshop", "Intro", 60, True)))
                    self.ready()
                self.open_section("library")
                self.preferences.setTimerDock(dock)
                if dock == TEMPORARY:
                    qml(self.item("quick_timer")).click()
                self.settle()
                qml(self.item("timerSchedule")).click()
                self.assertTrue(wait_until(qml(self.workspace).activePageChanged, self.shows_timer_page))
                self.settle()
                self.assertEqual(self.item("timerTabs").property("currentIndex"), int(custom))

    def shows_timer_page(self) -> bool:
        return bool(self.visible("timerPage")) and not self.window.property("popupBlocking")

    def test_empty_schedule_offers_to_add_parts(self) -> None:
        self.assertTrue(self.service.load())
        self.ready()
        self.assertTrue(self.service.execute(cmd.CreateSchedule("Workshop", select=True)))
        self.ready()
        self.pin(BOTTOM)
        self.assertFalse(self.visible("partPanel"))
        qml(self.item("timerAddParts")).click()
        self.assertTrue(wait_until(qml(self.workspace).activePageChanged, self.shows_timer_page))
        page = self.item("timerPage")
        self.assertTrue(wait_until(qml(page).draftingChanged, lambda: page.property("drafting")))

    def test_a_schedule_changed_elsewhere_can_be_reloaded_from_the_panel(self) -> None:
        self.pin(BOTTOM)
        primary = self.scene("partPrimary")
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE timer_state SET revision = revision + 1")
        qml(self.item("partPrimary")).click()
        self.assertTrue(wait_until(self.service.saved, lambda: not self.service.busy))
        self.assertEqual(self.service.error, "schedule_stale")
        self.settle()
        self.assertEqual(self.scene("partPrimary"), primary)
        self.press("timerReload")
        self.assertFalse(self.visible("timerReload"))
        self.press("partPrimary")
        self.assertTrue(self.parts.summary["running"])

    def test_the_panel_clock_runs_only_while_a_view_shows_it(self) -> None:
        self.pin(RIGHT)
        self.press("partPrimary")
        self.assertTrue(self.service.parts.scheduled)
        self.preferences.setTimerDock(BOTTOM)
        self.settle()
        self.assertTrue(self.service.parts.scheduled)
        self.preferences.setTimerDock(TEMPORARY)
        self.settle()
        self.assertFalse(self.service.parts.scheduled)

    def test_controls_keep_their_place_through_the_life_of_a_part(self) -> None:
        for dock, size in (
            (RIGHT, QSize(1280, 800)),
            (RIGHT, QSize(980, 530)),
            (BOTTOM, QSize(1280, 800)),
            (BOTTOM, QSize(1000, 700)),
            (BOTTOM, QSize(680, 530)),
        ):
            with self.subTest(dock=dock, size=size.toTuple()):
                self.resize_window(self.window, size)
                self.pin(dock)
                self.press("partFollowing")
                idle = {name: self.scene(name) for name in CONTROLS}
                self.press("partPrimary")
                self.assertEqual({name: self.scene(name) for name in CONTROLS}, idle)
                self.press("partAdjust1")
                self.assertEqual({name: self.scene(name) for name in CONTROLS}, idle)
                self.press("partPrimary")
                self.assertEqual({name: self.scene(name) for name in CONTROLS}, idle)
                bounds = self.window.contentItem().boundingRect()
                if dock == BOTTOM:
                    for name in CONTROLS:
                        self.assertTrue(bounds.contains(self.scene(name)), name)
                # The next correction cannot reach into a recorded part.
                self.assertTrue(self.service.execute(cmd.Run("reset", self.parts.selected["key"])))
                self.ready()

    def test_the_smallest_bottom_dock_fits_every_command(self) -> None:
        self.resize_window(self.window, QSize(680, 530))
        qml(self.session).timer.clock.setPacing("monitor")
        self.preferences.setPanelSize("bottom", 1)
        self.pin(BOTTOM)
        panel = self.scene("timerPanel")
        areas = {name: self.scene(name) for name in CONTROLS}
        for name, area in areas.items():
            self.assertTrue(panel.contains(area), name)
            for other, taken in areas.items():
                self.assertTrue(name == other or not area.intersects(taken), (name, other))

    def test_the_temporary_panel_confirms_a_reset_on_top_of_itself(self) -> None:
        self.preferences.setTimerInRail(True)
        qml(self.item("quick_timer")).click()
        self.ready()
        self.press("partPrimary")
        self.press("partAdjust1")
        self.press("partPrimary")
        qml(self.item("partReset")).click()
        panel = self.item("timerPanel")
        dialog = qml(require_type(panel.findChild(QObject, "timerConfirmation"), QObject))
        self.assertTrue(dialog.property("visible"))
        self.assertEqual(self.parts.selected["state"], "stopped")
        dialog.accept()
        self.ready()
        self.assertEqual(self.parts.selected["state"], "idle")
        self.assertTrue(self.item("timerPanel"))

    def test_each_profile_keeps_its_own_panel(self) -> None:
        self.pin(RIGHT)
        self.open_profile("Second")
        self.settle()
        self.assertFalse(self.preferences.timerInRail)
        self.assertFalse(self.visible("timerPanel"))
        self.open_profile("First")
        self.ready()
        self.assertTrue(self.item("timerPanel"))
