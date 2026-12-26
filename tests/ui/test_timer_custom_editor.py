"""Operator workflows through a real timer service with a disposable profile."""

from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QObject, QPointF, QSize, Qt, QUrl
from PySide6.QtQml import QQmlApplicationEngine, QQmlComponent
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtTest import QTest

from solin.bootstrap import UI
from solin.features.meetings.weeks import MeetingWeeks
from solin.features.profiles.model import ProfileData
from solin.features.profiles.preferences import Preferences
from solin.features.profiles.repository import ProfileRepository
from solin.features.profiles.worker import StorageWorker
from solin.features.timer import commands as cmd
from solin.features.timer.custom_editor import CustomEditor
from solin.features.timer.custom_editor_draft import DraftRows, duration
from solin.features.timer.service import Timers
from solin.features.timer.snapshots import Group, Plan
from tests.support.qml import QQmlListReference, qml, require_type
from tests.support.qt import owned
from tests.support.signals import wait_until
from tests.support.window_case import WindowTestCase


def test_part_lengths_and_transition_estimates_have_different_bare_units():
    assert duration("5") == 300
    assert duration("5", estimate=True) == 5
    assert duration("0", estimate=True) == 0
    assert duration("1:01:30") == 3690
    for invalid in ("", "0", "1:60", "24:00:00", "-1", "1:2:3:4", "1.5"):
        assert duration(invalid) < 0


