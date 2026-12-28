"""Operator workflow with real storage, isolated network and simulated playback."""

from unittest.mock import patch

from PySide6.QtCore import QObject, QPointF, QSize, Qt, QUrl
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QSignalSpy, QTest

from solin.features.monitors.presenter import Monitors
from solin.features.profiles.session import ProfileSession
from solin.features.timer import commands as cmd
from solin.features.timer.presenter import TimerPresenter
from solin.features.timer.workbook import WorkbookLookup
from tests.support.playback import simulate_playback
from tests.support.qml import QQmlListReference, qml, require_type
from tests.support.signals import wait_until
from tests.support.window_case import WindowTestCase


class TimerPageTests(WindowTestCase):
    def setUp(self):
        simulate_playback(self)
        self.lookup = self.enterContext(patch.object(WorkbookLookup, "request"))
        self.create_window()
        self.session = require_type(self.workspace.property("session"), ProfileSession)
        self.service = self.session.timers
        self.parts = qml(require_type(self.session.findChild(TimerPresenter), TimerPresenter))

    def ready(self):
        self.assertTrue(wait_until(self.service.saved, lambda: not self.service.busy))
        self.assertIsNotNone(self.service.plan)
        self.assertFalse(self.service.error)
        self.app.processEvents()

    def item(self, name: str) -> QQuickItem:
        return next(
            i
            for i in self.visual_items(self.window.contentItem())
            if i.objectName() == name and i.isVisible()
        )

    def activate_tab(self, index: int):
        buttons = QQmlListReference(self.item("timerTabs"), "contentChildren")
        button = require_type(buttons.at(index), QQuickItem)
        qml(button).click()

    def press(self, name: str):
        button = self.item(name)
        self.assertTrue(button.isEnabled())
        qml(button).click()
        self.ready()

    def test_preloaded_schedule_keeps_hand_visible_across_tab_changes(self):
        self.service.load()
        self.ready()
        self.open_section("timer")
        self.press("timerOutput")
        hand = self.item("timerManualHandButton")
        monitor = self.item("timerOutput")
        self.assertTrue(hand.isEnabled())
        self.activate_tab(2)
        self.assertFalse(hand.isVisible())
        self.activate_tab(0)
        for size in (self.window.size(), QSize(680, 610)):
            self.resize_window(self.window, size)
            for item in self.visual_items(self.window.contentItem()):
                item.ensurePolished()
            self.assertTrue(hand.isVisible())
            edge = hand.mapToItem(monitor, QPointF(hand.width(), hand.height() / 2))
            self.assertLessEqual(edge.x(), 0)
            self.assertAlmostEqual(edge.y(), monitor.height() / 2, delta=1)
            today = self.item("currentWeek")
            self.assertLessEqual(today.mapToItem(hand, QPointF(today.width(), 0)).x(), 0)

    def test_manual_hand_is_available_while_running_and_tracks_the_clock(self):
        self.open_section("timer")
        self.ready()
        hand = self.item("timerManualHandButton")
        self.assertFalse(hand.isEnabled())
        self.press("timerOutput")
        self.press("partPrimary")
        self.assertTrue(hand.isEnabled())
        hand.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Space)
        self.assertTrue(hand.property("checked"))
        self.resize_window(self.window, QSize(680, 610))
        for item in self.visual_items(self.window.contentItem()):
            item.ensurePolished()
        self.assertTrue(hand.hasActiveFocus())
        self.press("timerOutput")
        self.assertFalse(hand.isEnabled())
        self.assertFalse(hand.property("checked"))

    def test_compact_adjust_and_advance_commit_without_replacing_the_list(self):
        self.open_section("timer")
        self.ready()
        self.assertFalse(self.item("partPanel").property("compact"))
        key = self.parts.selected["key"]
        following = self.parts.upcoming["key"]
        resets = QSignalSpy(self.parts.rows.modelReset)
        self.press("partPrimary")
        self.assertTrue(self.parts.summary["running"])
        self.item("partPrimary").forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.resize_window(self.window, QSize(700, 610))
        for item in self.visual_items(self.window.contentItem()):
            item.ensurePolished()
        self.assertTrue(self.item("partPanel").property("compact"))
        self.app.processEvents()
        self.assertTrue(self.item("partPrimary").hasActiveFocus())
        self.press("partAdjust1")
        self.assertGreaterEqual(self.parts.live["elapsed"], 1)
        self.press("partNext")
        self.assertEqual(self.parts.selected["key"], following)
        result = next(row for row in self.parts.rows.entries if row["key"] == key)
        self.assertEqual(result["state"], "stopped")
        self.assertGreaterEqual(result["result"], 1)
        self.assertEqual(resets.count(), 0)
        self.press("partPrimary")
        self.assertEqual(self.parts.selected["state"], "stopped")
        qml(self.item("partPrimary")).click()
        page = self.item("timerPage")
        self.assertTrue(page.property("drafting"))
        self.key(Qt.Key.Key_Escape)
        self.assertTrue(wait_until(qml(page).draftingChanged, lambda: not page.property("drafting")))
        self.assertFalse(self.parts.summary["running"])

    def status_icons(self, key: str) -> list[str]:
        row = self.item("timerRow_" + key)
        return [
            url.fileName()
            for item in self.visual_items(row)
            if item.isVisible() and isinstance(url := item.property("source"), QUrl) and not url.isEmpty()
        ]

    def test_panel_reset_confirms_and_clears_only_the_selected_result(self):
        self.open_section("timer")
        self.ready()
        first = self.parts.selected["key"]
        self.press("partPrimary")
        self.press("partAdjust1")
        self.press("partNext")
        self.press("partPrimary")
        self.parts.select(first)
        selected = self.parts.selected
        self.assertGreaterEqual(selected["result"], 1)
        self.assertEqual(self.parts.summary["completed"], 2)
        self.assertIn("check.svg", self.status_icons(first))

        self.press("partReset")
        page = self.item("timerPage")
        dialog = qml(require_type(page.findChild(QObject, "timerConfirmation"), QObject))
        self.assertTrue(dialog.property("visible"))
        self.key(Qt.Key.Key_Escape)
        self.assertTrue(wait_until(dialog.visibleChanged, lambda: not dialog.property("visible")))
        self.assertEqual(self.parts.selected, selected)

        self.item("partReset").forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.resize_window(self.window, QSize(700, 610))
        self.app.processEvents()
        self.assertTrue(self.item("partReset").hasActiveFocus())
        self.key(Qt.Key.Key_Space)
        self.assertTrue(dialog.property("visible"))
        dialog.accept()
        self.ready()
        self.assertEqual(self.parts.selected["key"], selected["key"])
        self.assertEqual(self.parts.selected["state"], "idle")
        self.assertEqual(self.parts.selected["result"], 0)
        self.assertEqual(self.parts.selected["planned"], selected["planned"])
        self.assertEqual(self.parts.summary["completed"], 1)
        self.assertNotIn("check.svg", self.status_icons(first))
        self.assertFalse(self.parts.summary["running"])

    def test_section_steps_keep_the_header_and_exclude_the_bible_study(self):
        self.open_section("timer")
        self.ready()
        view = self.item("timerParts")
        rows = self.parts.rows
        index = next(i for i, row in enumerate(rows.entries) if row["key"] == "living")
        count = rows.entries[index]["count"]
        study = rows.entries[index + count + 1]["key"]
        view.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        view.setProperty("currentIndex", index)
        resets = QSignalSpy(rows.modelReset)
        self.key(Qt.Key.Key_Right)
        self.ready()
        self.assertEqual(rows.entries[index]["count"], count + 1)
        self.assertEqual(rows.entries[index + count + 2]["key"], study)
        self.assertEqual(view.property("currentIndex"), index)
        self.key(Qt.Key.Key_Left)
        self.ready()
        self.assertEqual(rows.entries[index]["count"], count)
        self.assertEqual(rows.entries[index + count + 1]["key"], study)
        self.assertEqual(resets.count(), 0)

    def test_removing_an_edited_part_requires_confirmation(self):
        self.open_section("timer")
        self.ready()
        rows = self.parts.rows
        index = next(i for i, row in enumerate(rows.entries) if row["key"] == "ministry")
        self.item("timerParts").setProperty("currentIndex", index)
        self.press("addPart_ministry")
        key = rows.entries[index + rows.entries[index]["count"]]["key"]
        self.parts.editPart(key, "Assignment", 300, False, self.parts.summary["revision"])
        self.ready()
        self.press("removePart_ministry")
        page = self.item("timerPage")
        dialog = qml(require_type(page.findChild(QObject, "timerConfirmation"), QObject))
        self.assertTrue(dialog.property("visible"))
        self.assertIn(key, [row["key"] for row in rows.entries])
        dialog.accept()
        self.ready()
        self.assertNotIn(key, [row["key"] for row in rows.entries])

    def test_section_removal_protects_running_and_recorded_parts(self):
        self.open_section("timer")
        self.ready()
        rows = self.parts.rows
        index = next(i for i, row in enumerate(rows.entries) if row["key"] == "ministry")
        key = rows.entries[index + rows.entries[index]["count"]]["key"]
        self.parts.start(key)
        self.ready()
        self.assertFalse(self.item("removePart_ministry").isEnabled())
        self.press("partPrimary")
        self.press("removePart_ministry")
        page = self.item("timerPage")
        self.assertTrue(page.property("drafting"))
        self.key(Qt.Key.Key_Escape)
        self.assertTrue(wait_until(qml(page).draftingChanged, lambda: not page.property("drafting")))
        self.assertEqual(self.parts.selected["key"], key)
        self.assertEqual(self.parts.selected["state"], "stopped")

    def test_schedules_have_their_own_tab_and_share_the_timer_workspace(self):
        self.open_section("timer")
        self.ready()
        self.press("nextWeek")
        meeting = self.parts.summary["meeting"]
        week = self.parts.summary["week"]
        meetings = self.item("timerMeeting")
        tree = self.item("timerParts")
        tabs = self.item("timerTabs")
        self.activate_tab(1)
        self.assertFalse(meetings.isVisible())
        self.assertFalse(tree.isVisible())
        page = self.item("timerPage")
        for name in ("Workshop", "Conference"):
            self.press("newCustomSchedule")
            self.item("customScheduleName").setProperty("text", name)
            self.item("customFirstPart").setProperty("text", "Intro")
            self.press("customSubmit")
            self.assertTrue(wait_until(qml(page).draftingChanged, lambda: not page.property("drafting")))
            self.ready()
            self.assertEqual(tabs.property("currentIndex"), 1)
            self.assertTrue(self.parts.summary["custom"])
            self.assertFalse(meetings.isVisible())
            self.assertIs(self.item("timerParts"), tree)
            self.assertEqual(self.item("customCatalog").property("currentText"), name)

        plan = self.service.plan
        assert plan is not None
        chosen = next(entry for entry in plan.catalog if entry.title == "Workshop")
        qml(self.item("customCatalog")).chosen.emit(chosen.id)
        self.ready()
        self.assertEqual(tabs.property("currentIndex"), 1)
        self.assertEqual(self.item("customCatalog").property("currentText"), chosen.title)
        self.press("partPrimary")
        self.press("partAdjust1")
        self.activate_tab(2)
        self.assertFalse(self.service.parts.scheduled)
        self.activate_tab(0)
        self.assertEqual(tabs.property("currentIndex"), 2)
        self.activate_tab(1)
        self.assertEqual(tabs.property("currentIndex"), 1)
        self.assertTrue(self.parts.summary["running"])
        self.assertTrue(self.service.parts.scheduled)
        self.press("partPrimary")
        result = self.parts.selected["result"]
        self.assertGreaterEqual(result, 1)

        self.activate_tab(0)
        self.ready()
        self.assertFalse(self.parts.summary["custom"])
        self.assertEqual(self.parts.summary["meeting"], meeting)
        self.assertEqual(self.parts.summary["week"], week)
        self.assertTrue(meetings.isVisible())
        self.assertIs(self.item("timerParts"), tree)
        self.activate_tab(1)
        self.ready()
        self.assertEqual(self.item("customCatalog").property("currentText"), chosen.title)
        self.assertEqual(self.parts.selected["result"], result)

    def open_section_schedule(self):
        self.assertTrue(self.service.load())
        self.ready()
        self.assertTrue(self.service.execute(cmd.CreateSchedule("Workshop", select=True)))
        self.ready()
        plan = self.service.plan
        assert plan and plan.custom
        self.assertTrue(
            self.service.execute(
                cmd.EditSchedule(
                    plan.custom.id,
                    plan.custom.revision,
                    "add_section",
                    {"title": "Opening", "color": "#336699", "icon": "book"},
                )
            )
        )
        self.ready()
        self.open_section("timer")
        view = self.item("timerParts")
        qml(view).forceLayout()
        view.setProperty("currentIndex", 0)
        return view

    def wait_for_dismissal(self):
        self.assertTrue(
            wait_until(
                qml(self.window).popupBlockingChanged, lambda: not self.window.property("popupBlocking")
            )
        )

    def test_touch_hold_on_part_opens_commands_without_selecting_it(self):
        self.open_section("timer")
        self.ready()
        view = self.item("timerParts")
        qml(view).forceLayout()
        selected = self.parts.selected["key"]
        key = self.parts.upcoming["key"]
        row = self.item("timerRow_" + key)
        self.hold_for_popup(row.mapToScene(row.boundingRect().center()).toPoint())
        self.assertEqual(self.parts.selected["key"], selected)
        self.assertEqual(self.parts.rows.entries[view.property("currentIndex")]["key"], key)

    def test_custom_section_title_uses_the_selected_color(self):
        row = self.open_section_schedule().property("currentItem")
        entry = row.property("entry")
        title = next(item for item in self.visual_items(row) if item.property("text") == entry["title"])
        self.assertEqual(title.property("color").name(), entry["color"])

    def test_touch_hold_on_editable_section_offers_section_commands(self):
        view = self.open_section_schedule()
        row = view.property("currentItem")
        self.hold_for_popup(row.mapToScene(row.boundingRect().center()).toPoint())
        self.assertTrue(self.item("editCustomSection").isEnabled())

    def test_part_context_menu_follows_the_pointer_and_keeps_keyboard_anchored(self):
        self.open_section("timer")
        self.ready()
        view = self.item("timerParts")
        qml(view).forceLayout()
        row = self.item("timerRow_" + self.parts.selected["key"])

        def menu_position():
            self.app.processEvents()
            self.assertTrue(self.window.property("popupBlocking"))
            popup = require_type(self.window.activeFocusItem(), QQuickItem)
            position = popup.mapToItem(row, QPointF())
            self.key(Qt.Key.Key_Escape)
            self.wait_for_dismissal()
            return position

        click = QPointF(row.width() / 8, row.height() / 2)
        QTest.mouseClick(self.window, Qt.MouseButton.RightButton, pos=row.mapToScene(click).toPoint())
        self.assertLess((menu_position() - click).manhattanLength(), row.height() / 2)
        view.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_F10, Qt.KeyboardModifier.ShiftModifier)
        self.assertGreater(menu_position().x(), click.x() + row.height())

    def test_custom_header_requires_confirmation_and_only_deletes_empty_sections(self):
        view = self.open_section_schedule()
        for cancel in (True, False):
            view.forceActiveFocus(Qt.FocusReason.TabFocusReason)
            self.key(Qt.Key.Key_Menu)
            qml(self.item("deleteCustomSection")).click()
            self.assertTrue(self.parts.rows.entries)
            if cancel:
                self.key(Qt.Key.Key_Escape)
            else:
                self.press("customSubmit")
            self.wait_for_dismissal()
            self.assertEqual(len(self.parts.rows.entries), int(cancel))

    def test_custom_header_edits_and_adds_directly_without_opening_structure(self):
        view = self.open_section_schedule()
        row = view.property("currentItem")
        point = row.mapToScene(row.boundingRect().center()).toPoint()
        QTest.mouseClick(self.window, Qt.MouseButton.RightButton, pos=point)
        self.app.processEvents()
        self.assertTrue(self.window.property("popupBlocking"))
        qml(self.item("editCustomSection")).click()
        name = self.item("customEntryName")
        self.assertEqual(name.property("text"), "Opening")
        name.setProperty("text", "Introduction")
        self.press("customSubmit")
        self.wait_for_dismissal()
        header = self.parts.rows.entries[0]
        self.assertEqual(
            (header["title"], header["icon"], header["color"].lower()), ("Introduction", "book", "#336699")
        )

        view.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_F10, Qt.KeyboardModifier.ShiftModifier)
        qml(self.item("addCustomSectionPart")).click()
        self.item("customEntryName").setProperty("text", "Welcome")
        self.press("customSubmit")
        self.wait_for_dismissal()
        plan = self.service.plan
        assert plan
        (part,) = plan.parts()
        self.assertEqual((part.title, part.section_id), ("Welcome", header["key"]))
        view.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        view.setProperty("currentIndex", 0)
        self.key(Qt.Key.Key_Menu)
        self.assertFalse(self.item("deleteCustomSection").isEnabled())
        self.key(Qt.Key.Key_Escape)
        self.wait_for_dismissal()

        self.assertTrue(self.service.execute(cmd.Run("start", part.id)))
        self.ready()
        view.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        view.setProperty("currentIndex", 0)
        self.key(Qt.Key.Key_Menu)
        self.assertFalse(self.window.property("popupBlocking"))

    def test_preloaded_custom_schedule_and_deleting_the_last_one_keep_the_schedules_tab(self):
        self.assertTrue(self.service.load())
        self.ready()
        self.assertTrue(self.service.execute(cmd.CreateSchedule("Workshop", select=True)))
        self.ready()
        self.open_section("timer")
        tabs = self.item("timerTabs")
        self.assertEqual(tabs.property("currentIndex"), 1)
        self.assertEqual(self.item("customCatalog").property("currentText"), "Workshop")
        plan = self.service.plan
        assert plan is not None and plan.custom is not None
        self.assertTrue(
            self.service.execute(
                cmd.CustomSchedule("delete", plan.custom.id, plan.custom.revision, replace_active=True)
            )
        )
        self.ready()
        self.assertEqual(tabs.property("currentIndex"), 1)
        self.assertTrue(self.item("newCustomSchedule").isEnabled())
        self.assertFalse(self.parts.summary["custom"])
        self.activate_tab(0)
        self.assertTrue(self.item("timerMeeting").isVisible())

    def test_week_navigation_and_countdown_release_operator_demand(self):
        warnings: list[str] = []
        self.engine.warnings.connect(lambda errors: warnings.extend(e.toString() for e in errors))
        self.open_section("timer")
        self.ready()
        week = self.parts.summary["weekIndex"]
        self.press("nextWeek")
        self.assertEqual(self.parts.summary["weekIndex"], week + 1)
        self.press("previousWeek")
        self.assertEqual(self.parts.summary["weekIndex"], week)
        self.press("partPrimary")
        tabs = self.item("timerTabs")
        self.activate_tab(1)
        self.assertEqual(tabs.property("currentIndex"), 0)
        self.assertTrue(self.service.parts.scheduled)
        self.assertTrue(self.parts.summary["running"])
        self.activate_tab(2)
        self.app.processEvents()
        self.assertFalse([warning for warning in warnings if "Cannot open" in warning])
        self.assertFalse(self.service.parts.scheduled)
        self.assertTrue(self.parts.summary["running"])
        self.activate_tab(0)
        self.assertTrue(self.service.parts.scheduled)
        self.press("partPrimary")

    def test_keyboard_selection_and_stale_edit_leave_the_new_schedule_intact(self):
        self.open_section("timer")
        self.ready()
        first = self.parts.selected
        index = next(
            i for i, row in enumerate(self.parts.rows.entries) if row["key"] == self.parts.upcoming["key"]
        )
        view = self.item("timerParts")
        view.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        view.setProperty("currentIndex", index)
        self.key(Qt.Key.Key_Return)
        self.assertNotEqual(self.parts.selected, first)
        previous = self.parts.summary["revision"]
        self.press("nextWeek")
        errors = QSignalSpy(self.parts.failed)
        self.parts.editPart(first["key"], "Stale", 90, False, previous)
        self.assertEqual(errors.count(), 1)
        self.assertFalse(self.service.busy)

    def test_projection_loads_automatic_settings_without_opening_timer_or_querying_workbook(self):
        self.assertIsNone(self.service.plan)
        monitors = require_type(self.session.property("monitors"), Monitors)
        monitors.setWindowed(True)
        self.addCleanup(monitors.setWindowed, False)
        monitors.reportStatus("windowed", "offline")
        self.ready()
        self.lookup.assert_not_called()
        self.assertFalse(self.session.player.hasSession)
        self.assertFalse(self.service.parts.scheduled)
