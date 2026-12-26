"""Exercise window-scoped dispatch without registering keys or reading real devices."""

import unittest
from collections.abc import Callable
from itertools import count
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication, QKeySequence, QShortcut
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtTest import QSignalSpy, QTest

from solin.features.automations import input as controls
from solin.features.automations.model import Binding
from tests.support.gamepad import FakeGamepad
from tests.support.qt import dispose, owned


class Hotkeys:
    def __init__(self):
        self.ids = count(1)
        self.active = {}
        self.trigger: Callable[[int], None]

    def create(self, callback):
        self.trigger = callback
        return self

    def register(self, flags, vk):
        if vk == 0x7D:
            return None
        identifier = next(self.ids)
        self.active[identifier] = (flags, vk)
        return identifier

    def clear(self):
        self.active.clear()


class ControlInputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.hotkeys = Hotkeys()
        self.pad = owned(self, FakeGamepad())
        self.enterContext(patch.object(controls, "create_hotkeys", self.hotkeys.create))
        self.factory = self.enterContext(patch.object(controls, "create_gamepad", return_value=self.pad))
        self.window = owned(self, QQuickWindow())
        self.unavailable = set()
        self.control = owned(
            self, controls.ControlInput(self.pad, available=lambda a: a not in self.unavailable)
        )
        self.addCleanup(self.control.shutdown)
        self.calls = []
        self.control.triggered.connect(self.calls.append)
        self.control.attach(self.window)

    def activate(self, window):
        window.show()
        window.requestActivate()
        self.assertTrue(QTest.qWaitForWindowActive(window))

    def test_local_keys_yield_to_page_editor_popups_and_other_windows(self):
        self.activate(self.window)
        self.control.configure((Binding("a", "media.next", "K"),), False)
        self.assertEqual(self.control.status("a"), "focused")
        QTest.keyClick(self.window, Qt.Key.Key_K)
        self.control.setGuard(False, ["K"])
        page = QShortcut(QKeySequence("K"), self.window)
        handled = QSignalSpy(page.activated)
        QTest.keyClick(self.window, Qt.Key.Key_K)
        self.assertEqual(handled.count(), 1)
        page.setEnabled(False)
        self.control.setGuard(True, [])
        QTest.keyClick(self.window, Qt.Key.Key_K)
        self.control.setGuard(False, [])
        field = QQuickItem(self.window.contentItem())
        field.setFlag(QQuickItem.Flag.ItemAcceptsInputMethod)
        field.forceActiveFocus()
        QTest.keyClick(self.window, Qt.Key.Key_K)
        self.assertEqual(self.calls, ["media.next"])
        surface = QQuickItem(self.window.contentItem())
        surface.forceActiveFocus()
        QTest.keyClick(self.window, Qt.Key.Key_K)
        other = owned(self, QQuickWindow())
        self.activate(other)
        QTest.keyClick(other, Qt.Key.Key_K)
        self.assertEqual(self.calls, ["media.next", "media.next"])
        self.control.attach(other)
        QTest.keyClick(other, Qt.Key.Key_K)
        self.assertEqual(len(self.calls), 3)

    def test_reservations_protect_commands_but_do_not_restrict_outgoing_chords(self):
        reserved = ("Esc", "Ctrl+F", "F2", "F5", "Ctrl+F5", "Ctrl+R", "Tab", "Shift+Tab", "Alt+Left")
        self.control.configure(tuple(Binding(key, "media.stop", key) for key in reserved), True)
        self.assertFalse(self.hotkeys.active)
        for key in reserved:
            self.assertEqual(self.control.status(key), "invalid")
        self.assertFalse(self.control.keys.assignable("K"))
        self.assertTrue(self.control.keys.controlAssignable("K"))

    def test_global_conflict_falls_back_and_retired_messages_are_ignored(self):
        self.activate(self.window)
        rows = (
            Binding("a", "media.next", "F13"),
            Binding("b", "media.stop", "F14"),
            Binding("off", "media.toggle", "F15", False),
        )
        changes = QSignalSpy(self.control.statusChanged)
        self.control.configure(rows, True)
        self.assertEqual(self.control.status("a"), "background")
        self.assertEqual(self.control.status("b"), "conflict")
        self.assertFalse(self.control.status("off"))
        (old,) = self.hotkeys.active
        self.hotkeys.trigger(old)
        QTest.keyClick(self.window, Qt.Key.Key_F14)
        self.control.setGuard(True, [])
        self.assertFalse(self.hotkeys.active)
        self.control.setGuard(False, [])
        self.hotkeys.trigger(old)
        self.assertEqual(changes.count(), 1)
        self.control.freeze(True)
        self.assertFalse(self.hotkeys.active)
        QTest.keyClick(self.window, Qt.Key.Key_F14)
        self.control.freeze(False)
        (current,) = self.hotkeys.active
        self.control.shutdown()
        self.hotkeys.trigger(current)
        self.control.configure(rows, True)
        self.assertFalse(self.hotkeys.active)
        self.assertEqual(self.calls, ["media.next", "media.stop"])

    def test_unmodified_key_only_registers_globally_by_request_and_yields_to_text_input(self):
        self.activate(self.window)
        rows = (Binding("key", "media.toggle", "K"),)
        with patch.object(controls, "windows_hotkey_for_sequence", return_value=(0, 0x4B)):
            self.control.configure(rows, False)
            self.assertFalse(self.hotkeys.active)
            self.control.configure(rows, True)
            self.assertEqual(list(self.hotkeys.active.values()), [(0, 0x4B)])
            field = QQuickItem(self.window.contentItem())
            field.setFlag(QQuickItem.Flag.ItemAcceptsInputMethod)
            field.forceActiveFocus()
            self.assertFalse(self.hotkeys.active)
            surface = QQuickItem(self.window.contentItem())
            surface.forceActiveFocus()
            self.assertTrue(self.hotkeys.active)
            self.control.configure(rows, False)
            self.assertFalse(self.hotkeys.active)
            QTest.keyClick(self.window, Qt.Key.Key_K)
            self.assertEqual(self.calls, ["media.toggle"])

    def test_native_aliases_and_dormant_targets_do_not_steal_keys(self):
        rows = (Binding("a", "media.next", "Ctrl++"), Binding("b", "media.stop", "Ctrl+Shift++"))
        with patch.object(controls, "windows_hotkey_for_sequence", return_value=(6, 0xBB)):
            self.control.configure(rows, True)
            self.assertEqual(self.control.status("b"), "duplicate")
            self.unavailable.add("media.next")
            self.control.configure(rows, True)
            self.assertEqual(self.control.status("a"), "unavailable")
            self.assertEqual(self.control.status("b"), "background")
            self.control.setGuard(False, ["Ctrl++"])
            self.assertFalse(self.hotkeys.active)

    def test_capture_has_priority_and_old_samples_cannot_cross_modes(self):
        self.factory.assert_not_called()
        captured = []
        self.control.gamepadCaptured.connect(captured.append)
        self.control.setGuard(True, [])
        self.control.setRecording(True)
        self.assertIsNotNone(self.pad.epoch)
        self.pad.pressed.emit(self.pad.epoch, "gamepad:button:1")
        self.control.setRecording(False)
        self.assertIsNone(self.pad.epoch)
        self.control.setGuard(False, [])
        self.control.configure((Binding("pad", "media.next", "gamepad:up"),), False)
        self.assertEqual(self.control.status("pad"), "controller")
        previous = self.pad.epoch
        self.pad.pressed.emit(previous, "gamepad:up")
        self.control.setRecording(True)
        self.pad.pressed.emit(previous, "gamepad:up")
        self.pad.pressed.emit(self.pad.epoch, "gamepad:up")
        self.control.freeze(True)
        self.assertIsNone(self.pad.epoch)
        self.assertEqual(captured, ["gamepad:button:1", "gamepad:up"])
        self.assertEqual(self.calls, ["media.next"])

    def test_page_shortcuts_do_not_restart_an_unrelated_pad(self):
        self.control.configure((Binding("pad", "media.next", "gamepad:up"),), False)
        epoch = self.pad.epoch
        self.control.setGuard(False, ["F3"])
        self.pad.pressed.emit(epoch, "gamepad:up")
        self.assertEqual(self.calls, ["media.next"])
        self.control.configure((), False)
        self.assertIsNone(self.pad.epoch)

    def test_missing_backends_leave_keyboard_local_and_pad_unavailable(self):
        self.factory.return_value = None
        with patch.object(controls, "create_hotkeys", return_value=None):
            self.control.configure(
                (Binding("pad", "media.next", "gamepad:up"), Binding("key", "media.stop", "F13")), True
            )
        self.assertEqual(self.control.status("pad"), "unavailable")
        self.assertEqual(self.control.status("key"), "focused")

    def test_destroyed_window_releases_registrations(self):
        replacement = QQuickWindow()
        self.control.attach(replacement)
        self.control.configure((Binding("a", "media.next", "F13"),), True)
        self.assertTrue(self.hotkeys.active)
        dispose(replacement)
        self.assertFalse(self.hotkeys.active)
