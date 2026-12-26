"""HTTP requests enter on asyncio. Only the session thread touches timer services."""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Callable
from concurrent.futures import Future
from contextlib import closing
from functools import partial
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING, cast

from PySide6.QtCore import QLocale, QObject, Signal, Slot

from solin.core.languages import resolve_locale
from solin.core.remote_control.features import DEFAULT_TIMER_REMOTE_FEATURE_FLAGS, TimerRemoteFeatureFlags
from solin.core.remote_control.timer.contracts import (
    CustomScheduleCatalogQuery,
    CustomScheduleCatalogWireSnapshot,
    TimerCommandError,
    TimerCommandErrorCode,
    TimerControlCapabilities,
    TimerRemoteCommand,
    TimerScheduleWireSnapshot,
)
from solin.core.remote_control.timer.http import (
    TimerPdfDownload,
    TimerRemoteDependencies,
    TimerRemoteHttpModule,
)
from solin.core.remote_control.timer.state import RemoteTimerStateStore, TimerCommandSession
from solin.core.tasks import Tasks

from ..meetings.weeks import MeetingWeeks
from ..timer.clock_output import ClockOutput
from ..timer.models import PartState
from ..timer.operations import TimerResult
from ..timer.report import ReportExporter
from ..timer.report_data import Labels, build_report
from ..timer.report_pdf import pdf_bytes
from ..timer.snapshots import CustomScheduleSnapshot, Plan, Reading
from ..timer.storage import CustomTimerStore
from .bridge import QtCommandBridge
from .timer_commands import outcome, translate
from .timer_snapshots import custom_schedule, live_snapshot, schedule_snapshot

if TYPE_CHECKING:
    from solin.core.remote_control.security import (
        InMemorySessionStore,
        LoginRateLimiter,
        RemoteControlCredentialsStore,
    )
    from solin.core.remote_control.server import LocalizationProvider

    from ..profiles.session import ProfileSession
    from ..timer.workspace import TimerWorkspace

type CommandReply = TimerCommandError | str | None
type CatalogReply = CustomScheduleCatalogWireSnapshot | TimerCommandError

_FAILED = TimerCommandError(TimerCommandErrorCode.FAILED, "The timer command could not be completed.")
_UNAVAILABLE = TimerCommandError(
    TimerCommandErrorCode.UNAVAILABLE, "The timer is unavailable.", retryable=True
)


def _pdf(
    filename: str, plan: Plan, reading: Reading, labels: Labels, language: str, stop: Event
) -> TimerPdfDownload | None:
    report = build_report(plan, reading, labels, language, stop)
    if report and not stop.is_set() and (content := pdf_bytes(report, stop)):
        return TimerPdfDownload(filename, content)
    return None


