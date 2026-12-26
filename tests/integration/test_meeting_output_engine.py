"""Exercise the room protocol over real Qt process pipes without starting a meeting."""

import sys
from dataclasses import replace
from unittest import TestCase

from PySide6.QtGui import QGuiApplication

from solin.core.media.engine import PlaybackEngine
from solin.core.media.protocol import MeetingOutputSettings
from tests.support.qt import owned
from tests.support.signals import wait_until

_SETTINGS = MeetingOutputSettings("stub", "http://127.0.0.1:1/.whip", "fake")
_SIDECAR = """
import sys
from solin.core.media.protocol import VERSION, read_message, write_message
def send(**payload):
    write_message(sys.stdout.buffer, payload)
send(type="hello", version=VERSION, available=True)
while command := read_message(sys.stdin.buffer):
    kind = command["type"]
    if kind == "shutdown":
        break
    if kind == "ping":
        send(type="pong")
    if kind == "scenes":
        send(type="scene_result", serial=command["serial"], error="")
    if kind == "meeting":
        serial = command["serial"]
        if command["operation"] == "stop":
            send(type="meeting_state", serial=serial, state="idle")
            continue
        if command["settings"]["bridge"] == "crash":
            sys.exit(3)
        send(type="meeting_state", serial=serial-1, state="failed")
        for generation in (serial-1, serial):
            send(type="meeting_levels", serial=generation, hall=-42.5, program=-20.0, gain=12.0)
        send(type="meeting_state", serial=serial, state="live")
"""


class MeetingEngineTests(TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self) -> None:
        self.engine = owned(self, PlaybackEngine(launch=(sys.executable, "-c", _SIDECAR)))
        self.addCleanup(self.engine.wait_for_shutdown)
        self.states: list[str] = []
        self.levels: list[tuple[float, float, float]] = []
        self.engine.meetingOutputState.connect(self.states.append)
        self.engine.meetingLevels.connect(lambda *values: self.levels.append(values))

    def wait_for(self, state: str) -> None:
        self.assertTrue(wait_until(self.engine.meetingOutputState, lambda: self.states[-1:] == [state]))

    def test_stop_during_startup_and_late_events_do_not_reach_replacement(self) -> None:
        self.engine.start_meeting_output(_SETTINGS)
        self.engine.stop_meeting_output()
        self.wait_for("idle")
        self.engine.start_meeting_output(_SETTINGS)
        self.wait_for("live")
        self.assertEqual(self.levels, [(-42.5, -20.0, 12.0)])
        self.assertEqual(self.states, ["idle", "live"])

    def test_crash_drops_private_composition_and_room_delivery(self) -> None:
        scenes: list[dict] = []
        self.engine.sceneEvent.connect(scenes.append)
        for serial, fields in enumerate(
            (dict(roomId="private"), dict(roomOutput=True, programId="local")), 1
        ):
            self.engine.command(0, "scenes", serial=serial, **fields)
            self.assertTrue(wait_until(self.engine.sceneEvent, lambda: len(scenes) > 0))
            self.engine.start_meeting_output(replace(_SETTINGS, bridge="crash"))
            self.wait_for("failed")
            self.engine.start_meeting_output(_SETTINGS)
            self.wait_for("live")
            self.assertEqual([msg["type"] for msg in scenes], ["scene_result", "scene_offline"])
            scenes.clear()
