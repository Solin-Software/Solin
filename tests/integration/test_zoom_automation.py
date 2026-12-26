"""Exercise a profile without QML, native input or a live meeting."""

import json
from typing import cast
from unittest import TestCase
from unittest.mock import patch

from PySide6.QtCore import Property, QObject, QProcess, Signal
from PySide6.QtGui import QGuiApplication

from solin.features.automations.events import AutomationEvents
from solin.features.automations.model import Rule
from solin.features.background_songs.service import BackgroundSongs
from solin.features.meetings.weeks import MeetingWeeks
from solin.features.monitors.presenter import Monitors
from solin.features.playback.audio import PlaybackAudio
from solin.features.playback.service import PlaybackService
from solin.features.profiles.model import ProfileData
from solin.features.profiles.preferences import Preferences
from solin.features.timer.clock_output import ClockOutput
from solin.features.timer.hand_alert import TimerHandAlert
from solin.features.timer.service import Timers
from solin.features.zoom.presenter import ZoomAutomation
from solin.features.zoom.protocol import PROTOCOL_VERSION
from solin.features.zoom.service import ZoomService
from solin.features.zoom.state import SequenceResult
from tests.support.playback import simulate_playback
from tests.support.qt import owned


class Songs(QObject):
    enabledChanged = Signal()
    scheduledStopStarted = Signal(str)

    def __init__(self, parent: QObject):
        super().__init__(parent)
        self.active = True
        self.loading_or_playing = False
        self.commands: list[str] = []

    @Property(bool, notify=enabledChanged)
    def enabled(self) -> bool:
        return self.active

    @Property(bool)
    def requested(self) -> bool:
        return self.loading_or_playing

    def execute(self, key: str) -> bool:
        self.commands.append(key)
        return True


class ZoomAutomationTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.owner = owned(self, QObject())
        self.settings = Preferences(ProfileData(), self.owner)
        self.audio = PlaybackAudio(self.owner)
        timers = Timers("profile", self.settings, MeetingWeeks(self.owner), self.fail, self.owner)
        self.addCleanup(timers.shutdown)
        self.clock = ClockOutput(timers, Monitors(self.settings, self.owner), self.settings, self.owner)
        self.addCleanup(self.clock.close)
        self.clock.set_remote_hand_available(True)
        self.songs = Songs(self.owner)
        self.zoom = ZoomAutomation(
            self.settings,
            self.audio,
            self.clock,
            self.owner,
            songs=cast(BackgroundSongs, self.songs),
        )
        service = self.zoom.findChild(ZoomService)
        assert service is not None
        self.service = service
        self.messages = []
        self.process = QProcess(self.owner)
        self.enterContext(patch.object(self.process, "write", self.send))
        self.enterContext(patch.object(ZoomService, "_launch", self.launch))
        self.addCleanup(self.zoom.shutdown)

    def start_events(self):
        simulate_playback(self)
        player = PlaybackService(self.settings, self.owner)
        self.addCleanup(player.wait_for_shutdown)
        self.events = AutomationEvents(self.owner, player=player, zoom=self.zoom)
        self.addCleanup(self.events.shutdown)
        self.received: list[str] = []
        self.events.event.connect(self.received.append)
        self.events.start()

    def launch(self):
        self.service._process = self.process
        self.service._receive({"ready": PROTOCOL_VERSION})

    def send(self, payload):
        self.messages.append(json.loads(payload))
        return len(payload)

    def reply(self, **fields):
        self.service._receive({"id": self.messages[-1]["id"], **fields})

    def complete(self, sequence: str, **changes):
        result = {"sequence": sequence, "failed_steps": [], "cancelled": False}
        self.reply(result=result | changes)

    def test_link_is_opt_in_and_follows_song_availability_without_losing_the_preference(self):
        self.zoom.start()
        self.reply(connected=True)
        self.assertFalse(self.zoom.property("backgroundSongLink"))
        self.songs.scheduledStopStarted.emit("unlinked")
        self.assertEqual(len(self.messages), 1)
        self.assertTrue(self.zoom.execute("zoom.beforeAfter"))
        self.zoom.setBackgroundSongLink(True)
        self.complete("post_meeting")
        self.assertFalse(self.songs.commands)
        self.songs.active = False
        self.songs.enabledChanged.emit()
        self.assertFalse(self.zoom.property("backgroundSongAvailable"))
        self.assertFalse(self.zoom.property("backgroundSongLink"))
        self.zoom.setBackgroundSongLink(False)
        self.assertTrue(self.zoom.execute("zoom.start"))
        self.complete("pre_meeting")
        self.assertFalse(self.songs.commands)
        self.songs.active = True
        self.songs.enabledChanged.emit()
        self.assertTrue(self.zoom.property("backgroundSongLink"))

    def test_split_commands_follow_enabled_phases_and_preserve_in_flight_intent(self):
        self.start_events()
        self.zoom.start()
        self.reply(connected=True)
        self.zoom.setBackgroundSongLink(True)
        before = Rule("b", "zoom_before_meeting", "Ctrl+1", True)
        after = Rule("a", "zoom_after_meeting", "", True, "usb_relay", True)
        disabled = Rule("d", "zoom_after_meeting", "Ctrl+2", False)
        start = Rule("s", "zoom_meeting_started", "Ctrl+3", True)
        self.events.configure((after,), False)
        self.assertFalse(self.zoom.execute("zoom.after"))
        self.events.configure((start, disabled), True)
        self.assertTrue(self.zoom.execute("zoom.beforeAfter"))
        self.complete("post_meeting")
        self.events.configure((before,), True)
        self.assertFalse(self.zoom.execute("zoom.beforeAfter"))
        self.assertTrue(self.zoom.execute("zoom.before"))
        self.service.operation_finished.emit(SequenceResult("pre_meeting"))
        self.complete("post_meeting")
        self.assertTrue(self.zoom.execute("zoom.start"))
        self.complete("pre_meeting")
        self.events.configure((after,), True)
        self.assertTrue(self.zoom.execute("zoom.after"))
        self.events.configure((), True)
        self.complete("post_meeting")
        self.service.operation_finished.emit(SequenceResult("post_meeting"))
        self.assertEqual(self.received, [before.event, before.event, start.event, after.event])
        self.assertEqual(
            self.songs.commands,
            ["background.start", "background.start", "background.stop", "background.start"],
        )
        self.assertFalse(self.zoom.execute("zoom.before"))

    def test_partial_failure_and_cancellation_never_dispatch(self):
        self.start_events()
        self.zoom.start()
        self.reply(connected=True)
        self.assertTrue(self.zoom.execute("zoom.start"))
        self.complete("pre_meeting", failed_steps=[{"step": "mute_all", "code": "not_host"}])
        self.assertTrue(self.zoom.execute("zoom.beforeAfter"))
        self.assertTrue(self.zoom.execute("zoom.cancel"))
        self.service.operation_finished.emit(SequenceResult("post_meeting"))
        self.assertFalse(self.received)

    def test_success_after_freeze_or_retirement_does_not_dispatch(self):
        self.start_events()
        self.zoom.start()
        self.reply(connected=True)
        self.assertTrue(self.zoom.execute("zoom.beforeAfter"))
        self.events.freeze(True)
        self.complete("post_meeting")
        self.events.freeze(False)
        self.assertTrue(self.zoom.execute("zoom.start"))
        self.events.shutdown()
        self.complete("pre_meeting")
        self.assertFalse(self.received)

    def test_manual_meeting_start_stops_music_on_admission_only(self):
        self.zoom.start()
        self.zoom.setBackgroundSongLink(True)
        self.assertFalse(self.zoom.execute("zoom.start"))
        self.assertFalse(self.songs.commands)
        self.reply(connected=True)
        self.assertTrue(self.zoom.execute("zoom.start"))
        self.assertEqual(self.songs.commands, ["background.stop"])
        self.assertFalse(self.zoom.execute("zoom.start"))
        self.complete("pre_meeting")
        self.assertEqual(self.songs.commands, ["background.stop"])

    def test_fade_starts_zoom_once_and_never_restarts_the_fade_or_replays_missed_slots(self):
        self.start_events()
        self.zoom.start()
        self.zoom.setBackgroundSongLink(True)
        stop = self.songs.scheduledStopStarted
        stop.emit("disconnected")
        self.reply(connected=True)
        self.zoom.freeze(True)
        stop.emit("frozen")
        self.zoom.freeze(False)
        stop.emit("accepted")
        self.assertEqual(self.messages[-1]["command"], "pre_meeting")
        stop.emit("busy")
        self.complete("pre_meeting")
        self.assertEqual(self.received, ["zoom_meeting_started"])
        for slot in ("accepted", "disconnected", "frozen", "busy"):
            stop.emit(slot)
        self.assertEqual(len(self.messages), 2)
        self.assertFalse(self.songs.commands)
        stop.emit("next")
        self.assertEqual(len(self.messages), 3)
        self.zoom.close()
        stop.emit("retired")
        self.assertEqual(len(self.messages), 3)

    def test_song_start_requires_matching_success_and_no_existing_playback_request(self):
        self.zoom.start()
        self.reply(connected=True)
        self.zoom.setBackgroundSongLink(True)
        self.assertTrue(self.zoom.execute("zoom.beforeAfter"))
        self.service.operation_finished.emit(SequenceResult("pre_meeting"))
        self.assertFalse(self.songs.commands)
        self.complete("post_meeting")
        self.service.operation_finished.emit(SequenceResult("post_meeting"))
        self.assertEqual(self.songs.commands, ["background.start"])
        self.songs.loading_or_playing = True
        self.assertTrue(self.zoom.execute("zoom.beforeAfter"))
        self.complete("post_meeting")
        self.assertEqual(self.songs.commands, ["background.start"])

    def test_failed_cancelled_or_invalidated_requests_do_not_start_songs(self):
        self.zoom.start()
        self.reply(connected=True)
        self.zoom.setBackgroundSongLink(True)
        self.assertTrue(self.zoom.execute("zoom.beforeAfter"))
        self.complete("post_meeting", failed_steps=[{"step": "leave_audio", "code": "timeout"}])
        self.assertTrue(self.zoom.execute("zoom.beforeAfter"))
        self.zoom.setBackgroundSongLink(False)
        self.zoom.setBackgroundSongLink(True)
        self.complete("post_meeting")
        self.assertTrue(self.zoom.execute("zoom.beforeAfter"))
        self.zoom.freeze(True)
        self.zoom.freeze(False)
        self.complete("post_meeting")
        self.assertTrue(self.zoom.execute("zoom.beforeAfter"))
        self.assertTrue(self.zoom.execute("zoom.cancel"))
        self.service.operation_finished.emit(SequenceResult("post_meeting"))
        self.assertFalse(self.songs.commands)

    def test_synchronous_worker_failure_does_not_stop_music_or_dispatch(self):
        self.start_events()
        self.zoom.start()
        self.reply(connected=True)
        self.zoom.setBackgroundSongLink(True)
        with patch.object(self.process, "write", return_value=-1):
            self.zoom.execute("zoom.start")
        self.assertFalse(self.zoom.property("connected"))
        self.assertFalse(self.songs.commands)
        self.assertFalse(self.received)

    def test_worker_recovery_returns_to_waiting_without_a_meeting(self):
        self.zoom.start()
        self.service._timed_out()
        self.assertTrue(self.zoom.property("issue"))
        self.process = QProcess(self.owner)
        self.enterContext(patch.object(self.process, "write", self.send))
        self.service.refresh()
        self.reply(connected=False)
        self.assertFalse(self.zoom.property("issue"))
        self.assertFalse(self.zoom.property("connected"))
        self.assertFalse(self.zoom.execute("zoom.start"))

    def test_only_opted_in_audio_drives_microphone_even_without_panel(self):
        self.zoom.start()
        self.reply(connected=True)
        self.audio.update("playing", True)
        self.assertFalse(self.audio.monitored)
        self.assertEqual(len(self.messages), 1)
        self.zoom.setMuteDuringPlayback(True)
        self.assertTrue(self.audio.monitored)
        self.assertTrue(self.messages[-1]["muted"])
        self.reply(owner=[123, 456])
        self.audio.update("playing", True, silent=True)
        self.assertFalse(self.messages[-1]["muted"])
        self.assertEqual(self.messages[-1]["owner"], [123, 456])
        self.reply(owner=None)
        self.zoom.setEnabled(False)
        self.assertFalse(self.audio.monitored)
        self.audio.update("playing", True, silent=False)
        self.assertFalse(self.zoom.execute("zoom.start"))
        self.assertEqual(len(self.messages), 3)

    def send_hands(self, status: str = "ready"):
        self.reply(
            snapshot={
                "status": status,
                "hands": [{"name": "A", "audio": "muted", "reference": None}],
                "chronological": False,
                "error": None,
            }
        )

    def test_hand_simulation_is_available_in_source_and_packaged_betas_only(self):
        cases = (
            (False, "26.37.0", True),
            (True, "26.37.0", False),
            (True, "26.37.0b1", True),
            (True, "unknown", False),
        )
        for packaged, version, allowed in cases:
            with (
                self.subTest(packaged=packaged, version=version),
                patch.object(ZoomService, "_launch"),
                patch("sys.frozen", packaged, create=True),
                patch("solin.core.releases.runtime.VERSION", version),
            ):
                zoom = ZoomAutomation(self.settings, self.audio, self.clock, self.owner)
                zoom.start()
                self.assertEqual(zoom.property("handTestAvailable"), allowed)
                zoom.setHandTest(True)
                self.assertEqual(bool(self.clock.hand_alert.names), allowed)
                zoom.shutdown()
                self.assertFalse(self.clock.hand_alert.names)

    def test_simulation_is_read_only_and_restores_current_hands_without_changing_settings(self):
        self.settings.set_zoom(monitoring=True, timer_integration=False)
        self.zoom.start()
        self.clock.setManualHand(True)
        self.zoom.setHandTest(True)
        samples = self.zoom.property("hands")
        self.assertGreater(len(samples), 1)
        self.assertTrue(all(not row["reference"] for row in samples))
        names = tuple(row["name"] for row in samples)
        self.assertEqual(self.clock.hand_alert.names, names)
        self.reply(connected=True)
        self.send_hands()
        with patch.object(self.service, "request_participant_action") as action:
            self.assertFalse(self.zoom.participant("lower_hand", "stale"))
            action.assert_not_called()
        self.assertEqual(self.clock.hand_alert.names, names)
        self.zoom.setHandTest(False)
        self.assertEqual(self.clock.hand_alert, TimerHandAlert(manual=True))
        self.assertFalse(self.settings.data.zoom.timer_integration)
        self.zoom.setTimerIntegration(True)
        self.assertEqual(self.clock.hand_alert.names, ("A",))
        self.zoom.setHandTest(True)
        self.zoom.setEnabled(False)
        self.assertFalse(self.zoom.property("testingHands"))
        self.assertEqual(self.clock.hand_alert, TimerHandAlert(manual=True))

    def test_only_integrated_ready_names_override_the_manual_hand(self):
        self.settings.set_zoom(monitoring=True, timer_integration=True)
        self.zoom.start()
        self.reply(connected=True)
        self.clock.setManualHand(True)
        self.send_hands()
        self.assertEqual(self.clock.hand_alert, TimerHandAlert(names=("A",)))
        self.zoom.setTimerIntegration(False)
        self.assertEqual(self.clock.hand_alert, TimerHandAlert(manual=True))
        self.zoom.setTimerIntegration(True)
        self.assertEqual(self.clock.hand_alert.names, ("A",))
        self.service.refresh()
        self.send_hands("partial")
        self.assertEqual(self.clock.hand_alert, TimerHandAlert(manual=True))

    def test_disabling_and_reopening_restores_preferences_not_stale_names(self):
        self.settings.set_zoom(enabled=False, monitoring=True, timer_integration=True)
        self.zoom.start()
        self.assertFalse(self.messages)
        self.zoom.setEnabled(True)
        self.reply(connected=True)
        self.assertTrue(self.messages[-1]["open_panel"])
        self.send_hands()
        self.assertFalse(self.zoom.participant("lower_hand", ""))
        self.clock.set_remote_hand_available(False)
        self.assertEqual(self.clock.hand_alert, TimerHandAlert())
        self.clock.set_remote_hand_available(True)
        self.assertEqual(self.clock.hand_alert.names, ("A",))
        self.clock.setManualHand(True)
        self.zoom.setEnabled(False)
        self.assertEqual(self.clock.hand_alert, TimerHandAlert(manual=True))
        self.zoom.setEnabled(True)
        self.assertTrue(self.zoom.property("monitoring"))
        self.assertEqual(self.clock.hand_alert, TimerHandAlert(manual=True))

    def test_commands_are_rechecked_and_finished_after_verified_steps(self):
        self.zoom.start()
        self.assertFalse(self.zoom.execute("zoom.start"))
        self.reply(connected=True)
        self.zoom.freeze(True)
        self.assertFalse(self.zoom.execute("zoom.start"))
        self.zoom.freeze(False)
        self.assertTrue(self.zoom.execute("zoom.start"))
        self.assertFalse(self.zoom.execute("zoom.beforeAfter"))
        self.reply(step="join_audio")
        self.assertEqual(self.zoom.property("step"), "join_audio")
        self.reply(
            result={
                "sequence": "pre_meeting",
                "failed_steps": [{"step": "mute_all", "code": "not_host"}],
                "cancelled": False,
            }
        )
        self.assertFalse(self.zoom.property("busy"))
        self.assertTrue(self.zoom.property("issue"))
        self.assertTrue(self.zoom.execute("zoom.beforeAfter"))
        self.assertEqual(self.messages[-1]["command"], "post_meeting")
        self.assertTrue(self.zoom.execute("zoom.cancel"))
        self.assertFalse(self.zoom.property("busy"))
