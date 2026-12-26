import unittest

from PySide6.QtCore import Qt

from solin.features.automations.shortcuts import (
    ShortcutKeys,
    canonical_control_trigger,
    canonical_keyboard_shortcut,
    parse_chord,
    parse_gamepad_trigger,
)
from tests.support.qt import owned


class TriggerTests(unittest.TestCase):
    def test_one_portable_chord_round_trips_through_the_recorder(self):
        keys = owned(self, ShortcutKeys())
        for text in ("Ctrl+,", "Ctrl++", "Meta+Shift+PgDown", "F24", "K", "Ctrl+Space"):
            with self.subTest(text=text):
                key = parse_chord(text)
                assert key is not None
                self.assertEqual(keys.encode(key.key().value, key.keyboardModifiers().value), text)
        self.assertEqual(canonical_keyboard_shortcut("ctrl+f13"), "Ctrl+F13")
        self.assertIsNone(parse_chord("ctrl+f13"))
        self.assertFalse(keys.encode(Qt.Key.Key_Alt.value, Qt.KeyboardModifier.AltModifier.value))
        self.assertEqual(keys.encode(Qt.Key.Key_1.value, Qt.KeyboardModifier.KeypadModifier.value), "1")
        for invalid in ("", "Ctrl+", "Ctrl+Shift", "bad", "Ctrl+X, Ctrl+C", "gamepad:up"):
            self.assertIsNone(parse_chord(invalid))
            self.assertFalse(canonical_keyboard_shortcut(invalid))

    def test_gamepad_normalization_is_bounded_and_disjoint_from_keyboard(self):
        self.assertEqual(parse_gamepad_trigger("gamepad:up"), ("up", 0))
        self.assertEqual(parse_gamepad_trigger("gamepad:button:32"), ("button", 32))
        self.assertEqual(canonical_control_trigger("gamepad:button:001"), "gamepad:button:1")
        self.assertEqual(canonical_control_trigger("ctrl+k"), "Ctrl+K")
        for value in ("", "0", "33", "²", "１", "-1", "+1", "1:2", "9" * 5000):
            self.assertFalse(canonical_control_trigger(f"gamepad:button:{value}"))
        self.assertIsNone(parse_gamepad_trigger(None))
        self.assertIsNone(parse_gamepad_trigger("gamepad:north"))