class CustomEditorTests(WindowTestCase):
    def setUp(self):
        root = owned(self, QObject())
        path = Path(self.enterContext(TemporaryDirectory())) / "profiles.db"
        with closing(ProfileRepository(path)) as store:
            profile = store.create("Editor")
        worker = StorageWorker(path, root)
        worker.start()
        self.addCleanup(worker.finish)
        self.service = Timers(
            profile, Preferences(ProfileData(), root), MeetingWeeks(root), worker.submit_timer, root
        )
        self.addCleanup(self.service.shutdown)
        worker.timerCompleted.connect(self.service.completed)
        self.editor = CustomEditor(self.service, root)
        self.rows = require_type(self.editor.property("rows"), DraftRows)
        self.assertTrue(self.service.load())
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
                required property var editor
                width: 900
                height: 740
                TimerSchedules { objectName: "host"; editor: window.editor }
            }""",
            QUrl.fromLocalFile(UI.as_posix() + "/"),
        )
        self.assertTrue(component.isReady(), component.errorString())
        self.window = owned(
            self, require_type(component.createWithInitialProperties({"editor": self.editor}), QQuickWindow)
        )
        self.host = qml(require_type(self.window.findChild(QQuickItem, "host"), QQuickItem))

    def wait(self, error: str = ""):
        self.assertTrue(wait_until(self.service.saved, lambda: not self.service.busy))
        self.assertEqual(self.service.error, error)

    @property
    def plan(self) -> Plan:
        return require_type(self.service.plan, Plan)

    def control(self, name: str):
        self.app.processEvents()
        for item in self.visual_items(self.window.contentItem()):
            item.ensurePolished()
        return qml(
            next(
                item
                for item in self.visual_items(self.window.contentItem())
                if item.objectName() == name and item.isVisible()
            )
        )

    def closed(self):
        self.assertTrue(wait_until(self.host.openedChanged, lambda: not self.host.property("opened")))

    def wait_for_dialog(self, name: str):
        dialog = qml(require_type(self.host.findChild(QObject, name), QObject))
        self.assertTrue(wait_until(dialog.opened, lambda: bool(dialog.property("opened"))))
        return dialog

    def test_create_edit_cancel_and_keyboard_move(self):
        self.activate_window()
        self.host.showAction("create", None)
        self.control("customScheduleName").setProperty("text", "Workshop")
        self.control("customSubmit").click()
        self.wait()
        self.closed()
        self.assertIsNotNone(self.plan.custom)
        self.host.edit()
        self.wait_for_dialog("customStructure")
        self.control("customAddSection").click()
        entry = self.wait_for_dialog("customEntry")
        name = self.control("customEntryName")
        self.assertTrue(name.hasActiveFocus())
        name.setProperty("text", "Opening")
        self.key(Qt.Key.Key_Return)
        self.assertEqual(self.rows.rowCount(), 1)
        self.assertTrue(wait_until(entry.closed, lambda: not entry.property("visible")))
        self.assertTrue(self.editor.putPart("", "Introduction", "1:20", ""))
        rows = self.control("customDraftRows")
        rows.select(1, True)
        self.key(Qt.Key.Key_Up, Qt.KeyboardModifier.AltModifier)
        self.assertTrue(rows.hasActiveFocus())
        self.assertEqual(self.rows.items[1]["parentKey"], self.rows.items[0]["key"])
        self.key(Qt.Key.Key_Escape)
        self.closed()
        self.assertFalse(self.plan.entries)
        self.assertFalse(self.rows.items)

    def open_grouped_draft(self):
        self.editor.create("Workshop", "Intro", "2")
        self.wait()
        self.activate_window()
        self.host.edit()
        self.wait_for_dialog("customStructure")
        self.assertTrue(self.editor.putSection("", "Opening", "music", "#41B6C4"))
        self.assertTrue(self.editor.putPart("", "Demo", "3", self.rows.items[-1]["key"]))
        rows = self.control("customDraftRows")
        rows.forceLayout()
        return rows

    def test_right_click_targets_the_draft_row_without_editing(self):
        rows = self.open_grouped_draft()
        rows.select(0, True)
        point = rows.mapToScene(QPointF(rows.width() / 2, rows.property("rowHeight") * 1.5)).toPoint()
        QTest.mouseClick(self.window, Qt.MouseButton.RightButton, pos=point)
        self.assertEqual(rows.property("currentIndex"), 1)
        self.key(Qt.Key.Key_Escape)
        self.assertTrue(self.host.property("opened"))

    def test_tab_reaches_edit_for_current_part(self):
        rows = self.open_grouped_draft()
        rows.select(2, True)
        self.key(Qt.Key.Key_Tab)
        focus = self.window.activeFocusItem()
        assert focus
        self.assertEqual(focus.property("glyph"), "edit")
        self.assertIs(self.key(Qt.Key.Key_Backtab), rows.property("currentItem"))
        self.key(Qt.Key.Key_Right)
        self.key(Qt.Key.Key_Space)
        self.assertEqual(self.control("customEntryName").property("text"), "Demo")

    def test_drag_across_bottom_boundary_of_section(self):
        rows = self.open_grouped_draft()
        height = rows.property("rowHeight")
        intro, group, demo = self.rows.items

        def drag(source: int, target: float):
            # A previous drop can leave a painted row moving over another grip.
            slots = [item for item in self.visual_items(rows) if item.property("rowKey")]
            for slot in slots:
                self.assertTrue(
                    wait_until(qml(slot).landingChanged, lambda slot=slot: slot.property("landing") == 0)
                )
            # ListView.forceLayout() does not flush the surrounding Qt Quick layout.
            self.window.update()
            self.assertTrue(wait_until(self.window.afterSynchronizing, None, queued=True))
            key = self.rows.items[source]["key"]
            slot = next(item for item in self.visual_items(rows) if item.property("rowKey") == key)
            grip = require_type(slot.property("handle"), QQuickItem)
            start = grip.mapToScene(QPointF(grip.width() / 2, grip.height() / 2)).toPoint()
            end = rows.mapToScene(QPointF(rows.width() / 2, target * height)).toPoint()
            QTest.mousePress(self.window, Qt.MouseButton.LeftButton, pos=start)
            try:
                self.assertEqual(rows.property("dragFrom"), source)
                QTest.mouseMove(self.window, end)
                self.assertTrue(rows.property("reordering"))
            finally:
                QTest.mouseRelease(self.window, Qt.MouseButton.LeftButton, pos=end)

        drag(0, 2.95)
        self.assertEqual([r["key"] for r in self.rows.items], [group["key"], demo["key"], intro["key"]])
        self.assertEqual(self.rows.items[-1]["parentKey"], "")
        drag(2, 1.65)
        self.assertEqual(self.rows.items[-1]["parentKey"], group["key"])
        drag(2, 2.98)
        self.assertEqual(self.rows.items[-1]["parentKey"], "")
        drag(2, 1.65)
        # Moving a section must carry all of its children, preserving their identities.
        self.assertTrue(self.editor.putPart("", "Final", "2", ""))
        rows.forceLayout()
        drag(0, 3.9)
        self.assertEqual([r["key"] for r in self.rows.items[1:]], [group["key"], demo["key"], intro["key"]])

    def test_timing_opens_on_compact_window(self):
        self.editor.create("Workshop", "Intro", "2")
        self.wait()
        self.resize_window(self.window, QSize(510, 520))
        self.assertFalse(self.host.property("opened"))
        self.host.timing()
        self.control("customWindow").click()
        tabs = QQmlListReference(self.control("customTimingTabs"), "contentChildren")
        qml(require_type(tabs.at(1), QQuickItem)).click()
        parts = self.control("customTimingRows")
        self.assertEqual(parts.property("count"), 1)
        self.assertGreaterEqual(parts.height(), parts.property("currentItem").height())
        self.control("customAdjustable").click()
        qml(require_type(tabs.at(2), QQuickItem)).click()
        before = self.control("customBefore")
        before.forceActiveFocus()
        for _ in range(4):
            self.key(Qt.Key.Key_9)
        qml(require_type(tabs.at(1), QQuickItem)).click()
        self.control("customSubmit").click()
        self.assertEqual(self.editor.error, "estimate")
        self.assertTrue(self.control("customBefore").hasActiveFocus())
        self.key(Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        self.key(Qt.Key.Key_1)
        self.key(Qt.Key.Key_5)
        self.control("customSubmit").click()
        self.wait()
        self.closed()
        part = next(self.plan.parts())
        self.assertEqual(part.adjustment_weight, 1)
        window = self.plan.window
        assert window
        self.assertEqual(window.transitions.before_part_seconds, ((part.id, 15),))

    def test_manager_selection_and_delete_guard_the_original_revision(self):
        self.editor.create("One", "First", "1")
        self.wait()
        first = self.plan.custom
        assert first
        self.editor.create("Two", "", "")
        self.wait()
        second = self.plan.custom
        assert second
        self.editor.manage("rename", first.id, first.revision, "Renamed")
        self.wait()
        self.assertEqual(self.plan.custom, second)
        self.editor.manage("delete", first.id, first.revision, "")
        self.wait("schedule_stale")
        self.assertTrue(self.service.load())
        self.wait()
        updated = next(row for row in self.plan.catalog if row.id == first.id)
        self.assertEqual(updated.title, "Renamed")
        self.assertTrue(self.service.execute(cmd.CustomSchedule("select", updated.id, updated.revision)))
        self.wait()
        self.assertEqual(self.plan.custom, updated)
        self.editor.manage("delete", updated.id, updated.revision, "")
        self.wait()
        self.assertEqual(self.plan.custom, second)
        self.editor.manage("delete", second.id, second.revision, "")
        self.wait()
        self.assertIsNone(self.plan.custom)
        self.assertFalse(self.plan.catalog)

    def test_direct_edit_is_blocked_during_execution(self):
        self.editor.create("One", "First", "1")
        self.wait()
        self.assertTrue(self.service.execute(cmd.Run("start", next(self.plan.parts()).id)))
        self.wait()
        self.assertFalse(self.editor.begin(False))
        self.assertFalse(self.editor.begin(True))

    def test_section_edits_validate_before_writing_and_reject_stale_revisions(self):
        self.editor.create("One", "", "")
        self.wait()
        self.assertTrue(self.editor.begin(False))
        self.assertTrue(self.editor.putSection("", "Opening", "book", "#336699"))
        self.editor.save()
        self.wait()
        self.editor.discard()
        original = require_type(self.plan.entries[0], Group)
        schedule = self.plan.custom
        assert schedule
        self.editor.updateSection(schedule.id, schedule.revision, original.id, "New", "clock", "invalid")
        self.wait("invalid")
        self.assertEqual(self.plan.entries[0], original)
        self.editor.updateSection(schedule.id, schedule.revision, original.id, "New", "clock", "#119988")
        self.wait()
        changed = require_type(self.plan.entries[0], Group)
        self.assertEqual((changed.title, changed.icon.value, changed.color), ("New", "clock", "#119988"))
        self.editor.deleteSection(schedule.id, schedule.revision, original.id)
        self.assertFalse(self.service.busy)
        self.assertEqual(self.editor.error, "schedule_stale")
        self.assertEqual(self.plan.entries[0], changed)

    def test_structure_budget_failure_retry_and_stale_selection(self):
        self.editor.create("One", "First", "1")
        self.wait()
        self.assertTrue(self.editor.begin(True))
        self.editor.saveTiming("11:00", "11:05", "", "")
        self.wait()
        self.editor.discard()
        self.assertTrue(self.editor.begin(False))
        self.assertTrue(self.editor.putSection("", "Section", "music", "#41B6C4"))
        first, section = self.rows.items
        self.assertFalse(self.rows.move(first["key"], "gone", ""))
        self.assertTrue(self.rows.move(first["key"], section["key"], ""))
        self.assertFalse(self.rows.remove(section["key"]))
        self.assertTrue(self.editor.putPart("", "Second", "5", ""))
        self.editor.save()
        self.wait("duration_budget")
        self.assertEqual(self.editor.total, 360)
        self.assertEqual(len(self.plan.entries), 1)
        self.assertTrue(self.rows.remove(self.rows.items[-1]["key"]))
        self.editor.save()
        self.wait()
        self.editor.discard()
        saved = require_type(self.plan.entries[0], Group)
        self.assertEqual((saved.color, saved.parts[0].id), ("#41b6c4", first["key"]))
        self.assertTrue(self.editor.begin(False))
        self.assertTrue(self.service.execute(cmd.CreateSchedule("Two", select=True)))
        self.wait()
        self.editor.save()
        self.assertFalse(self.service.busy)
        self.assertEqual(self.editor.error, "schedule_stale")
        self.assertFalse(self.plan.entries)

    def test_timing_estimates_zero_auto_and_duplicate(self):
        self.editor.create("One", "First", "1:10")
        self.wait()
        self.assertTrue(self.editor.begin(True))
        self.editor.setAdjustment(0, 35, "0")
        self.assertEqual(self.editor.windowSeconds("23:55", "00:05"), 600)
        self.assertEqual(self.editor.windowSeconds("23:55", "23:55"), 0)
        self.editor.saveTiming("23:55", "00:05", "1:00", "60:00")
        self.assertFalse(self.service.busy)
        self.assertEqual(self.editor.error, "estimate")
        self.editor.saveTiming("23:55", "00:05", "1:00", "")
        self.wait()
        self.editor.discard()
        original = self.plan.custom
        assert original
        self.editor.manage("duplicate", original.id, original.revision, "Copy")
        self.wait()
        part = next(self.plan.parts())
        self.assertEqual(part.adjustment_weight, 35)
        window = self.plan.window
        assert window
        self.assertEqual(window.duration_seconds, 600)
        self.assertEqual(window.transitions.before_part_seconds, ((part.id, 0),))
        self.assertIsNone(window.transitions.closing_seconds)
        self.assertEqual(window.untracked_seconds, 60)
        self.assertTrue(self.editor.begin(True))
        self.editor.saveTiming("", "", "1:00", "")
        self.wait()
        self.assertIsNone(self.plan.window)
        self.assertEqual(next(self.plan.parts()).adjustment_weight, 35)
