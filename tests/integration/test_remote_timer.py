"""Exercise timer HTTP requests on a separate loop against a disposable profile."""

from __future__ import annotations

import asyncio
import unittest
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast
from uuid import uuid4

from aiohttp.test_utils import TestClient, TestServer
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QGuiApplication

from solin.core.remote_control.features import (
    DEFAULT_TIMER_REMOTE_FEATURE_FLAGS,
    TimerRemoteFeatureFlags,
    TimerRemoteHandAlertPolicy,
)
from solin.core.remote_control.paths import WEB_ROOT
from solin.core.remote_control.security import (
    InMemorySessionStore,
    LoginRateLimiter,
    RemoteControlCredentialsStore,
    RemoteScope,
)
from solin.core.remote_control.server import TIMER_SESSION_COOKIE_NAME, RemoteControlHttpApplication
from solin.core.remote_control.timer.contracts import StartPartCommand, TimerCommandError
from solin.core.remote_control.urls import RemoteProfileRoutes
from solin.features.meetings.model import Meeting, Schedule
from solin.features.meetings.weeks import MeetingWeeks
from solin.features.monitors.presenter import Monitors
from solin.features.profiles.model import ProfileData
from solin.features.profiles.preferences import Preferences
from solin.features.profiles.repository import ProfileRepository
from solin.features.profiles.worker import StorageWorker
from solin.features.remote.timer import RemoteTimerAdapter
from solin.features.timer import commands as cmd
from solin.features.timer.clock_output import ClockOutput
from solin.features.timer.models import PartState
from solin.features.timer.operations import TimerRequest
from solin.features.timer.report import ReportExporter
from solin.features.timer.service import Timers
from tests.support.qt import owned
from tests.support.signals import wait_until

if TYPE_CHECKING:
    from solin.features.profiles.session import ProfileSession

_API = "/remote/K7M4/timer/api/"
_HEADERS = {"Host": "127.0.0.1:8765", "Origin": "https://127.0.0.1:8765"}
_LOGIN = {"username": "timer.op", "password": "test timer secret"}


class _Root(QObject):
    finished = Signal()


class _Operator:
    def __init__(self, client: TestClient, headers: dict[str, str]):
        self.client = client
        self.headers = headers

    async def read(self, path: str) -> dict:
        async with self.client.get(_API + path, headers=self.headers) as response:
            assert response.status == 200
            return await response.json()

    async def send(self, command_type: str, *, error: str = "", **values) -> dict:
        payload = {"commandId": str(uuid4()), "type": command_type, **values}
        async with self.client.post(_API + "commands", headers=self.headers, json=payload) as response:
            assert response.status == 200, await response.text()
            result = await response.json()
            if error:
                assert not result["ok"] and result["error"]["code"] == error, result
            else:
                assert result["ok"], result
            return result


class RemoteTimerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.root = owned(self, _Root())
        database = Path(self.enterContext(TemporaryDirectory())) / "profile.sqlite"
        with closing(ProfileRepository(database)) as repository:
            profile = repository.create("Auditorium")
        worker = StorageWorker(database, self.root)
        worker.start()
        self.addCleanup(worker.finish)
        preferences = Preferences(ProfileData(), self.root)
        weeks = MeetingWeeks(self.root)
        self.now = 1800000000.0
        self.timers = Timers(
            profile, preferences, weeks, worker.submit_timer, self.root, now=lambda: self.now
        )
        worker.timerCompleted.connect(self.timers.completed)
        self.addCleanup(self.timers.shutdown)
        self.clock = ClockOutput(self.timers, Monitors(preferences, self.root), preferences, self.root)
        self.addCleanup(self.clock.close)
        self.clock.set_remote_hand_available(True)
        report = ReportExporter(self.timers, preferences, self.root)
        self.addCleanup(report.shutdown)
        self.session = cast(
            "ProfileSession",
            SimpleNamespace(
                timers=self.timers,
                timer=SimpleNamespace(clock=self.clock, report=report),
                settings=preferences,
                profile_id=profile,
                profile_name="Auditorium",
                meetingWeeks=weeks,
                storage=worker,
            ),
        )

    def open_remote(self, flags: TimerRemoteFeatureFlags = DEFAULT_TIMER_REMOTE_FEATURE_FLAGS):
        credentials = RemoteControlCredentialsStore()
        credentials.set_record(credentials.create_record(**_LOGIN))
        self.adapter = RemoteTimerAdapter(self.session, credentials, self.root, flags=flags)
        self.addCleanup(self.adapter.shutdown)
        self.adapter.set_active(True)
        self.module = self.adapter.build_http_module(
            sessions=InMemorySessionStore(scope=RemoteScope.TIMER),
            rate_limiter=LoginRateLimiter(),
            assets_directory=WEB_ROOT / "timer",
            shared_assets_directory=WEB_ROOT / "shared",
            localization_provider=lambda: {"locale": "en", "messages": {}},
            enabled_predicate=lambda: True,
            theme_provider=lambda: "light",
        )
        self.assertTrue(wait_until(self.timers.saved, lambda: self.timers.plan is not None))
        self.state = self.adapter.state

    def exercise(self, scenario: Callable[[_Operator], Awaitable[None]]):
        async def serve():
            app = RemoteControlHttpApplication(
                (self.module,),
                allowed_origin=_HEADERS["Origin"],
                installation_id="test",
                routes=RemoteProfileRoutes("K7M4"),
                setup_localization_provider=lambda: {"locale": "en", "messages": {}},
            )
            async with TestClient(TestServer(app.app)) as client:
                response = await client.post(_API + "auth/login", headers=_HEADERS, json=_LOGIN)
                assert response.status == 200, await response.text()
                token = response.cookies[TIMER_SESSION_COOKIE_NAME].value
                headers = {
                    **_HEADERS,
                    "Cookie": f"{TIMER_SESSION_COOKIE_NAME}={token}",
                    "X-CSRF-Token": (await response.json())["csrfToken"],
                }
                await scenario(_Operator(client, headers))

        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(asyncio.run, serve())
            future.add_done_callback(lambda _: self.root.finished.emit())
            if not wait_until(self.root.finished, future.done, timeout_ms=10000):
                self.adapter.stop()
                self.fail("Timer HTTP scenario timed out")
            future.result()

    def test_committed_edits_live_transitions_and_revision_bound_pdf(self):
        self.open_remote()

        async def scenario(operator: _Operator):
            boot = await operator.read("bootstrap")
            assert boot["profile"]["displayName"] == "Auditorium"
            assert boot["profile"]["theme"] == "light"
            schedule = boot["schedule"]
            part = next(item for item in schedule["parts"] if item["plannedSeconds"] >= 120)
            key = part["id"]
            revision = schedule["scheduleRevision"]
            path = _API + f"schedule.pdf?scheduleRevision={revision}"
            assert (await operator.client.get(path, headers=_HEADERS)).status == 401
            response = await operator.client.get(path, headers=operator.headers)
            assert response.status == 200
            content = await response.read()
            assert content.startswith(b"%PDF-") and content.rstrip().endswith(b"%%EOF")
            edit = await operator.send(
                "edit_part", scheduleRevision=revision, partId=key, title="Edited", plannedSeconds=90
            )
            assert edit["scheduleRevision"] == revision + 1
            assert (await operator.client.get(path, headers=operator.headers)).status == 409
            await operator.send("start_part", scheduleRevision=revision, partId=key, error="schedule_stale")
            changed = await operator.read("schedule")
            row = next(item for item in changed["parts"] if item["id"] == key)
            assert row["title"] == "Edited" and row["plannedSeconds"] == 90
            restored = await operator.send(
                "edit_part", scheduleRevision=changed["scheduleRevision"], partId=key, title=None
            )
            async with operator.client.ws_connect(_API + "ws/public", headers=_HEADERS) as stream:
                baseline = await stream.receive_json(timeout=3)
                assert "scheduleRevision" not in baseline
                started = await operator.send(
                    "start_part", scheduleRevision=restored["scheduleRevision"], partId=key
                )
                live = await stream.receive_json(timeout=3)
                assert live["type"] == "timer.live" and live["payload"]["activePartId"] == key
                assert "scheduleRevision" not in live
            assert self.state.live.active_part_id == key
            assert started["liveRevision"] == self.state.live_revision
            await operator.send(
                "adjust_part", scheduleRevision=started["scheduleRevision"], partId=key, deltaSeconds=1
            )
            assert self.state.live.elapsed_seconds == 1
            await operator.send("reset_all", scheduleRevision=self.state.schedule_revision, error="blocked")
            await operator.send("stop_part")
            assert self.state.live.state is PartState.STOPPED

        self.exercise(scenario)
        revision = self.state.schedule_revision
        self.now += 10
        self.timers.parts.refresh()
        self.assertFalse(self.state.live.active)
        self.assertFalse(self.timers.parts.scheduled)
        self.assertEqual(self.state.schedule_revision, revision)

    def test_custom_drafts_revision_budget_and_timing(self):
        self.open_remote(TimerRemoteFeatureFlags(allow_pacing=True))

        async def scenario(operator: _Operator):
            revision = self.state.schedule_revision
            created = await operator.send(
                "create_custom_schedule", scheduleRevision=revision, title="Workshop"
            )
            key = created["createdScheduleId"]

            async def current() -> dict:
                return (await operator.read("custom-schedules"))["schedules"][0]

            original = await current()
            assert original["id"] == key
            target = {"scheduleRevision": revision, "scheduleId": key, "customRevision": original["revision"]}
            entries = [
                {
                    "type": "section",
                    "title": "Group",
                    "icon": "book",
                    "color": "#abcdef",
                    "parts": [{"type": "part", "title": "Opening", "plannedSeconds": 120}],
                }
            ]
            await operator.send("replace_custom_schedule_entries", **target, entries=entries)
            await operator.send("select_custom_schedule", **target, error="schedule_stale")
            updated = await current()
            target["customRevision"] = updated["revision"]
            timing = {"startTime": "19:00", "endTime": "19:01"}
            rejected = await operator.send(
                "replace_custom_timing_settings", **target, **timing, error="duration_budget"
            )
            assert rejected["error"]["availableSeconds"] == 60
            assert rejected["error"]["requestedSeconds"] == 120
            assert await current() == updated
            timing["endTime"] = "19:05"
            await operator.send("replace_custom_timing_settings", **target, **timing, closingSeconds=10)
            target["customRevision"] = (await current())["revision"]
            selected = await operator.send("select_custom_schedule", **target)
            schedule = await operator.read("schedule")
            assert schedule["scheduleRevision"] == selected["scheduleRevision"]
            assert schedule["customSchedule"]["id"] == key
            assert schedule["parts"][0]["sectionIconKey"] == "book"
            assert schedule["customSchedule"]["pacingConfig"]["transitions"]["closing_seconds"] == 10
            target["scheduleRevision"] = selected["scheduleRevision"]
            duplicate = await operator.send("duplicate_custom_schedule", **target, title="Copy")
            assert duplicate["createdScheduleId"] != key
            renamed = await operator.send(
                "edit_custom_schedule", **target, action="rename_schedule", values={"title": "Renamed"}
            )
            selected = (await operator.read("schedule"))["customSchedule"]
            assert selected["title"] == "Renamed"
            started = await operator.send(
                "start_part", scheduleRevision=renamed["scheduleRevision"], partId=schedule["parts"][0]["id"]
            )
            running = (await operator.read("schedule"))["customSchedule"]["entries"][0]["parts"][0]
            assert running["startedAtEpoch"] == self.now
            reset = await operator.send("reset_all", scheduleRevision=started["scheduleRevision"])
            restored = await operator.send(
                "select_meeting_schedule", scheduleRevision=reset["scheduleRevision"]
            )
            assert "customSchedule" not in await operator.read("schedule")
            catalog = (await operator.read("custom-schedules"))["schedules"]
            revision = next(item["revision"] for item in catalog if item["id"] == key)
            await operator.send(
                "delete_custom_schedule",
                scheduleRevision=restored["scheduleRevision"],
                scheduleId=key,
                customRevision=revision,
            )
            assert (await current())["id"] == duplicate["createdScheduleId"]
            assert "schedule" not in await operator.read("public")

        self.exercise(scenario)

    def test_public_count_preserves_private_names_and_manual_fallback(self):
        self.clock.setManualHand(True)
        self.open_remote(
            TimerRemoteFeatureFlags(
                hand_alert_policy=TimerRemoteHandAlertPolicy.PUBLIC_COUNT,
                allow_schedule_structure_edits=False,
            )
        )
        self.assertTrue(self.state.snapshot().hand_alert.manual)
        revision = self.state.schedule_revision
        self.clock.set_hand_names(("One", "Two"), owner=self)
        first = self.state.snapshot()
        self.clock.set_hand_names(("One", "Three"), owner=self)
        self.assertEqual(self.state.snapshot().public_live_revision, first.public_live_revision)
        self.assertGreater(self.state.live_revision, first.live_revision)

        async def scenario(operator: _Operator):
            public = await operator.read("public")
            assert public["live"]["handAlert"] == {"kind": "automatic", "count": 2}
            boot = await operator.read("bootstrap")
            assert boot["live"]["handAlert"]["names"] == ["One", "Three"]
            await operator.send("navigate_week", target="next", error="blocked")
            await operator.send("set_pacing_mode", scheduleRevision=revision, mode="monitor", error="blocked")

        self.exercise(scenario)
        self.clock.set_hand_names((), owner=self)
        self.assertTrue(self.state.snapshot().hand_alert.manual)
        self.assertEqual(self.state.schedule_revision, revision)

    def test_remote_never_broadcasts_running_ticks_and_recovers_after_deactivation(self):
        self.open_remote()
        key = self.state.schedule.parts[0].id
        self.assertTrue(self.timers.execute(cmd.Run("start", key)))
        self.assertTrue(wait_until(self.timers.saved, lambda: not self.timers.busy))
        self.timers.parts.set_demand("test", True)
        first = self.state.snapshot()
        self.now += 15
        self.timers.parts.refresh()
        self.assertIs(self.state.snapshot(), first)
        self.adapter.set_active(False)
        self.clock.setManualHand(True)
        self.assertIs(self.state.snapshot(), first)
        self.adapter.set_active(True)
        self.assertTrue(self.state.snapshot().hand_alert.manual)
        self.assertAlmostEqual(self.state.live.rebased_at(int(self.now * 1000)).elapsed_seconds, 15)

    def test_deactivation_aborts_queued_commands_before_qt_delivery(self):
        self.open_remote()
        command = StartPartCommand(
            str(uuid4()), self.state.schedule_revision, self.state.schedule.parts[0].id
        )

        async def queued():
            # The bridge queues delivery on Qt. Abort it before returning to the Qt loop.
            asyncio.get_running_loop().call_soon(self.adapter.set_active, False)
            reply = await asyncio.wait_for(self.adapter._command(command), timeout=2)
            assert isinstance(reply, TimerCommandError)

        asyncio.run(queued())
        self.adapter.set_active(True)
        self.assertTrue(self.timers.load())
        self.assertTrue(wait_until(self.timers.saved, lambda: not self.timers.busy))
        self.assertFalse(self.state.live.active)

    def test_deactivation_releases_waiter_and_reactivation_picks_up_admitted_write(self):
        self.open_remote()
        before = self.state.snapshot()
        key = before.schedule.parts[0].id

        def deactivate():
            if self.timers.busy:
                self.adapter.set_active(False)

        self.timers.changed.connect(deactivate)

        async def scenario(operator: _Operator):
            await operator.send(
                "start_part", scheduleRevision=before.schedule_revision, partId=key, error="failed"
            )

        self.exercise(scenario)
        self.assertTrue(wait_until(self.timers.saved, lambda: not self.timers.busy))
        self.assertIs(self.state.snapshot(), before)
        self.adapter.set_active(True)
        self.assertEqual(self.state.live.active_part_id, key)

    def test_meeting_edits_and_navigation_respect_running_part(self):
        self.open_remote(TimerRemoteFeatureFlags(allow_custom_schedules=False))

        async def scenario(operator: _Operator):
            revision = self.state.schedule_revision
            await operator.send(
                "create_custom_schedule", scheduleRevision=revision, title="Test", error="blocked"
            )
            assert (
                await operator.client.get(_API + "custom-schedules", headers=operator.headers)
            ).status == 404
            await operator.send("set_section_count", scheduleRevision=revision, section="ministry", count=1)
            schedule = await operator.read("schedule")
            ministry = [part for part in schedule["parts"] if part["section"] == "ministry"]
            assert len(ministry) == 1 and ministry[0]["durationEditable"]
            key = ministry[0]["id"]
            changed = await operator.send(
                "set_part_seconds",
                scheduleRevision=schedule["scheduleRevision"],
                partId=key,
                plannedSeconds=120,
            )
            adjusted = await operator.send(
                "adjust_part", scheduleRevision=changed["scheduleRevision"], partId=key, deltaSeconds=60
            )
            assert next(part for part in self.state.schedule.parts if part.id == key).planned_seconds == 180
            started = await operator.send(
                "start_part", scheduleRevision=adjusted["scheduleRevision"], partId=key
            )
            assert self.state.live.active_part_title == ministry[0]["title"]
            await operator.send("navigate_week", target="next", error="blocked")
            await operator.send("reset_part", scheduleRevision=started["scheduleRevision"], partId=key)
            await operator.send("navigate_week", target="next")
            assert self.state.schedule.week_monday != schedule["weekMonday"]
            await operator.send("set_meeting_type", meetingType="weekend")
            assert self.state.schedule.meeting_type.value == "weekend"

        self.exercise(scenario)


def test_rejected_edit_rolls_back_implicit_pacing_window(tmp_path: Path):
    monday = date(2026, 12, 14)
    with closing(ProfileRepository(tmp_path / "timer.sqlite")) as store:
        request = TimerRequest(store.create("Test"), monday, monday, None, "E", 1800000000)
        plan = store.timer(request).plan
        assert plan and plan.window is None
        updated = replace(request, schedule=Schedule(Meeting(2, "19:00")), revision=plan.revision)
        edit = cmd.EditPart(next(plan.parts()).id, seconds=36000)
        rejected = store.timer(replace(updated, command=edit))
        assert rejected.error == "duration_budget"
        # A rejected edit cannot materialize a window outside the revision check.
        reloaded = store.timer(updated).plan
        assert reloaded and reloaded.window and reloaded.revision > plan.revision
