"""Full operator to local Galene loopback with no microphone or public service."""

import os
import socket
from dataclasses import replace
from unittest import skipUnless
from unittest.mock import patch

from solin.core.hosted_meeting.runtime import MeetingRuntimeConfig
from solin.core.hosted_meeting.service import MeetingState
from solin.core.hub.binaries import Helper, find_helper
from solin.features.room.presenter import Room
from tests.support.qml import require_type
from tests.support.signals import wait_until
from tests.support.window_case import ShellCase


def local_room(**settings) -> MeetingRuntimeConfig:
    return replace(MeetingRuntimeConfig(**settings), bind_host="127.0.0.1")


@skipUnless(
    os.environ.get("SOLIN_TEST_GPU") == "1" and all(find_helper(helper) for helper in Helper),
    "Requires the prepared room and GPU runtimes",
)
class LocalMeetingTests(ShellCase):
    def setUp(self):
        self.enterContext(patch("solin.core.hosted_meeting.service.resolve_hub", return_value=None))
        super().setUp()

    def test_program_reaches_the_room_and_can_restart_without_virtual_camera(self):
        with (
            patch("solin.core.hosted_meeting.service.lan_address", return_value="127.0.0.1"),
            patch("solin.core.hosted_meeting.service.MeetingRuntimeConfig", side_effect=local_room),
        ):
            self.open_section("room")
            session = self.workspace.property("session")
            room = require_type(session.property("room"), Room)
            scenes = session.property("scenes")
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            room.configure(room.property("config") | dict(enabled=True, feed="none", port=port))
            for _ in range(2):
                room.start("")
                try:
                    self.assertTrue(
                        wait_until(
                            room.infoChanged,
                            lambda: (
                                room.property("info")["output"] in {"live", "failed"}
                                or room.property("info")["state"] == MeetingState.FAILED
                            ),
                            timeout_ms=20000,
                        )
                    )
                    self.assertEqual(room.property("info")["output"], "live")
                    self.assertTrue(
                        wait_until(room.levelsChanged, lambda: "program" in room.property("levels"))
                    )
                    self.assertFalse(scenes.property("programEnabled"))
                finally:
                    room.end()
                    self.assertTrue(
                        wait_until(
                            room.infoChanged,
                            lambda: room.property("info")["state"] == MeetingState.IDLE,
                            timeout_ms=15000,
                        )
                    )