def _catalog(database: Path, profile_id: str, stop: Event) -> CatalogReply:
    schedules = []
    with closing(sqlite3.connect(database.absolute().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        store = CustomTimerStore(db, profile_id)
        for key, _, _ in store.catalog():
            if stop.is_set():
                return _UNAVAILABLE
            schedule = store.load_schedule(key)
            if schedule:
                schedules.append(custom_schedule(CustomScheduleSnapshot.capture(schedule)))
    return CustomScheduleCatalogWireSnapshot(tuple(schedules))


class RemoteTimerAdapter(QObject):
    snapshot_updated = Signal()
    idle = Signal()

    def __init__(
        self,
        session: ProfileSession,
        credentials: RemoteControlCredentialsStore,
        parent: QObject,
        *,
        flags: TimerRemoteFeatureFlags = DEFAULT_TIMER_REMOTE_FEATURE_FLAGS,
    ):
        super().__init__(parent)
        self._session = session
        self._weeks = cast(MeetingWeeks, session.meetingWeeks)
        workspace = cast("TimerWorkspace", session.timer)
        self._clock = cast(ClockOutput, workspace.clock)
        self._report = cast(ReportExporter, workspace.report)
        self._credentials = credentials
        self.feature_flags = flags
        self.state = RemoteTimerStateStore(
            schedule=TimerScheduleWireSnapshot.empty(
                week_monday=self._weeks.current.isoformat(),
                capabilities=TimerControlCapabilities.from_feature_flags(flags),
            ),
            hand_alert_policy=flags.hand_alert_policy,
        )
        self._tasks = Tasks(self, concurrency=2)
        self._tasks.idle.connect(self.idle)
        self._active = False
        self._stopped = False
        self._joined = False
        self._enabled: Callable[[], bool] = lambda: False
        self._pending: Future[CommandReply] | None = None
        self._catalog_pending: Future[CatalogReply] | None = None
        self._pdf_pending: Future[TimerPdfDownload | None] | None = None
        self._bridge = QtCommandBridge[TimerRemoteCommand, Future[CommandReply] | TimerCommandError](
            self._execute_command, lambda: _FAILED, self
        )
        self._catalog_bridge = QtCommandBridge[
            CustomScheduleCatalogQuery, Future[CatalogReply] | TimerCommandError
        ](self._request_catalog, lambda: _FAILED, self)
        self._pdf_bridge = QtCommandBridge[int, Future[TimerPdfDownload | None] | None](
            self._request_pdf, lambda: None, self
        )

    @property
    def running(self) -> bool:
        return not self._joined and self._tasks.running

    def set_active(self, active: bool) -> None:
        if self._stopped or active == self._active:
            return
        self._active = active
        timers = self._session.timers
        clock = self._clock
        if active:
            timers.received.connect(self._received)
            timers.parts.tick.connect(self._tick)
            clock.handAlertChanged.connect(self._hand_changed)
            self._refresh()
            if timers.plan is None or timers.error == "schedule_stale":
                timers.load()
        else:
            timers.received.disconnect(self._received)
            timers.parts.tick.disconnect(self._tick)
            clock.handAlertChanged.disconnect(self._hand_changed)
            timers.parts.set_demand("remote-timer", False)
            self.abort_pending_commands()

    def abort_pending_commands(self) -> None:
        for bridge in (self._bridge, self._catalog_bridge, self._pdf_bridge):
            bridge.abort_pending()
        self._tasks.close()
        if self._pending:
            self._pending.set_result(_FAILED)
            self._pending = None
        if self._catalog_pending:
            self._catalog_pending.set_result(_FAILED)
            self._catalog_pending = None
        if self._pdf_pending:
            self._pdf_pending.set_result(None)
            self._pdf_pending = None

    def stop(self) -> None:
        self.set_active(False)
        self._stopped = True

    def shutdown(self) -> None:
        if not self._joined:
            self.stop()
            self._tasks.shutdown()
            self._joined = True

    def build_http_module(
        self,
        *,
        sessions: InMemorySessionStore,
        rate_limiter: LoginRateLimiter,
        assets_directory: Path,
        shared_assets_directory: Path | None,
        localization_provider: LocalizationProvider,
        enabled_predicate: Callable[[], bool],
        theme_provider: Callable[[], str],
    ) -> TimerRemoteHttpModule:
        self.state.rotate_server_instance()
        self._enabled = enabled_predicate
        return TimerRemoteHttpModule(
            TimerRemoteDependencies(
                state=self.state,
                command_session=TimerCommandSession(self.state),
                credentials=self._credentials,
                sessions=sessions,
                rate_limiter=rate_limiter,
                assets_directory=assets_directory,
                shared_assets_directory=shared_assets_directory,
                command_handler=self._command,
                catalog_handler=self._get_catalog,
                pdf_handler=self._download,
                localization_provider=localization_provider,
                enabled_predicate=enabled_predicate,
                theme_provider=theme_provider,
                profile_id=self._session.profile_id,
                profile_name=lambda: self._session.profile_name,
            )
        )

    def on_language_changed(self) -> None:
        if self._active:
            self._refresh()

    def _language(self) -> str:
        return resolve_locale(self._session.settings.data.options.language or QLocale.system().name())

    @Slot()
    def _hand_changed(self) -> None:
        if self.state.update_hand_alert(self._clock.hand_alert):
            self.snapshot_updated.emit()

    def _refresh(self) -> None:
        timers = self._session.timers
        before = self.state.snapshot()
        self.state.update_hand_alert(self._clock.hand_alert)
        plan, reading = timers.plan, timers.parts.sample()
        if plan and reading:
            schedule = schedule_snapshot(
                plan, self._weeks.current, QLocale(self._language()), self.feature_flags
            )
            self.state.update_snapshots(schedule, live_snapshot(plan, reading.timer, schedule))
            # Clients advance a running clock locally. Only a stopped result needs a wakeup.
            timers.parts.set_demand("remote-timer", reading.timer.state is PartState.STOPPED)
        if self.state.snapshot() is not before:
            self.snapshot_updated.emit()

    @Slot(object)
    def _tick(self, reading: Reading) -> None:
        timers = self._session.timers
        if timers.busy or reading.timer.active or self.state.live.state is not PartState.STOPPED:
            return
        if timers.plan:
            timers.parts.set_demand("remote-timer", False)
            self.state.update_live(live_snapshot(timers.plan, reading.timer, self.state.schedule))
            self.snapshot_updated.emit()

    async def _command(self, command: TimerRemoteCommand) -> CommandReply:
        reply = await self._bridge.execute(command)
        if isinstance(reply, Future):
            return await asyncio.shield(asyncio.wrap_future(reply))
        return reply or _FAILED

    def _execute_command(self, command: TimerRemoteCommand) -> Future[CommandReply] | TimerCommandError:
        timers = self._session.timers
        if not self._active or not self._enabled() or timers.busy or not timers.plan:
            return _UNAVAILABLE
        if error := self.state.validate_command_preconditions(command):
            return error
        action = translate(command, timers.plan)
        if isinstance(action, TimerCommandError):
            return action
        pending = self._pending = Future[CommandReply]()
        if not timers.execute(action):
            self._pending = None
            return _UNAVAILABLE
        return pending

    @Slot(object)
    def _received(self, result: TimerResult) -> None:
        pending, self._pending = self._pending, None
        if result.plan:
            self._refresh()
        if pending:
            pending.set_result(outcome(result))
            if result.error == "schedule_stale":
                self._session.timers.load()

    async def _get_catalog(self, query: CustomScheduleCatalogQuery) -> CatalogReply:
        reply = await self._catalog_bridge.execute(query)
        if isinstance(reply, Future):
            return await asyncio.shield(asyncio.wrap_future(reply))
        return reply or _FAILED

    def _request_catalog(
        self, _query: CustomScheduleCatalogQuery
    ) -> Future[CatalogReply] | TimerCommandError:
        if not self._active or not self._enabled() or not self.feature_flags.allow_custom_schedules:
            return _UNAVAILABLE
        if self._catalog_pending:
            return self._catalog_pending
        pending = self._catalog_pending = Future[CatalogReply]()
        job = partial(_catalog, self._session.storage.database, self._session.profile_id)
        self._tasks.start(job, self._finish_catalog)
        return pending

    def _finish_catalog(self, reply: CatalogReply | None) -> None:
        if self._catalog_pending:
            self._catalog_pending.set_result(reply or _FAILED)
            self._catalog_pending = None

    async def _download(self, revision: int) -> TimerPdfDownload | None:
        reply = await self._pdf_bridge.execute(revision)
        if reply:
            return await asyncio.shield(asyncio.wrap_future(reply))
        return None

    def _request_pdf(self, revision: int) -> Future[TimerPdfDownload | None] | None:
        timers = self._session.timers
        plan, reading = timers.plan, timers.parts.sample()
        if (
            not self._active
            or not self._enabled()
            or self._pdf_pending
            or not plan
            or not reading
            or timers.busy
            or timers.error == "schedule_stale"
            or revision != self.state.schedule_revision
            or not self.state.schedule.capabilities.can_export_pdf
        ):
            return None
        filename = self._report.suggestedFilename()
        job = partial(_pdf, filename, plan, reading, Labels.capture(plan), self._language())
        pending = self._pdf_pending = Future[TimerPdfDownload | None]()
        self._tasks.start(job, partial(self._finish_pdf, revision))
        return pending

    def _finish_pdf(self, revision: int, result: TimerPdfDownload | None) -> None:
        if self._pdf_pending:
            self._pdf_pending.set_result(result if self.state.schedule_revision == revision else None)
            self._pdf_pending = None
