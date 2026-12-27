"""Room service contract with real Qt delivery and isolated network/process boundaries."""

import json
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, get_ident
from unittest.mock import Mock, call, patch

from PySide6.QtGui import QGuiApplication

from solin.core.hosted_meeting import service
from solin.core.hosted_meeting.hub_client import HubClient
from solin.core.hosted_meeting.links import LinkMode, new_code
from solin.core.hosted_meeting.meeting_core import JoinStatus, MeetingCore
from solin.core.hosted_meeting.participant_video import SLOT_COUNT, bridge_ports_argument
from solin.core.hosted_meeting.service import HostedMeetingService, MeetingState
from solin.core.hosted_meeting.settings import HostedMeetingSettingsStore, MeetingQuality
from solin.core.hosted_meeting.tokens import PRESENT, decode_claims
from solin.core.hub.http import HubError
from solin.core.hub.processes import ProcessState
from solin.core.hub.settings import HubServer
from solin.core.media.protocol import MeetingOutputSettings
from solin.features.meetings.model import Meeting, Schedule
from solin.features.profiles.admissions import AdmissionRepository
from solin.features.profiles.repository import ProfileRepository
from solin.features.room.pages import page_texts
from tests.support.qt import owned
from tests.support.signals import wait_for_signal, wait_until

SCHEDULE = Schedule(midweek=Meeting(3, "19:30"), weekend=Meeting(0, "09:00"))
MONDAY = datetime(2026, 11, 16, 12, tzinfo=UTC)


def completed(value: object) -> Future[object]:
    future: Future[object] = Future()
    future.set_result(value)
    return future


class HostedMeetingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self) -> None:
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        database = self.directory / "profiles.sqlite3"
        with closing(ProfileRepository(database)) as profiles:
            self.admissions = AdmissionRepository(database, profiles.create("Test"))
        self.now = MONDAY
        self.settings = HostedMeetingSettingsStore(schedule=SCHEDULE)
        self.settings.set_enabled(True)
        self.hub = Mock(spec=HubClient)
        self.hub.sync_codes.return_value = set()
        self.hub.turn_credentials.return_value = None
        self.server = self.enterContext(patch.object(service, "resolve_hub", return_value=None))
        self.enterContext(patch.object(service, "lan_address", return_value="127.0.0.1"))
        self.enterContext(patch.object(service, "find_helper", return_value=Path("helper")))
        self.enterContext(patch.object(service, "find_bridge", return_value=Path("bridge")))
        self.enterContext(patch.object(service, "free_udp_port", return_value=48111))
        self.galene = self.enterContext(patch.object(service, "GaleneServer"))
        self.galene.return_value.port = 9000
        self.receiver = self.enterContext(patch.object(service, "SupervisedProcess"))
        self.tunnel = self.enterContext(patch.object(service, "HubTunnel"))
        self.runtime = self.enterContext(patch.object(service, "MeetingRuntime"))
        self.command = self.runtime.return_value.command
        self.command.return_value = completed(True)
        self.outputs: list[MeetingOutputSettings] = []
        self.stopped = Mock()

    def create(self, *, auto: bool = False) -> HostedMeetingService:
        room = owned(
            self,
            HostedMeetingService(
                self.settings,
                self.directory,
                admissions=self.admissions,
                page_texts=page_texts,
                clock=lambda: self.now,
                auto_start=auto,
                hub_client=lambda _: self.hub,
            ),
        )
        self.addCleanup(room.shutdown)
        room.output_requested.connect(self.outputs.append)
        room.output_stop_requested.connect(self.stopped)
        return room

    def live(self) -> HostedMeetingService:
        room = self.create()
        self.assertTrue(room.start_meeting())
        wait_for_signal(room.output_requested)
        self.assertEqual(room.state, MeetingState.LIVE)
        return room

    def snapshot(self, room: HostedMeetingService, **fields: object) -> None:
        self.runtime.call_args.kwargs["on_snapshot"](fields)
        wait_for_signal(room.snapshot_changed)

    def video(
        self, *, slot: int = 4, source: str = "peer", stream: str = "a", state: str = "started"
    ) -> None:
        self.receiver.call_args.kwargs["on_line"](
            json.dumps(dict(event="video", slot=slot, id=stream, source=source, user="Guest", state=state))
        )

    def test_missing_bridge_blocks_both_manual_and_scheduled_starts(self):
        room = self.create(auto=True)
        with patch.object(service, "find_bridge", return_value=None):
            self.assertFalse(room.available())
            room.check_schedule()
            self.assertFalse(room.start_meeting())
            self.assertEqual(room.state, MeetingState.IDLE)
            self.galene.assert_not_called()

    def test_disabled_host_and_explicit_schedule_opt_in(self) -> None:
        self.settings.set_enabled(False)
        self.now = MONDAY + timedelta(days=2, hours=7)
        room = self.create()
        self.assertFalse(room.start_meeting())
        self.assertIsNone(self.settings.links().permanent)
        self.settings.set_enabled(True)
        room.refresh_links()
        room.check_schedule()
        self.assertTrue(room.info["code"])
        self.assertEqual(room.state, MeetingState.IDLE)
        self.assertFalse(room.start_meeting(auto=True))
        self.galene.assert_not_called()

    def test_scheduled_open_count_and_no_reopen_after_end(self) -> None:
        self.enterContext(patch.object(service, "_LATE_COUNT_DELAY", timedelta()))
        self.now = MONDAY + timedelta(days=2, hours=9)
        self.command.return_value = completed({"people": 10, "devices": 3})
        room = self.create(auto=True)
        opened: list[dict] = []
        room.auto_started.connect(opened.append)
        wait_for_signal(room.official_count_taken)
        self.assertEqual(opened[0]["id"], room.info["meetingId"])
        self.assertEqual(room.attendance_text(), "10")
        room.end_meeting()
        self.assertTrue(wait_until(room.info_changed, lambda: room.state == MeetingState.IDLE))
        room.check_schedule()
        self.assertEqual(room.state, MeetingState.IDLE)
        self.assertFalse(room.attendance_text())
        self.assertEqual(len(opened), 1)

    def test_schedule_edits_and_per_meeting_renewal_protect_live_link(self) -> None:
        self.settings.set_link_mode(LinkMode.PER_MEETING)
        room = self.create()
        upcoming = room.info["upcoming"]
        self.assertEqual(len({row["code"] for row in upcoming}), 8)
        first, second = upcoming[:2]
        self.assertTrue(room.set_meeting_cancelled(first["id"], True))
        self.assertFalse(room.start_meeting(first["id"]))
        extra = room.add_meeting(MONDAY + timedelta(days=1))
        self.assertTrue(room.move_meeting(extra, MONDAY + timedelta(hours=1)))
        self.assertTrue(room.remove_meeting(extra))
        self.assertFalse(room.start_meeting(extra))
        self.assertTrue(room.start_meeting(second["id"]))
        wait_for_signal(room.output_requested)
        self.assertFalse(room.new_link(second["id"]))
        self.assertTrue(room.renew_upcoming())
        self.assertEqual(room.info["code"], second["code"])
        self.assertTrue(room.set_password("changed", second["id"]))
        self.command.assert_called_with("set_password", "changed")

    def test_hub_failure_retry_and_local_code_exchange(self) -> None:
        self.server.return_value = HubServer("hub.invalid")
        self.enterContext(patch.object(service, "_HUB_SYNC_DELAY_MS", 0))
        code = new_code()
        self.hub.create_code.side_effect = [HubError("offline"), code]
        room = self.create()
        self.assertTrue(wait_until(room.info_changed, lambda: bool(room.info["hubError"])))
        self.assertEqual(room.info["invitationUrl"], room.info["lanUrl"])
        room.refresh_links()
        self.assertTrue(wait_until(room.info_changed, lambda: room.info["linkScope"] == "hub"))
        self.assertTrue(wait_until(room.idle, lambda: self.hub.sync_codes.called and not room.running))
        self.assertEqual(room.info["invitationUrl"], f"https://hub.invalid/{code}")
        self.assertEqual(self.settings.links().secrets[code], self.hub.create_code.call_args.args[0])
        self.assertFalse(room.info["hubError"])

    def test_start_issues_pending_code_and_tunnels_that_same_group(self) -> None:
        self.server.return_value = HubServer("hub.invalid")
        code = new_code()
        self.hub.create_code.return_value = code
        room = self.live()
        self.assertEqual(room.info["code"], code)
        self.assertEqual(self.runtime.call_args.args[0].slug, code)
        self.assertEqual(self.tunnel.call_args.kwargs["secret"], self.settings.links().secrets[code])
        self.assertTrue(self.outputs[0].whip_url.endswith(f"/group/{code}/.whip"))

    def test_program_retry_levels_echo_and_end(self) -> None:
        self.enterContext(patch.object(service, "_OUTPUT_RETRY_MS", 0))
        self.settings.set_quality(MeetingQuality.HD)
        self.settings.set_hall_feed("device", "hall")
        self.settings.set_hall_feed_delay_ms(250)
        room = self.live()
        output = self.outputs[0]
        self.assertEqual((output.width, output.height), (1280, 720))
        self.assertEqual((output.hall_feed_device, output.hall_feed_delay_ms), ("hall", 250))
        self.assertEqual(decode_claims(output.token)["permissions"], list(PRESENT))
        command = self.receiver.call_args.args[1]
        self.assertIn(f"127.0.0.1:{output.echo_ref_port}", command)
        self.assertIn(bridge_ports_argument(), command)
        self.assertTrue(self.runtime.call_args.args[0].hall_echo_cancelled)
        room.set_output_state("failed")
        wait_for_signal(room.output_requested)
        self.assertEqual(len(self.outputs), 2)
        levels: list[dict] = []
        room.levels_changed.connect(levels.append)
        room.set_output_state("live")
        room.set_levels(-10, -20, 2)
        self.assertEqual(levels[-1], dict(hall=-10, program=-20, gain=2))
        room.set_output_state("failed")
        room.end_meeting()
        room.end_meeting()
        self.assertTrue(wait_until(room.info_changed, lambda: room.state == MeetingState.IDLE))
        self.stopped.assert_called_once_with()
        self.assertEqual(levels[-1], {})
        self.assertEqual(len(self.outputs), 2)

    def test_spotlight_checks_assignment_while_video_requires_matching_rtp(self) -> None:
        room = self.live()
        changes: list[tuple[int, bool]] = []
        room.slot_ready_changed.connect(lambda slot, value: changes.append((slot, value)))
        rows = [
            dict(
                device=f"d{i}",
                nextSlot=i,
                connected=True,
                cameraReady=False,
                galeneIds=[f"p{i}", "wrong"],
                cameraSource=f"p{i}",
                cameraStream="a",
            )
            for i in range(1, SLOT_COUNT + 1)
        ]
        devices = [f"d{i}" for i in range(1, SLOT_COUNT + 1)]
        self.snapshot(room, attendees=rows)
        for invalid in ([], ["absent"], ["d1", "d1"], [*devices, "other"]):
            self.assertFalse(room.prepare_group(invalid))
        self.assertTrue(room.prepare_group(devices))
        self.video(source="p4")
        self.snapshot(room, next=rows)
        self.assertTrue(room.set_stage_slots([4], {4: "d4"}))
        ready = [row | {"cameraReady": True} for row in rows]
        self.video(slot=1, source="wrong")
        self.video(slot=True, source="p1")
        self.video(slot=5)
        self.snapshot(room, next=ready)
        self.assertEqual(room.ready_slots, {4})
        self.assertEqual(room.info["participantVideo"], {"4": "Guest"})
        self.assertTrue(room.set_stage_slots([4, 1], {1: "d1", 4: "d4"}))
        self.assertFalse(room.set_stage_slots([4], {4: "other"}))
        self.assertFalse(room.set_stage_slots([4, 1], {1: "d1"}))
        self.assertFalse(room.set_stage_slots([4, 4]))
        self.command.assert_any_call("prepare_group", devices)
        self.video(slot=1, source="p1")
        wait_for_signal(room.slot_ready_changed)
        self.assertTrue(room.set_stage_slots([4, 1]))
        self.command.assert_called_with("set_stage_slots", [1, 4], {1: "d1", 4: "d4"})
        self.video(source="p4", stream="b")
        self.video(source="p4", state="stopped")
        ready = [*ready[:3], ready[3] | {"cameraStream": "b"}]
        self.snapshot(room, next=ready)
        self.assertEqual(room.ready_slots, {1, 4})
        self.video(source="p4", stream="b", state="stopped")
        wait_for_signal(room.slot_ready_changed)
        self.assertEqual(changes, [(4, True), (1, True), (4, False), (4, True), (4, False)])
        self.assertTrue(room.set_stage_slots([]))
        room.end_part()
        self.assertFalse(room.ready_slots)
        self.command.assert_called_with("end_part")

    def test_received_voices_reach_the_runtime(self) -> None:
        room = self.live()
        for state in ("started", "stopped"):
            self.receiver.call_args.kwargs["on_line"](
                json.dumps(dict(event="stream", id="voice", source="peer", user="Guest", state=state))
            )
        self.receiver.call_args.kwargs["on_line"](json.dumps(dict(event="stream", id="old", state="started")))
        self.snapshot(room)
        self.assertEqual(
            self.runtime.return_value.set_voice_heard.call_args_list,
            [call("peer", "voice", True), call("peer", "voice", False)],
        )

    def test_disconnect_and_receiver_restart_invalidate_readiness(self) -> None:
        room = self.live()
        guest = dict(
            device="d",
            nextSlot=4,
            connected=True,
            cameraReady=True,
            galeneIds=["peer"],
            cameraSource="peer",
            cameraStream="a",
        )
        self.video()
        self.snapshot(room, next=[guest])
        self.assertEqual(room.ready_slots, {4})
        self.snapshot(room, next=[])
        self.assertFalse(room.ready_slots)
        self.snapshot(room, next=[guest])
        self.assertFalse(room.ready_slots)
        self.snapshot(room, next=[guest | {"galeneIds": ["other"], "cameraSource": "other"}])
        self.assertFalse(room.ready_slots)
        self.video(source="other")
        wait_for_signal(room.slot_ready_changed)
        self.receiver.call_args.kwargs["on_state"](ProcessState.STOPPED, "")
        wait_for_signal(room.slot_ready_changed)
        self.assertFalse(room.ready_slots)
        self.assertTrue(room.set_stage_slots([4], {4: "d"}))

    def test_replaced_publication_retires_old_video_before_rebinding(self) -> None:
        room = self.live()
        changes = []
        room.slot_ready_changed.connect(
            lambda slot, value: changes.append((value, room.video_slots_for({4: "d"})))
        )
        guest = dict(
            device="d",
            nextSlot=4,
            connected=True,
            cameraReady=True,
            galeneIds=["peer"],
            cameraSource="peer",
            cameraStream="a",
        )
        self.video()
        self.snapshot(room, next=[guest])
        self.assertFalse(room.video_slots_for({4: "other"}))
        self.snapshot(room, next=[guest | {"cameraReady": False, "cameraSource": "", "cameraStream": ""}])
        self.video()
        self.snapshot(room, next=[guest | {"cameraStream": "b"}])
        self.assertFalse(room.ready_slots)
        self.video(stream="b")
        wait_for_signal(room.slot_ready_changed)
        self.assertEqual(changes, [(True, {4}), (False, set()), (True, {4})])
        room.end_part()
        self.video(stream="b")
        self.snapshot(room, next=[])
        self.assertEqual(changes[-1], (False, set()))
        self.assertEqual(len(changes), 4)

    def test_scoped_release_and_receiver_loss_keep_the_new_owner_assigned(self) -> None:
        room = self.live()
        guest = dict(
            device="new",
            nextSlot=4,
            connected=True,
            cameraReady=True,
            galeneIds=["peer"],
            cameraSource="peer",
            cameraStream="a",
        )
        self.video()
        self.snapshot(room, next=[guest])
        room.end_part({4: "previous"})
        self.command.assert_called_with("end_part", {4: "previous"})
        self.assertEqual(room.video_slots_for({4: "new"}), {4})
        self.receiver.call_args.kwargs["on_line"](json.dumps(dict(event="state", state="reconnecting")))
        wait_for_signal(room.slot_ready_changed)
        self.assertFalse(room.ready_slots)
        self.assertTrue(room.set_stage_slots([4], {4: "new"}))
        self.video()
        wait_for_signal(room.slot_ready_changed)
        room.remove("new")
        self.assertFalse(room.ready_slots)
        self.video()
        self.snapshot(room, next=[guest])
        self.assertFalse(room.ready_slots)

    def test_reentrant_release_during_first_ready_cancels_remaining_notifications(self) -> None:
        room = self.live()
        changes = []

        def release(slot, value):
            changes.append((slot, value))
            if value:
                room.end_part()

        room.slot_ready_changed.connect(release)
        for slot in (1, 2):
            self.video(slot=slot, source=f"peer{slot}")
        self.snapshot(
            room,
            next=[
                dict(
                    device=f"d{slot}",
                    nextSlot=slot,
                    connected=True,
                    cameraReady=True,
                    galeneIds=[f"peer{slot}"],
                    cameraSource=f"peer{slot}",
                    cameraStream="a",
                )
                for slot in (1, 2)
            ],
        )
        self.assertFalse(room.ready_slots)
        self.assertEqual(sum(1 for _, ready in changes if ready), 1)

    def test_racing_runtime_rejection_is_observable(self) -> None:
        room = self.live()
        self.snapshot(room, attendees=[dict(device="d", connected=True)])
        self.command.return_value = completed(False)
        self.assertTrue(room.prepare_group(["d"]))
        wait_for_signal(room.stage_rejected)

    def test_end_during_start_cannot_resurrect_output(self) -> None:
        entered, release = Event(), Event()

        def block() -> None:
            entered.set()
            release.wait(5)

        self.runtime.return_value.start.side_effect = block
        room = self.create()
        self.addCleanup(release.set)
        self.assertTrue(room.start_meeting())
        self.assertTrue(entered.wait(3))
        room.end_meeting()
        self.assertFalse(room.start_meeting())
        release.set()
        self.assertTrue(wait_until(room.info_changed, lambda: room.state == MeetingState.IDLE))
        self.assertFalse(self.outputs)
        self.runtime.return_value.stop.assert_called_once()
        self.galene.return_value.stop.assert_called_once()

    def test_failed_start_cleans_up_and_can_retry(self) -> None:
        self.runtime.return_value.start.side_effect = [RuntimeError("offline"), None]
        room = self.create()
        self.assertTrue(room.start_meeting())
        self.assertTrue(wait_until(room.info_changed, lambda: room.state == MeetingState.FAILED))
        self.galene.return_value.stop.assert_called_once()
        self.assertTrue(room.info["error"])
        self.assertTrue(room.start_meeting())
        wait_for_signal(room.output_requested)
        self.assertEqual(room.state, MeetingState.LIVE)

    def test_retire_drains_without_blocking_and_preserves_admissions(self) -> None:
        room = self.live()
        core = MeetingCore(Mock(), lambda *_: "local")
        core.request_join("d", "s" * 32, "Guest")
        core.admit("d")
        publish = self.runtime.call_args.kwargs["on_admitted"]
        publish(core.export_admitted())
        release = Event()
        self.addCleanup(release.set)
        self.runtime.return_value.stop.side_effect = lambda: release.wait(5)
        room.retire()
        room.retire()
        self.assertTrue(room.running)
        self.assertFalse(room.start_meeting())
        self.stopped.assert_called_once()
        release.set()
        self.assertTrue(wait_until(room.idle, lambda: not room.running))
        self.assertIs(self.runtime.return_value.keep_attendees_waiting, True)
        self.runtime.return_value.stop.assert_called_once()
        resumed = self.live()
        config = self.runtime.call_args.args[0]
        restored = MeetingCore(Mock(), lambda *_: "local")
        self.assertEqual(restored.restore_admitted(config.admitted), 1)
        self.assertEqual(restored.request_join("d", "s" * 32, "Guest").status, JoinStatus.ADMITTED)
        self.assertEqual(restored.request_join("d", "x" * 32, "Guest").status, JoinStatus.REFUSED)
        resumed.end_meeting()
        self.assertTrue(wait_until(resumed.info_changed, lambda: resumed.state == MeetingState.IDLE))
        publish(core.export_admitted())
        self.assertEqual(self.admissions.load(config.slug), ())
        self.assertFalse(list(self.directory.rglob("*.json")))

    def test_retirement_cancels_outstanding_hub_batch(self) -> None:
        entered, release = Event(), Event()

        def delayed(*args: object, **kwargs: object) -> str:
            entered.set()
            release.wait(5)
            return new_code()

        self.settings.set_link_mode(LinkMode.PER_MEETING)
        self.server.return_value = HubServer("hub.invalid")
        self.hub.create_code.side_effect = delayed
        room = self.create()
        self.addCleanup(release.set)
        room._sync_hub_codes()
        self.assertTrue(entered.wait(3))
        room.retire()
        self.assertTrue(room.running)
        release.set()
        self.assertTrue(wait_until(room.idle, lambda: not room.running))
        self.assertFalse(self.settings.links().secrets)
        self.hub.create_code.assert_called_once()

    def test_disabled_host_stops_pending_start_and_resumes_schedule_when_enabled(self) -> None:
        self.settings.set_enabled(False)
        self.now = MONDAY + timedelta(days=2, hours=7)
        room = self.create(auto=True)
        self.settings.set_enabled(True)
        room.refresh_links()
        wait_for_signal(room.auto_started)
        self.settings.set_enabled(False)
        room.refresh_links()
        self.assertTrue(wait_until(room.info_changed, lambda: room.state == MeetingState.IDLE))
        self.assertFalse(room.start_meeting())
        self.assertFalse(self.outputs)

    def test_failed_hub_during_start_uses_lan_without_tunnel(self) -> None:
        self.server.return_value = HubServer("hub.invalid")
        self.hub.create_code.side_effect = HubError("offline")
        room = self.live()
        self.assertEqual(room.info["linkScope"], "lan")
        self.assertEqual(room.info["invitationUrl"], room.info["lanUrl"])
        self.assertTrue(room.info["warnings"])
        self.tunnel.assert_not_called()

    def test_late_group_rejection_does_not_cancel_replacement(self) -> None:
        room = self.live()
        guest = dict(device="a", connected=True)
        self.snapshot(room, attendees=[guest])
        late: Future[bool] = Future()
        rejected = Mock()
        room.stage_rejected.connect(rejected)
        self.command.return_value = late
        self.assertTrue(room.prepare_group(["a"]))
        self.command.return_value = completed(True)
        room.end_part()
        self.assertTrue(room.prepare_group(["a"]))
        late.set_result(False)
        self.snapshot(room, attendees=[guest])
        rejected.assert_not_called()

    def test_busy_writer_coalesces_and_retirement_waits_for_final_change(self) -> None:
        room = self.live()
        code = room.info["code"]
        entered, release = Event(), Event()
        save = self.admissions.save
        writes: list[tuple[int, object]] = []

        def blocked(code: str, rows: service.AdmissionRows) -> None:
            writes.append((get_ident(), rows[0]["name"]))
            entered.set()
            if not release.wait(5):
                raise TimeoutError
            save(code, rows)

        self.enterContext(patch.object(self.admissions, "save", side_effect=blocked))
        pool = self.enterContext(ThreadPoolExecutor(max_workers=1))
        self.addCleanup(release.set)
        publish = self.runtime.call_args.kwargs["on_admitted"]
        core = MeetingCore(Mock(), lambda *_: "local")
        core.request_join("d", "s" * 32, "First")
        core.admit("d")
        network = pool.submit(get_ident).result()
        pool.submit(publish, core.export_admitted()).result(2)
        self.assertTrue(entered.wait(2))
        for name in ("Second", "Third", "Last"):
            core.rename("d", name)
            pool.submit(publish, core.export_admitted()).result(2)
        room.retire()
        self.assertTrue(room.running)
        release.set()
        self.assertTrue(wait_until(room.idle, lambda: not room.running))
        self.assertEqual([name for _, name in writes], ["First", "Last"])
        self.assertTrue(all(thread not in (network, get_ident()) for thread, _ in writes))
        self.assertEqual(self.admissions.load(code), tuple(core.export_admitted()))

    def test_shutdown_drains_unpublished_removal_after_runtime_thread_stops(self) -> None:
        room = self.live()
        code = room.info["code"]
        core = MeetingCore(Mock(), lambda *_: "local")
        core.request_join("d", "s" * 32, "Guest")
        core.admit("d")
        self.runtime.call_args.kwargs["on_admitted"](core.export_admitted())
        runtime = self.runtime.return_value
        runtime.core = core

        def stop() -> None:
            core.remove("d")
            runtime.running = False

        runtime.stop.side_effect = stop
        room.shutdown()
        self.assertEqual(self.admissions.load(code), ())

    def test_failed_recovery_starts_with_an_empty_lobby(self) -> None:
        self.enterContext(patch.object(self.admissions, "load", side_effect=OSError()))
        self.live()
        self.assertEqual(self.runtime.call_args.args[0].admitted, ())
