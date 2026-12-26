from pathlib import Path
from typing import Any
from unittest.mock import patch

from PySide6.QtCore import QPoint, QPointF, QSize, Qt
from PySide6.QtGui import QAccessible
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QSignalSpy, QTest

from solin.features.profiles.preferences import Preferences
from tests.support.playback import simulate_playback
from tests.support.qml import qml, require_type
from tests.support.signals import wait_until
from tests.support.window_case import ShellCase

WIDE = QSize(1280, 800)
RIGHT, BOTTOM = "resizeRightPanel", "resizeBottomPanel"


class PanelSizeTests(ShellCase):
    def setUp(self) -> None:
        self.enterContext(patch("solin.features.obs.presenter.ObsClient.open"))
        simulate_playback(self)
        super().setUp()
        self.resize_window(self.window, WIDE)

    @property
    def session(self) -> Any:
        return qml(self.profiles).session

    @property
    def preferences(self) -> Preferences:
        return require_type(self.session.preferences, Preferences)

    def visible(self, name: str) -> list[QQuickItem]:
        return [
            item
            for item in self.visual_items(self.window.contentItem())
            if item.isVisible() and name in (item.objectName(), item.property("glyph"))
        ]

    def resizer(self, name: str) -> QQuickItem:
        (item,) = self.visible(name)
        return item

    def pin(self, name: str) -> QQuickItem:
        self.session.room.setPinned(name == RIGHT)
        self.session.obs.setEnabled(name == BOTTOM)
        self.session.obs.setDock(2 if name == BOTTOM else 0)
        return self.resizer(name)

    @staticmethod
    def center(item: QQuickItem) -> QPoint:
        return item.mapToScene(QPointF(item.width() / 2, item.height() / 2)).toPoint()

    def press(self, item: QQuickItem) -> QPoint:
        start = self.center(item)
        QTest.mousePress(self.window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start)
        return start

    def release(self, position: QPoint) -> None:
        QTest.mouseRelease(self.window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, position)

    def drag(self, item: QQuickItem, offset: QPoint) -> None:
        end = self.press(item) + offset
        QTest.mouseMove(self.window, end)
        self.release(end)

    def open_editor(self, name: str) -> None:
        self.window.show()
        self.open_section(name)
        editor = getattr(self.session, name)
        signal = editor.documentChanged if name == "scenes" else editor.readyChanged
        self.assertTrue(wait_until(signal, lambda: editor.property("ready")))
        self.resize_editor(WIDE.width())

    def resize_editor(self, width: int) -> None:
        self.resize_window(self.window, QSize(width, WIDE.height()))
        for item in self.visual_items(self.workspace):
            item.ensurePolished()

    def test_editor_divider_commits_only_on_release_and_survives_restart(self) -> None:
        self.open_editor("scenes")
        panel = self.resizer("scenesPanel")
        handle = self.resizer("scenesPanelResizer")
        width = panel.width()
        self.assertGreater(width, 0)
        changes = QSignalSpy(self.preferences.panelSizesChanged)
        end = self.press(handle) - QPoint(28, 0)
        QTest.mouseMove(self.window, end)
        self.assertEqual(changes.count(), 0)
        self.release(end)
        self.resizer("sceneSplit").ensurePolished()
        self.assertEqual(panel.width(), width - 28)
        self.assertEqual(changes.count(), 1)
        database = self.database
        self.close_window_without_confirmation()
        self.create_window(database=database)
        self.open_editor("scenes")
        self.assertEqual(self.resizer("scenesPanel").width(), width - 28)

    def test_editors_shrink_to_each_minimum_before_floating_and_restore_in_reverse(self) -> None:
        for page, left, right, canvas in (
            ("scenes", "scenes", "sources", 520),
            ("compositions", "layers", "properties", 480),
        ):
            with self.subTest(page):
                self.open_editor(page)
                self.resize_editor(1600)
                leading = self.resizer(left + "Panel")
                trailing = self.resizer(right + "Panel")
                row = trailing.parentItem()
                # Find the space the window uses outside the canvas and panels.
                base = round(self.window.width() - row.width() + canvas)
                gap = row.property("spacing")
                right_min = trailing.property("minimumWidth")
                left_min = leading.property("minimumWidth")
                right_size = trailing.width()
                left_size = leading.width()
                changes = QSignalSpy(self.preferences.panelSizesChanged)
                for delta in (20, 1, 0, -1, 0, 1, 20):
                    self.resize_editor(round(base + 2 * gap + right_size + left_min + delta))
                    self.assertEqual(trailing.width(), right_size)
                    self.assertEqual(leading.isVisible(), delta >= 0)
                    if delta >= 0:
                        self.assertEqual(leading.width(), left_min + delta)
                for delta in (20, 1, 0, -1, 0, 1, 20):
                    self.resize_editor(round(base + gap + right_min + delta))
                    self.assertFalse(leading.isVisible())
                    self.assertEqual(trailing.isVisible(), delta >= 0)
                    if delta >= 0:
                        self.assertEqual(trailing.width(), right_min + delta)
                self.resize_editor(1600)
                self.assertEqual((leading.width(), trailing.width()), (left_size, right_size))
                self.assertEqual(changes.count(), 0)

    def test_editor_keys_and_manual_resize_while_constrained_replace_the_preference(self) -> None:
        for page, left, right in (("scenes", "scenes", "sources"), ("compositions", "layers", "properties")):
            with self.subTest(page):
                self.open_editor(page)
                self.resize_editor(1600)
                for name, shrink in ((left, Qt.Key.Key_Left), (right, Qt.Key.Key_Right)):
                    handle = self.resizer(name + "PanelResizer")
                    self.assertTrue(QAccessible.queryAccessibleInterface(handle).text(QAccessible.Text.Name))
                    handle.forceActiveFocus(Qt.FocusReason.TabFocusReason)
                    initial = handle.property("value")
                    self.assertEqual(initial, handle.property("maximumValue"))
                    self.key(shrink)
                    self.assertLess(handle.property("value"), initial)
                preferred = handle.property("value")
                self.resize_editor(940)
                self.assertFalse(self.visible(left + "PanelResizer"))
                limited = handle.property("value")
                self.assertLess(limited, preferred)
                self.resize_editor(1600)
                self.assertEqual(handle.property("value"), preferred)
                self.resize_editor(940)
                self.drag(handle, QPoint(8, 0))
                self.resize_editor(1600)
                self.assertEqual(handle.property("value"), limited - 8)

    def test_escape_discards_the_composition_inspector_drag(self) -> None:
        self.open_editor("compositions")
        handle = self.resizer("propertiesPanelResizer")
        initial = handle.property("value")
        changes = QSignalSpy(self.preferences.panelSizesChanged)
        end = self.press(handle) + QPoint(36, 0)
        QTest.mouseMove(self.window, end)
        self.assertEqual(handle.property("value"), initial - 36)
        self.key(Qt.Key.Key_Escape)
        self.release(end)
        self.assertEqual(handle.property("value"), initial)
        self.assertEqual(changes.count(), 0)

    def test_dragging_resizes_the_page_and_saves_once_on_release(self) -> None:
        for name, offset, field in (
            (RIGHT, QPoint(30, 0), "right_panel_width"),
            (BOTTOM, QPoint(0, 20), "bottom_panel_height"),
        ):
            with self.subTest(name):
                handle = self.pin(name)
                page = self.stack()
                before, largest = page.size(), handle.property("value")
                self.assertEqual(largest, handle.property("maximumValue"))
                changes = QSignalSpy(self.preferences.panelSizesChanged)
                end = self.press(handle) + offset
                QTest.mouseMove(self.window, end)
                reduction = offset.x() + offset.y()
                self.assertEqual(handle.property("value"), largest - reduction)
                self.assertEqual(changes.count(), 0)
                self.release(end)
                self.assertEqual(changes.count(), 1)
                self.assertEqual(getattr(self.preferences.data.options, field), largest - reduction)
                after = page.size()
                self.assertEqual((after - before).toTuple(), offset.toTuple())

    def test_drag_stops_at_both_ends_of_the_range(self) -> None:
        for name, step in ((RIGHT, QPoint(500, 0)), (BOTTOM, QPoint(0, 90))):
            with self.subTest(name):
                handle = self.pin(name)
                self.drag(handle, step)
                self.assertEqual(handle.property("value"), handle.property("minimumValue"))
                self.drag(handle, -step)
                self.assertEqual(handle.property("value"), handle.property("maximumValue"))

    def test_lack_of_space_limits_the_panel_without_replacing_the_preference(self) -> None:
        for name, narrow in ((RIGHT, QSize(980, 800)), (BOTTOM, QSize(1280, 560))):
            with self.subTest(name):
                handle = self.pin(name)
                handle.forceActiveFocus(Qt.FocusReason.TabFocusReason)
                self.key(Qt.Key.Key_Up if name == BOTTOM else Qt.Key.Key_Left)
                self.key(Qt.Key.Key_Down if name == BOTTOM else Qt.Key.Key_Right)
                preferred = handle.property("value")
                saved = self.preferences.data
                changes = QSignalSpy(self.preferences.panelSizesChanged)
                self.resize_window(self.window, narrow)
                limited = handle.property("value")
                self.assertLess(limited, preferred)
                self.assertGreaterEqual(limited, handle.property("minimumValue"))
                # Neither a click nor a drag that returns to its origin states a new preference.
                self.drag(handle, QPoint())
                start = self.press(handle)
                QTest.mouseMove(self.window, start + QPoint(6, 6))
                QTest.mouseMove(self.window, start)
                self.release(start)
                self.assertEqual(handle.property("value"), limited)
                self.resize_window(self.window, WIDE)
                self.assertEqual(handle.property("value"), preferred)
                self.assertEqual(changes.count(), 0)
                self.assertEqual(self.preferences.data.options, saved.options)

    def test_escape_cancels_a_drag(self) -> None:
        handle = self.pin(RIGHT)
        size = handle.property("value")
        changes = QSignalSpy(self.preferences.panelSizesChanged)
        end = self.press(handle) + QPoint(40, 0)
        QTest.mouseMove(self.window, end)
        self.assertLess(handle.property("value"), size)
        self.key(Qt.Key.Key_Escape)
        self.assertEqual(handle.property("value"), size)
        QTest.mouseMove(self.window, end + QPoint(10, 0))
        self.release(end)
        self.assertEqual(handle.property("value"), size)
        self.assertEqual(changes.count(), 0)

    def test_keyboard_adjusts_and_reaches_the_limits(self) -> None:
        for name, grow, shrink in (
            (RIGHT, Qt.Key.Key_Left, Qt.Key.Key_Right),
            (BOTTOM, Qt.Key.Key_Up, Qt.Key.Key_Down),
        ):
            with self.subTest(name):
                handle = self.pin(name)
                handle.forceActiveFocus(Qt.FocusReason.TabFocusReason)
                self.assertTrue(handle.property("visualFocus"))
                largest = handle.property("value")
                self.key(shrink)
                smaller = handle.property("value")
                self.assertLess(smaller, largest)
                self.key(grow)
                self.assertEqual(handle.property("value"), largest)
                self.key(Qt.Key.Key_Home)
                self.assertEqual(handle.property("value"), handle.property("minimumValue"))
                self.key(Qt.Key.Key_End)
                self.assertEqual(handle.property("value"), largest)

    def test_assistive_technology_reads_and_adjusts_the_range(self) -> None:
        handle = self.pin(RIGHT)
        control = QAccessible.queryAccessibleInterface(handle)
        self.assertTrue(control.text(QAccessible.Text.Name))
        value = control.valueInterface()
        self.assertEqual(value.currentValue(), handle.property("value"))
        self.assertEqual(value.minimumValue(), handle.property("minimumValue"))
        self.assertEqual(value.maximumValue(), handle.property("maximumValue"))
        before = handle.property("value")
        control.actionInterface().doAction("Decrease")
        self.assertLess(handle.property("value"), before)

    def test_sizes_survive_a_restart(self) -> None:
        expected = {}
        for name, offset in ((RIGHT, QPoint(30, 0)), (BOTTOM, QPoint(0, 20))):
            handle = self.pin(name)
            self.drag(handle, offset)
            expected[name] = handle.property("value")
        database: Path = self.database
        self.close_window_without_confirmation()
        self.create_window(database=database)
        self.resize_window(self.window, WIDE)
        for name, size in expected.items():
            self.assertEqual(self.pin(name).property("value"), size)

    def open_room(self) -> QQuickItem:
        qml(self.resizer("quick_room")).click()
        return self.visible("dock-right")[-1]

    def test_pinning_uses_the_largest_size_that_fits(self) -> None:
        self.resize_window(self.window, QSize(1000, 700))
        qml(self.open_room()).click()
        self.assertTrue(self.session.room.pinned)
        handle = self.resizer(RIGHT)
        self.assertEqual(handle.property("value"), handle.property("maximumValue"))
        self.assertEqual(self.preferences.data.options.right_panel_width, 0)
        limited = handle.property("value")
        self.resize_window(self.window, WIDE)
        self.assertGreater(handle.property("value"), limited)

    def test_pinning_without_space_explains_itself_and_recovers(self) -> None:
        self.resize_window(self.window, QSize(720, 560))
        button = self.open_room()
        button.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.assertIs(self.window.activeFocusItem(), button)
        reason = QAccessible.queryAccessibleInterface(button).text(QAccessible.Text.Description)
        self.assertTrue(reason)
        self.assertTrue(
            any(
                item.isVisible() and item.property("text") == reason
                for item in self.visual_items(self.window.contentItem())
            )
        )
        self.key(Qt.Key.Key_Return)
        self.assertFalse(self.session.room.pinned)
        self.assertTrue(self.window.property("popupBlocking"))
        self.resize_window(self.window, WIDE)
        self.assertFalse(QAccessible.queryAccessibleInterface(button).text(QAccessible.Text.Description))
        qml(button).click()
        self.assertTrue(self.session.room.pinned)

    def test_escape_closes_the_flyout_while_the_reason_is_shown(self) -> None:
        self.resize_window(self.window, QSize(720, 560))
        self.open_room().forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Escape)
        if self.window.property("popupBlocking"):
            self.assertTrue(QSignalSpy(qml(self.window).popupBlockingChanged).wait(1200))
        self.assertIs(self.window.activeFocusItem(), self.resizer("quick_room"))
