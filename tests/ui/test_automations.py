import sys
from unittest import skipUnless
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QSignalSpy

from solin.features.automations.shortcuts import ShortcutKeys
from tests.support.gamepad import FakeGamepad
from tests.support.qml import QQmlListReference, qml, require_type
from tests.support.window_case import ShellCase


class AutomationsTests(ShellCase):
    def visible_control(self, name: str) -> QQuickItem:
        return next(
            item
            for item in self.visual_items(self.window.contentItem())
            if item.objectName() == name and item.isVisible()
        )

    def add(self, name: str) -> QQuickItem:
        button = self.visible_control(name)
        button.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        return self.key(Qt.Key.Key_Return)

    def select_event_tab(self) -> None:
        tabs = next(
            item
            for item in self.visual_items(self.window.contentItem())
            if item.isVisible() and isinstance(item.property("titles"), list)
        )
        event_tab = require_type(QQmlListReference(tabs, "contentChildren").at(1), QQuickItem)
        event_tab.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)

    def test_search_actions_by_category_without_recording_search_keys(self) -> None:
        automation = qml(self.profiles).session.automation
        automation.setBackground(False)
        self.open_automations()
        qml(self.window).applyLanguage("pt_BR")
        recorder = self.add("addBinding")
        choice = self.visible_control("automationChoice")
        original = choice.property("currentValue")
        for finish in (Qt.Key.Key_Escape, Qt.Key.Key_Return):
            choice.forceActiveFocus(Qt.FocusReason.TabFocusReason)
            self.key(Qt.Key.Key_Down)
            for letter in "CRONOMETRO":
                self.key(Qt.Key(ord(letter)))
            self.assertFalse(recorder.property("listening"))
            self.assertFalse(recorder.property("sequence"))
            self.key(Qt.Key.Key_Down)
            self.key(finish)
            if finish == Qt.Key.Key_Escape:
                self.assertEqual(choice.property("currentValue"), original)
                self.assertTrue(recorder.isVisible())
        self.assertEqual(choice.property("currentValue"), "timer.stop")
        self.assertTrue(recorder.property("listening"))
        selected = choice.property("displayText")
        self.key(Qt.Key.Key_F8)
        self.key(Qt.Key.Key_Return)
        self.assertEqual(automation.bindings[-1]["action"], "timer.stop")
        self.assertEqual(automation.bindings[-1]["sequence"], "F8")
        self.assertTrue(any(item.property("text") == selected for item in self.visual_items(self.workspace)))

    def test_search_events_then_record_the_outgoing_shortcut(self) -> None:
        automation = qml(self.profiles).session.automation
        self.open_automations()
        self.select_event_tab()
        recorder = self.add("addRule")
        choice = self.visible_control("automationChoice")
        self.assertEqual(
            {qml(choice).valueAt(i) for i in range(choice.property("count"))}, set(automation.events)
        )
        choice.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        for key in (Qt.Key.Key_V, Qt.Key.Key_I, Qt.Key.Key_D, Qt.Key.Key_Return):
            self.key(key)
        self.assertEqual(choice.property("currentValue"), "video_started")
        self.assertTrue(recorder.property("listening"))
        self.key(Qt.Key.Key_K, Qt.KeyboardModifier.ControlModifier)
        self.key(Qt.Key.Key_Return)
        self.assertEqual(automation.rules[-1]["event"], "video_started")
        self.assertEqual(automation.rules[-1]["sequence"], "Ctrl+K")

    def test_incomplete_shortcut_keeps_listening_and_offers_help_until_retry(self) -> None:
        automation = qml(self.profiles).session.automation
        automation.setBackground(False)
        self.open_automations()
        recorder = self.add("addBinding")
        try:
            self.assertFalse(recorder.property("captureHelp"))
            # A global shortcut may leave only the modifier events for Qt.
            self.key(Qt.Key.Key_Alt)
            self.assertTrue(recorder.property("listening"))
            self.assertFalse(recorder.property("sequence"))
            self.assertTrue(recorder.property("captureHelp"))
            self.key(Qt.Key.Key_F8)
            self.assertEqual(recorder.property("sequence"), "F8")
            self.assertFalse(recorder.property("captureHelp"))
        finally:
            self.key(Qt.Key.Key_Escape)

    def test_capture_more_than_one_shortcut_per_action(self) -> None:
        automation = qml(self.profiles).session.automation
        automation.setBackground(False)
        self.enterContext(patch("solin.features.automations.input.create_gamepad", return_value=None))
        self.open_automations()
        self.assertTrue(self.window.property("canGoBack"))
        for key in (Qt.Key.Key_F8, Qt.Key.Key_F9):
            recorder = self.add("addBinding")
            self.assertTrue(recorder.property("listening"))
            self.key(key)
            self.key(Qt.Key.Key_Return)
            if recorder.isVisible():
                self.assertTrue(QSignalSpy(recorder.visibleChanged).wait(1500))
        self.assertEqual([row["sequence"] for row in automation.bindings], ["F8", "F9"])
        self.assertEqual(len({row["action"] for row in automation.bindings}), 1)

    @skipUnless(sys.platform == "win32", "Controller adapter is Windows-only")
    def test_controller_press_is_recorded_without_running_the_bound_action(self):
        automation = qml(self.profiles).session.automation
        pad = FakeGamepad(automation.controls)
        self.enterContext(patch("solin.features.automations.input.create_gamepad", return_value=pad))
        automation.setBackground(False)
        self.assertTrue(automation.saveBinding("", "media.mute", "gamepad:up", True))
        triggered = QSignalSpy(automation.controls.triggered)
        self.open_automations()
        recorder = self.add("addBinding")
        self.assertIsNotNone(pad.epoch)
        pad.pressed.emit(pad.epoch, "gamepad:up")
        self.assertTrue(recorder.property("listening"))
        pad.pressed.emit(pad.epoch, "gamepad:down")
        self.assertEqual(recorder.property("sequence"), "gamepad:down")
        self.assertFalse(recorder.property("listening"))
        self.key(Qt.Key.Key_Return)
        self.assertEqual(automation.bindings[-1]["sequence"], "gamepad:down")
        self.assertEqual(triggered.count(), 0)

    def test_event_shortcut_captures_immediately_and_retries_duplicates(self) -> None:
        rules = qml(self.profiles).session.automation
        chord = "Ctrl+Alt+K"
        self.assertTrue(rules.saveRule("", "media_started", "shortcut", chord, False, "", True))
        original = rules.rules
        self.addCleanup(rules.remove, False, original[-1]["id"])
        self.open_automations()
        self.select_event_tab()
        recorder = self.add("addRule")
        try:
            self.assertFalse(self.window.property("canGoBack"))
            # Even the first key during the opening transition belongs to the recorder.
            self.key(Qt.Key.Key_K, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier)
            self.assertEqual(recorder.property("sequence"), chord)
            self.assertTrue(recorder.property("listening"))
            if self.app.platformName() == "cocoa":
                self.key(Qt.Key.Key_BracketLeft, Qt.KeyboardModifier.ControlModifier)
                self.assertEqual(recorder.property("sequence"), "Ctrl+[")
                self.assertTrue(recorder.hasActiveFocus())
                qml(recorder).begin()
            self.key(Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
            self.assertEqual(recorder.property("sequence"), "Ctrl+F")
            self.assertFalse(recorder.property("listening"))
            self.key(Qt.Key.Key_F9)
            self.assertEqual(recorder.property("sequence"), "Ctrl+F")
        finally:
            self.key(Qt.Key.Key_Escape)
            if recorder.isVisible():
                self.assertTrue(QSignalSpy(recorder.visibleChanged).wait(1500))
        self.assertEqual(rules.rules, original)

    def test_keyboard_mapping_protects_typing_and_existing_assignments(self) -> None:
        keys = require_type(self.window.property("shortcutKeys"), ShortcutKeys)
        store = qml(self.profiles).session.automation
        store.setBackground(False)
        chord = keys.encode(Qt.Key.Key_K.value, Qt.KeyboardModifier.ControlModifier.value)
        for invalid in ("Tab", "Ctrl+F", "Alt+Left"):
            self.assertFalse(store.saveBinding("", "media.mute", invalid, True))
        key = store.saveBinding("", "media.mute", chord, True)
        self.assertTrue(key)
        self.assertFalse(store.saveBinding("", "media.next", chord, True))
        self.assertTrue(store.remove(True, key))
        self.assertTrue(store.saveBinding("", "media.next", chord, True))
