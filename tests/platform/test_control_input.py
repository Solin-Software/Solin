"""Win32 adapter contracts with simulated OS messages, layouts and joystick readings."""

import ctypes
import unittest
from ctypes import wintypes
from itertools import chain, count, repeat
from unittest.mock import Mock, patch

from PySide6.QtCore import QByteArray, QObject, QTimer
from PySide6.QtGui import QGuiApplication

from solin.platform.windows import gamepad, hotkeys
from tests.support.qt import owned
from tests.support.signals import wait_until


class WindowsInputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def test_mapping_respects_layout_shift_state_without_adding_norepeat(self):
        layout = {"+": 0x1BB, "=": 0xBB, "@": 0x632, "1": 0x131, "&": 0x31, "a": 0x41, "/": -1}
        convert = hotkeys.windows_hotkey_for_sequence
        with patch.object(hotkeys, "_scan_character", side_effect=layout.__getitem__):
            self.assertEqual(convert("F13"), (0, 0x7C))
            self.assertEqual(convert("Shift+Meta+PgDown"), (12, 0x22))
            self.assertEqual(convert("Ctrl++"), (6, 0xBB))
            self.assertEqual(convert("Ctrl+="), (2, 0xBB))
            self.assertEqual(convert("Alt+@"), (3, 0x32))
            self.assertEqual(convert("Ctrl+1"), (6, 0x31))
            self.assertEqual(convert("Ctrl+&"), (2, 0x31))
            self.assertEqual(convert("Ctrl+A"), (2, 0x41))
            for invalid in ("Ctrl+/", "", "F25", "Ctrl+X, Ctrl+C", "gamepad:up"):
                self.assertIsNone(convert(invalid))

    def test_background_registration_survives_repeated_focus_changes(self):
        backend = hotkeys.WindowsHotkeys(lambda _: None, Mock())
        self.addCleanup(backend.clear)
        with patch.object(hotkeys.WindowsHotkeys, "_ids", count(0xBFFF)):
            before = backend.register(2, 0x7C)
            backend.clear()
            after = backend.register(2, 0x7D)
        self.assertIsNotNone(before)
        self.assertIsNotNone(after)
        self.assertNotEqual(before, after)

    def test_only_live_thread_hotkeys_are_consumed(self):
        calls = []
        user = Mock()
        backend = hotkeys.WindowsHotkeys(calls.append, user)
        self.addCleanup(backend.clear)
        old = backend.register(2, 0x7C)
        user.RegisterHotKey.assert_called_once_with(None, old, 0x4002, 0x7C)
        backend.clear()
        user.UnregisterHotKey.assert_called_once_with(None, old)
        current = backend.register(2, 0x7D)
        assert current is not None and old is not None
        for identifier, hwnd in ((old, None), (current, 1), (current, None)):
            msg = wintypes.MSG(hWnd=hwnd, message=0x0312, wParam=identifier)
            backend.nativeEventFilter(QByteArray(b"windows_dispatcher_MSG"), ctypes.addressof(msg))
        self.assertEqual(calls, [current])

    def test_axis_ranges_and_hat_diagonals(self):
        self.assertEqual(
            gamepad.pressed_triggers(0, 0, 500, 0, x_range=(0, 0), y_range=(100, 900), has_pov=False), set()
        )
        self.assertEqual(
            gamepad.pressed_triggers(0x80000001, 0, 65535, 0xFFFF),
            {"gamepad:button:1", "gamepad:button:32", "gamepad:left", "gamepad:down"},
        )
        self.assertEqual(gamepad.pressed_triggers(0, 32767, 32767, 4500), {"gamepad:up", "gamepad:right"})

    def test_connection_and_reconnection_ignore_buttons_already_down(self):
        reader = gamepad._Reader(Mock())
        down = frozenset({"gamepad:button:1"})
        readings = iter([down, down, frozenset(), down, None, down])
        with patch.object(
            reader, "_read", side_effect=lambda device: next(readings) if device == 0 else None
        ):
            self.assertFalse(reader.sample(discover=True))
            self.assertFalse(reader.sample(discover=False))
            self.assertFalse(reader.sample(discover=False))
            self.assertEqual(reader.sample(discover=False), ["gamepad:button:1"])
            self.assertFalse(reader.sample(discover=False))
            self.assertFalse(reader.connected)
            self.assertFalse(reader.sample(discover=True))

    def test_press_reaches_gui_with_its_capture_epoch_and_shutdown_wakes_reader(self):
        owner = owned(self, QObject())
        reader = Mock()
        reader.connected = False
        reader.sample.side_effect = chain([["gamepad:up"]], repeat([]))
        pad = gamepad.Gamepad(owner, reader)
        self.addCleanup(pad.shutdown)
        calls = []
        pad.pressed.connect(lambda epoch, trigger: calls.append((epoch, trigger)))
        QTimer.singleShot(0, owner, lambda: pad.listen(12))
        self.assertTrue(wait_until(pad.pressed, lambda: bool(calls)))
        self.assertEqual(calls, [(12, "gamepad:up")])
        pad.shutdown()
        self.assertFalse(pad.isRunning())
