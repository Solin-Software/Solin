"""Editing and validating profile mappings without sending real input."""

import unittest
from typing import cast

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QSignalSpy

from solin.features.automations.actions import valid_action
from solin.features.automations.editor import AutomationEditor
from solin.features.automations.input import ControlInput
from solin.features.automations.model import Automation, Binding, Rule
from solin.features.automations.output import ActionOutput
from solin.features.automations.targets import ControlTargets
from solin.features.profiles.model import ProfileData
from solin.features.profiles.preferences import Preferences
from tests.support.qt import owned


class Targets(QObject):
    changed = Signal()
    available = staticmethod(valid_action)


class AutomationEditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        root = owned(self, QObject())
        self.settings = Preferences(ProfileData(), root)
        controls = ControlInput(root)
        self.addCleanup(controls.shutdown)
        self.output = ActionOutput(root)
        self.addCleanup(self.output.shutdown)
        self.editor = AutomationEditor(
            root,
            preferences=self.settings,
            controls=controls,
            output=self.output,
            targets=cast(ControlTargets, Targets(root)),
        )

    def test_edit_preserves_order_and_identity_until_last_removal(self):
        first = self.editor.saveRule("", "media_paused", "shortcut", "Ctrl+Alt+J", False, "", False)
        second = self.editor.saveRule("", "media_started", "usb_relay", "", True, "", True)
        self.assertTrue(first and second)
        chord = "Ctrl+Alt+K"
        self.assertEqual(
            self.editor.saveRule(first, "media_started", "shortcut", chord, False, "", True), first
        )
        snapshot = self.settings.data.automation
        self.assertEqual([r.id for r in snapshot.rules], [first, second])
        self.assertFalse(self.editor.saveRule("", "media_started", "usb_relay", "", False, "", True))
        self.assertTrue(self.editor.setRowEnabled(False, first, False))
        self.assertFalse(self.editor.saveRule("", "media_started", "shortcut", chord, False, "", True))
        self.assertTrue(self.editor.remove(False, second))
        self.assertTrue(self.editor.remove(False, first))
        self.assertFalse(self.settings.data.automation.rules)
        self.assertTrue(snapshot.rules[0].enabled)

    def test_invalid_edits_frozen_profiles_and_missing_rows_do_not_publish(self):
        changes = QSignalSpy(self.settings.automationChanged)
        for chord in ("", "\n", "Ctrl+", "Ctrl+Shift", "Ctrl+X, Ctrl+C", "invalid"):
            self.assertFalse(self.editor.saveRule("", "media_started", "shortcut", chord, False, "", True))
        self.assertFalse(self.editor.saveRule("", "unknown", "shortcut", "F8", False, "", True))
        self.assertFalse(self.editor.saveRule("missing", "video_started", "shortcut", "F8", False, "", True))
        self.assertFalse(self.editor.remove(True, "absent"))
        self.settings.frozen = True
        self.editor.setEnabled(True)
        self.assertFalse(self.editor.saveBinding("", "media.toggle", "F8", True))
        self.assertEqual(changes.count(), 0)

    def test_feedback_loop_blocked_in_either_direction_including_reactivation(self):
        chord = "Ctrl+Alt+K"
        first = self.editor.saveBinding("", "media.toggle", chord, True)
        self.assertFalse(self.editor.saveRule("", "video_started", "shortcut", chord, False, "", True))
        self.assertTrue(self.editor.setRowEnabled(True, first, False))
        second = self.editor.saveRule("", "video_started", "shortcut", chord, False, "", True)
        self.assertTrue(second)
        self.assertFalse(self.editor.setRowEnabled(True, first, True))
        self.assertTrue(self.editor.setRowEnabled(False, second, False))
        self.assertTrue(self.editor.setRowEnabled(True, first, True))
        self.assertFalse(self.editor.setRowEnabled(False, second, True))

    def test_imported_feedback_loop_is_inert_and_repairable(self):
        binding = Binding("in", "media.toggle", "F8")
        conflict = Rule("out", "video_started", "F8", True)
        other = Rule("ok", "video_started", "F9", True)
        self.settings.set_automation(Automation((binding,), (conflict, other), enabled=True))
        self.assertEqual(self.settings.data.automation.executable_rules, (other,))
        self.assertEqual(cast(list, self.editor.rules)[0]["status"], "loop")
        self.assertTrue(self.editor.remove(True, binding.id))
        self.assertEqual(self.settings.data.automation.executable_rules, (conflict, other))
        self.output.failed.emit(other.id, "send_failed")
        self.assertEqual(cast(list, self.editor.rules)[1]["status"], "send_failed")
        self.output.failed.emit(other.id, "")
        self.assertFalse(cast(list, self.editor.rules)[1]["status"])
