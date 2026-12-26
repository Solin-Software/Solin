"""Exercise real Qt scheduling with simulated desktop and serial operations."""

import unittest
from dataclasses import replace
from threading import Event, get_ident
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QGuiApplication

from solin.features.automations import output
from solin.features.automations.model import ZOOM_EVENTS, Rule
from solin.platform import shortcut_output, usb_relay
from tests.support.qt import owned
from tests.support.signals import wait_until


def relay(event: str, port: str, on: bool = False) -> Rule:
    return Rule(event + port, event, "", True, "usb_relay", on, port)


class Recorder(QObject):
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.operations = []
        self.threads = []

    def record(self, *args) -> str:
        self.threads.append(get_ident())
        self.operations.append(args)
        self.changed.emit()
        return ""


class ActionOutputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.device = owned(self, Recorder())
        self.calls = self.device.operations
        self.switch = self.enterContext(
            patch.object(usb_relay, "switch", side_effect=lambda port, on, _: self.device.record(port, on))
        )
        self.send = self.enterContext(
            patch.object(shortcut_output, "send", side_effect=lambda key, _: self.device.record(key))
        )
        self.scan = self.enterContext(patch.object(usb_relay, "ports", return_value=[]))
        self.out = output.ActionOutput(self.device)
        self.addCleanup(self.out.shutdown)

    def settle(self):
        self.assertTrue(wait_until(self.out.tasks.idle, lambda: not self.out.tasks.running))

    def expect(self, *operations):
        self.assertTrue(wait_until(self.device.changed, lambda: len(self.calls) >= len(operations)))
        self.settle()
        self.assertEqual(self.calls, list(operations))

    def test_idle_only_restores_enabled_relays_in_media_then_video_order(self):
        media = relay("media_ended", "A")
        video = relay("video_ended", "B", True)
        self.out.configure(
            (
                video,
                Rule("key", "media_ended", "F3", True),
                media,
                replace(relay("video_ended", "C"), enabled=False),
            ),
            True,
        )
        self.out.dispatch("media_ended")
        self.assertFalse(self.out.tasks.running)
        self.out.start()
        self.out.start()
        self.expect(("A", False), ("B", True))
        self.out.dispatch("video_ended")
        self.out.freeze(True)
        self.out.close()
        self.out.shutdown()
        self.out.shutdown()
        self.out.dispatch("media_ended")
        self.assertEqual(self.calls, [("A", False), ("B", True)] * 2)
        self.assertNotIn(get_ident(), self.device.threads)

    def test_end_relays_coalesce_but_keep_distinct_events_in_arrival_order(self):
        self.out.start()
        self.out.configure((relay("media_ended", "A"), relay("video_ended", "B")), True)
        self.out.dispatch("video_ended")
        self.out.dispatch("media_ended")
        self.out.dispatch("video_ended")
        self.out.dispatch("unknown")
        self.assertFalse(self.out.tasks.running)
        self.expect(("B", False), ("A", False))

    def test_replacement_cancels_matching_end_and_flushes_other_relays_before_start(self):
        self.out.start()
        self.out.configure(
            (relay("media_started", "A", True), relay("media_ended", "A"), relay("video_ended", "B")),
            True,
        )
        self.out.dispatch("video_ended")
        self.out.dispatch("video_started")
        self.out.dispatch("video_ended")
        self.out.dispatch("media_ended")
        self.out.dispatch("media_started")
        self.expect(("B", False), ("A", True))

    def test_video_restart_after_transient_idle_never_flashes_the_relay(self):
        self.out.start()
        self.out.configure(
            (relay("video_ended", "V"), relay("media_started", "M", True), relay("video_started", "V", True)),
            True,
        )
        for event in ("video_ended", "media_ended", "media_started", "video_started"):
            self.out.dispatch(event)
        self.expect(("M", True), ("V", True))

    def test_recovered_port_clears_row_failure(self):
        self.out.start()
        rule = relay("media_started", "A", True)
        self.out.configure((rule,), True)
        results = []
        self.out.failed.connect(lambda row, error: results.append((row, error)))
        self.switch.side_effect = ["port_missing", ""]
        self.out.dispatch("media_started")
        self.out.dispatch("media_started")
        self.settle()
        self.assertEqual(results, [(rule.id, "port_missing"), (rule.id, "")])

    def test_end_shortcuts_do_not_wait_for_relays_and_errors_do_not_break_order(self):
        self.out.start()
        self.out.configure(
            (
                Rule("a", "media_ended", "Ctrl+,", True),
                Rule("off", "media_ended", "F9", False),
                relay("media_ended", "A"),
                Rule("b", "media_ended", "Alt+F1", True),
            ),
            True,
        )
        failures = []
        self.out.failed.connect(lambda rule, error: failures.append((rule, error)))
        self.send.side_effect = lambda key, _: (
            self.device.record(key) or ("permission" if key == "Ctrl+," else "")
        )
        self.out.dispatch("media_ended")
        self.out.dispatch("media_started")
        self.expect(("Ctrl+,",), ("Alt+F1",))
        self.assertEqual(failures, [("a", "permission")])

    def test_platform_filter_and_global_disable(self):
        rules = tuple(Rule(event, event, f"F{i}", True) for i, event in enumerate(ZOOM_EVENTS, 1))
        self.out.configure((*rules, relay("media_ended", "A")), False)
        self.out.start()
        self.out.dispatch("media_ended")
        self.out.dispatch("media_paused")
        self.assertFalse(self.out.tasks.running)
        self.out.configure(rules, True)
        for platform in ("linux", "darwin", "win32"):
            with patch.object(output, "sys", SimpleNamespace(platform=platform)):
                for event in ZOOM_EVENTS:
                    self.out.dispatch(event)
        self.expect(("F1",), ("F2",), ("F3",))

    def test_discovery_and_tests_share_the_worker_even_when_automations_are_off(self):
        self.assertEqual(self.out.testRelay("", True), 0)
        self.out.start()
        replies = []
        scans = []
        self.out.testFinished.connect(lambda number, error: replies.append((number, error, get_ident())))
        self.out.portsReady.connect(lambda rows, error: scans.append((rows, error)))

        def scan():
            self.device.record("scan")
            return [usb_relay.Port("COM3", "CH340", True)]

        self.scan.side_effect = scan
        self.out.refreshPorts()
        self.out.refreshPorts()
        self.switch.side_effect = lambda port, on, _: self.device.record(port, on) or "port_missing"
        first = self.out.testRelay("COM8", True)
        second = self.out.testShortcut("Ctrl+,")
        third = self.out.testShortcut("Ctrl+A, Ctrl+B")
        self.expect(("scan",), ("COM8", True), ("Ctrl+,",))
        self.assertEqual(scans, [([{"name": "COM3", "description": "CH340", "isLcus": True}], "")])
        self.assertNotIn(get_ident(), self.device.threads)
        self.assertTrue(0 < first < second < third)
        self.assertEqual(
            replies,
            [
                (first, "port_missing", get_ident()),
                (second, "", get_ident()),
                (third, "unsupported", get_ident()),
            ],
        )

    def test_worker_exceptions_complete_requests_and_allow_retry(self):
        self.out.start()
        replies = []
        scans = []
        self.out.testFinished.connect(lambda number, error: replies.append((number, error)))
        self.out.portsReady.connect(lambda rows, error: scans.append((rows, error)))
        self.scan.side_effect = [OSError(), []]
        self.send.side_effect = [OSError(), ""]
        with self.assertLogs("solin.core.tasks", level="WARNING"):
            self.out.refreshPorts()
            first = self.out.testShortcut("F3")
            self.settle()
        self.out.refreshPorts()
        second = self.out.testShortcut("F3")
        self.settle()
        self.assertEqual(scans, [([], "discovery_failed"), ([], "")])
        self.assertEqual(replies, [(first, "send_failed"), (second, "")])

    def block_worker(self):
        entered, release = Event(), Event()
        self.addCleanup(release.set)

        def scan():
            entered.set()
            if not release.wait(5):
                raise TimeoutError
            return []

        self.scan.side_effect = scan
        self.out.refreshPorts()
        self.assertTrue(entered.wait(2))
        return release

    def test_edit_cancels_only_changed_rules_in_flight_and_waiting(self):
        self.out.start()
        release = self.block_worker()
        key = Rule("a", "media_started", "F3", True)
        other = Rule("b", "media_started", "F4", True)
        idle = relay("video_ended", "A")
        self.out.configure((key, other, idle), True)
        self.out.dispatch("media_started")
        self.out.dispatch("video_ended")
        self.out.configure((replace(key, sequence="F5"), other), True)
        self.out.dispatch("media_paused")
        release.set()
        self.expect(("F4",))

    def test_freeze_cancels_queued_work_and_allows_fresh_requests_after_thaw(self):
        self.out.start()
        release = self.block_worker()
        self.out.configure((relay("media_started", "B", True), Rule("a", "media_started", "F3", True)), True)
        self.out.dispatch("media_started")
        replies = []
        self.out.testFinished.connect(lambda number, error: replies.append((number, error)))
        request = self.out.testRelay("A", True)
        self.out.freeze(True)
        self.assertEqual(self.out.testShortcut("F1"), 0)
        self.out.dispatch("media_started")
        self.out.freeze(False)
        release.set()
        self.settle()
        self.assertEqual(self.calls, [])
        self.assertEqual(replies, [(request, "cancelled")])
        self.out.dispatch("media_started")
        self.expect(("B", True), ("F3",))

    def test_close_during_io_discards_late_ui_results_and_finishes_with_idle(self):
        self.out.start()
        release = self.block_worker()
        self.out.configure((relay("media_ended", "A"), Rule("a", "media_started", "F3", True)), True)
        replies = []
        self.out.portsReady.connect(lambda *args: replies.append(args))
        self.out.testFinished.connect(lambda *args: replies.append(args))
        self.out.testRelay("A", True)
        self.out.dispatch("media_started")
        self.out.close()
        self.assertEqual(self.out.testRelay("A", True), 0)
        release.set()
        self.expect(("A", False))
        self.assertEqual(replies, [])
