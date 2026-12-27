"""Profile-scoped meeting host. The owner thread publishes state and owns all settings writes.

Meeting startup and teardown run serially on a worker. The operator selects private
video slots independently of the program output. Only an explicit stage command
allows the participants to publish microphone audio.
"""

from __future__ import annotations

import json
import logging
import socket
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import Future
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot

from solin.core.diagnostics import report
from solin.core.hub.binaries import Helper, find_bridge, find_helper
from solin.core.hub.http import HubError
from solin.core.hub.processes import ProcessState, SupervisedProcess
from solin.core.hub.settings import HubServer, resolve_hub
from solin.core.hub.tunnel import HubTunnel, TunnelState
from solin.core.media.protocol import MeetingOutputSettings
from solin.core.tasks import Tasks

from .devices import DeviceRegistry
from .galene_client import PROGRAM_USERNAME
from .galene_config import TurnServer
from .galene_server import GaleneServer
from .hub_client import CodeState, HubClient, new_secret
from .links import UNSCHEDULED, LinkMode, LinksState, ScheduledMeeting, clean_password
from .participant_video import SLOT_COUNT, bridge_ports_argument, valid_slot
from .runtime import MeetingRuntime, MeetingRuntimeConfig
from .settings import HostedMeetingSettingsStore, MeetingQuality
from .tokens import OBSERVE, PRESENT, new_group_key, sign_token

log = logging.getLogger(__name__)

HALL_LISTENER_USERNAME = "Solin hall"
_LONG_TOKEN_TTL = 24 * 3600
_AUTO_START_TICK_MS = 30_000
_OUTPUT_RETRY_MS = 5_000  # the program output failed to start: try again
_HUB_SYNC_DELAY_MS = 300  # changes come in bursts (a dialog saves, then the list refreshes)
# Solin restarted after the count time: give people a moment to reconnect first.
_LATE_COUNT_DELAY = timedelta(minutes=2)

# An assignment may outlive many publications from the same device.
type Publication = tuple[str, str, str]  # device, Galene client, stream
type AdmissionRows = tuple[dict[str, object], ...]


class AdmissionStore(Protocol):
    """Worker-only access to one profile's recovery record."""

    def load(self, code: str) -> AdmissionRows: ...
    def save(self, code: str, rows: AdmissionRows) -> None: ...
    def clear(self) -> None: ...


class _AdmissionWriter:
    """One in-flight write and at most one pending replacement for this runtime."""

    def __init__(self, store: AdmissionStore, code: str) -> None:
        self._store = store
        self._code = code
        self._changed = threading.Condition()
        self._pending: AdmissionRows | None = None
        self._closed = False
        self._thread = threading.Thread(target=self._run, name="room-admissions")
        self._thread.start()

    def submit(self, rows: list[dict[str, object]]) -> None:
        snapshot = tuple(row.copy() for row in rows)
        with self._changed:
            if not self._closed:
                self._pending = snapshot
                self._changed.notify()

    def _run(self) -> None:
        saved: AdmissionRows | None = None
        while True:
            with self._changed:
                self._changed.wait_for(lambda: self._closed or self._pending is not None)
                rows, self._pending = self._pending, None
                if rows is None:
                    return
            if rows == saved:
                continue
            try:
                self._store.save(self._code, rows)
                saved = rows
            except Exception:  # noqa: BLE001 - keep accepting newer snapshots after a storage failure
                log.warning("Could not save room admissions", exc_info=True)
                saved = None
                # Never deliberately retain a prior grant after a failed revocation.
                try:
                    self._store.clear()
                except Exception:  # noqa: BLE001 - the store may be unavailable
                    log.warning("Could not invalidate room admissions", exc_info=True)

    def close(self) -> None:
        with self._changed:
            self._closed = True
            self._changed.notify()
        self._thread.join()


def free_udp_port() -> int:
    """A loopback UDP port nobody uses right now (the hall echo reference)."""

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class MeetingState(StrEnum):
    IDLE = "idle"
    STARTING = "starting"
    LIVE = "live"
    ENDING = "ending"
    FAILED = "failed"


@dataclass(slots=True)
class MeetingInfo:
    state: MeetingState = MeetingState.IDLE
    slug: str = ""  # the code in use (or offered next)
    password: str = ""
    invitation_url: str = ""
    lan_url: str = ""
    stage_url: str = ""
    moderator_url: str = ""
    link_scope: str = "lan"  # lan (this network only) / hub (from anywhere) / pending (server code coming)
    server: str = ""  # the meeting server's address ("" = none)
    link_mode: str = LinkMode.SAME.value
    meeting_id: str = ""  # the scheduled meeting this link belongs to
    starts_at: str = ""  # ISO; empty for an unscheduled meeting
    count_at: str = ""  # ISO; when the official count is taken
    official_count: dict[str, Any] | None = None
    auto_started: bool = False
    upcoming: list[dict[str, Any]] = field(default_factory=list)
    low_on_codes: bool = False
    devices: list[dict[str, Any]] = field(default_factory=list)
    hub_error: str = ""  # why the server has not answered ("" = it has)
    output: str = "idle"  # program output: idle/starting/live/reconnecting/failed
    tunnel: str = "off"  # off/connecting/online/refused/failed
    galene: str = "stopped"
    commenter_audio: str = "stopped"
    participant_video: dict[int, str] = field(default_factory=dict)  # slot → part-holder name
    error: str = ""
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "state": self.state.value,
            "slug": self.slug,
            "code": self.slug,
            "password": self.password,
            "invitationUrl": self.invitation_url,
            "lanUrl": self.lan_url,
            "stageUrl": self.stage_url,
            "moderatorUrl": self.moderator_url,
            "linkScope": self.link_scope,
            "linkMode": self.link_mode,
            "meetingId": self.meeting_id,
            "startsAt": self.starts_at,
            "countAt": self.count_at,
            "officialCount": dict(self.official_count) if self.official_count else None,
            "autoStarted": self.auto_started,
            "upcoming": [dict(m) for m in self.upcoming],
            "lowOnCodes": self.low_on_codes,
            "devices": [dict(d) for d in self.devices],
            "hubError": self.hub_error,
            "server": self.server,
            "output": self.output,
            "tunnel": self.tunnel,
            "galene": self.galene,
            "commenterAudio": self.commenter_audio,
            "participantVideo": {str(slot): user for slot, user in sorted(self.participant_video.items())},
            "error": self.error,
            "warnings": list(self.warnings),
        }


def lan_address() -> str:
    """The LAN IPv4 address other devices on the hall network can reach."""

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))  # no traffic is sent (TEST-NET-1)
            return str(probe.getsockname()[0])
    except OSError:
        return "127.0.0.1"


class HostedMeetingService(QObject):
    info_changed = Signal(object)  # dict (MeetingInfo.as_dict)
    snapshot_changed = Signal(object)  # dict (MeetingCore.snapshot)
    auto_started = Signal(object)  # dict (the scheduled meeting that opened by itself)
    official_count_taken = Signal(object)  # dict {"people", "devices", "at"}
    levels_changed = Signal(object)  # dict {"hall", "program", "gain"} in dB; {} when no meeting
    output_requested = Signal(MeetingOutputSettings)
    output_stop_requested = Signal()
    slot_ready_changed = Signal(int, bool)
    stage_rejected = Signal()
    idle = Signal()
    _call_on_main = Signal(object)

    def __init__(
        self,
        settings: HostedMeetingSettingsStore,
        data_dir: Path,
        *,
        admissions: AdmissionStore,
        page_texts: Callable[[str, str], Mapping[str, str]],
        auto_start: bool = False,
        clock: Callable[[], datetime] | None = None,
        hub_client: Callable[[HubServer], HubClient] = HubClient,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._settings = settings
        self._admissions = admissions
        self._page_texts = page_texts
        self._writer: _AdmissionWriter | None = None
        self._data_dir = Path(data_dir) / "hosted_meeting"
        self._clock = clock or (lambda: datetime.now().astimezone())
        self._lifecycle = Tasks(self, concurrency=1)
        self._hub_tasks = Tasks(self, concurrency=1)
        self._lifecycle.idle.connect(self._check_idle)
        self._hub_tasks.idle.connect(self._check_idle)
        self._shutdown = False
        self._cancelled = threading.Event()
        self._streams: dict[int, tuple[str, str, str]] = {}
        self._ready: dict[int, Publication] = {}
        self._retired: dict[int, Publication] = {}
        self._preview_generation = 0
        self._galene: GaleneServer | None = None
        self._runtime: MeetingRuntime | None = None
        self._tunnel: HubTunnel | None = None
        self._receiver: SupervisedProcess | None = None
        self._echo_port = 0  # hall echo reference: receive → publish, on 127.0.0.1 (0 = off)
        self._group_key = b""
        self._snapshot: dict[str, Any] = {}
        self._meeting: ScheduledMeeting | None = None  # the scheduled meeting running now
        self._code = ""
        self._password = ""
        self._handled: set[str] = set()  # meetings opened (by hand or automatically) or ended
        self._count_timer = QTimer(self)
        self._count_timer.setSingleShot(True)
        self._count_timer.timeout.connect(self._take_official_count)
        self._output_active = False
        self._output_retry = QTimer(self)
        self._output_retry.setSingleShot(True)
        self._output_retry.setInterval(_OUTPUT_RETRY_MS)
        self._output_retry.timeout.connect(self._request_output)
        self._call_on_main.connect(self._run_on_main, Qt.ConnectionType.QueuedConnection)
        # Talking to the meeting server: one exchange at a time; the last state it accepted.
        self._hub_client = hub_client
        self._hub_synced: tuple[str, list[CodeState]] | None = None
        self._closed = False
        self._hub_request: threading.Event | None = None
        self._hub_again = False
        self._hub_timer = QTimer(self)
        self._hub_timer.setSingleShot(True)
        self._hub_timer.setInterval(_HUB_SYNC_DELAY_MS)
        self._hub_timer.timeout.connect(self._sync_hub_codes)
        self._info = MeetingInfo()
        self._auto_timer: QTimer | None = None
        if auto_start:
            self._auto_timer = QTimer(self)
            self._auto_timer.setInterval(_AUTO_START_TICK_MS)
            self._auto_timer.timeout.connect(self.check_schedule)
        self.refresh_links()

    # ── state ─────────────────────────────────────────────────────────────

    @property
    def info(self) -> dict[str, Any]:
        return self._info.as_dict()

    @property
    def snapshot(self) -> dict[str, Any]:
        return dict(self._snapshot)

    @property
    def state(self) -> MeetingState:
        return self._info.state

    @staticmethod
    def available() -> bool:
        return find_helper(Helper.GALENE) is not None and find_bridge() is not None

    def is_active(self) -> bool:
        return self.state in (MeetingState.STARTING, MeetingState.LIVE, MeetingState.ENDING)

    # ── links ─────────────────────────────────────────────────────────────

    def _origin(self, hub: HubServer | None) -> tuple[str, str]:
        """(public origin, LAN origin)."""

        lan = f"http://{lan_address()}:{self._settings.web_port()}"
        return (hub.public_origin if hub else lan), lan

    def _prepared_links(self) -> LinksState:
        """The stored links, topped up to four weeks ahead (and saved if that changed them)."""

        mode = self._settings.link_mode()
        state = self._settings.links()
        updated = state.top_up(
            self._settings.schedule(), self._clock(), with_links=mode is LinkMode.PER_MEETING
        )
        if mode is LinkMode.SAME:
            updated = updated.with_permanent()
        if updated != state:
            self._settings.set_links(updated)
        return updated

    def _link_fields(self, code: str, password: str, *, use_hub: bool = True) -> dict[str, Any]:
        """The links for a code: on the server once it issued the code, on this network until then."""

        hub = resolve_hub()
        public, lan = self._origin(hub if use_hub else None)
        issued = use_hub and hub is not None and bool(code) and self._settings.links().issued(code)
        origin = public if issued else lan
        scope = "hub" if issued else "pending" if use_hub and hub is not None and code else "lan"
        server = hub.domain if hub is not None else ""
        if not code:
            return {
                "slug": "",
                "password": "",
                "invitation_url": "",
                "lan_url": "",
                "stage_url": "",
                "moderator_url": "",
                "link_scope": scope,
                "server": server,
            }
        return {
            "slug": code,
            "password": password,
            "invitation_url": f"{origin}/{code}",
            "lan_url": f"{lan}/{code}",
            "stage_url": f"{origin}/{code}/s",
            "moderator_url": f"{origin}/{code}/m",
            "link_scope": scope,
            "server": server,
        }

    def _idle_fields(self) -> dict[str, Any]:
        """What the console shows before a meeting: the link to share, the meetings ahead."""

        state = self._prepared_links()
        mode = self._settings.link_mode()
        now = self._clock()
        origin, lan = self._origin(resolve_hub())
        upcoming = []
        for meeting in state.upcoming(now):
            code = (
                meeting.code
                if mode is LinkMode.PER_MEETING
                else (state.permanent.code if state.permanent else "")
            )
            password = (
                meeting.password
                if mode is LinkMode.PER_MEETING
                else (state.permanent.password if state.permanent else "")
            )
            upcoming.append(
                {
                    "id": meeting.id,
                    "kind": meeting.kind,
                    "startsAt": meeting.starts_at.isoformat(),
                    "code": code,
                    "password": password,
                    "url": (f"{origin if state.issued(code) else lan}/{code}" if code else ""),
                    "cancelled": meeting.cancelled,
                    "moved": meeting.moved,
                    "open": meeting.in_window(now),
                    "running": meeting.id == self._info.meeting_id and self.is_active(),
                }
            )
        if mode is LinkMode.SAME and state.permanent is not None:
            code, password = state.permanent.code, state.permanent.password
        else:
            following = next((m for m in state.upcoming(now) if not m.cancelled and m.code), None)
            code, password = (following.code, following.password) if following else ("", "")
        fields = self._link_fields(code, password)
        fields.update(
            link_mode=mode.value,
            upcoming=upcoming,
            low_on_codes=mode is LinkMode.PER_MEETING and state.low_on_codes(self._settings.schedule(), now),
            devices=self._device_rows(),
        )
        return fields

    def _device_rows(self) -> list[dict[str, Any]]:
        registry = DeviceRegistry.from_json(self._settings.devices())
        return [
            {"device": d.device_id, "name": d.name, "role": d.role.value, "lastSeen": d.last_seen}
            for d in registry.all(time.time())
        ]

    def _hosting_enabled(self) -> bool:
        return not self._closed and self._settings.enabled()

    def _stop_link_updates(self) -> None:
        if self._auto_timer is not None:
            self._auto_timer.stop()
        self._hub_timer.stop()
        self._hub_again = False
        if self._hub_request is not None:
            self._hub_request.set()

    @Slot()
    def refresh_links(self) -> None:
        """Show the current links after a settings or schedule change; a running meeting keeps its own."""

        if not self._hosting_enabled():
            self._stop_link_updates()
            if self.state in (MeetingState.STARTING, MeetingState.LIVE):
                self.end_meeting()
            return
        if self._auto_timer is not None and not self._auto_timer.isActive():
            self._auto_timer.start()
            QTimer.singleShot(0, self, self.check_schedule)
        fields = self._idle_fields()
        if self.is_active():
            # Keep the running meeting's link; refresh only the list of meetings ahead.
            fields = {key: fields[key] for key in ("upcoming", "low_on_codes", "devices", "link_mode")}
        self._update(**fields)
        if self._hosting_enabled():
            self._hub_timer.start()

    # ── the meeting server ────────────────────────────────────────────────

    def _active_codes(self, state: LinksState) -> dict[str, tuple[str, str]]:
        """The codes that lead to a meeting now: {code: (start, kind)}.

        The server's waiting page counts down to the start and names the kind of meeting.
        """

        now = self._clock()
        active: dict[str, tuple[str, str]] = {}
        if self._settings.link_mode() is LinkMode.SAME:
            if state.permanent is not None:
                following = next((m for m in state.upcoming(now) if not m.cancelled), None)
                active[state.permanent.code] = (
                    (following.starts_at.isoformat(), following.kind) if following else ("", "")
                )
        else:
            for meeting in state.meetings:
                if meeting.code:
                    active[meeting.code] = (
                        meeting.starts_at.isoformat() if meeting.scheduled else "",
                        meeting.kind,
                    )
        if self.is_active() and self._code:
            active.setdefault(self._code, ("", self._running_kind(state)))
        return active

    def _running_kind(self, state: LinksState) -> str:
        return next((m.kind for m in state.meetings if m.id == self._info.meeting_id), "")

    def _sync_hub_codes(self) -> None:
        """Exchange local codes for the server's, then keep the server's view of our codes current.

        One exchange at a time, on a worker thread; results are applied on the Qt thread.
        The running meeting keeps its code even if it is still a local one.
        """

        if not self._hosting_enabled():
            return
        hub = resolve_hub()
        if hub is None:
            if self._info.hub_error:
                self._update(hub_error="")
            return
        if self._hub_request is not None:
            self._hub_again = True
            return
        state = self._settings.links()
        active = self._active_codes(state)
        running = self._code if self.is_active() else ""
        pending = [code for code in active if not state.issued(code) and code != running]
        title = self._settings.hall_name()
        states = []
        for code, secret in sorted(state.secrets.items()):
            starts_at, kind = active.get(code, ("", ""))
            states.append(CodeState(code, secret, starts_at, code in active, title=title, kind=kind))
        if not pending and self._hub_synced == (hub.domain, states):
            return
        cancelled = self._hub_request = threading.Event()
        client = self._hub_client(hub)

        def work() -> None:
            issued: list[tuple[str, str, str]] = []
            rejected: set[str] = set()
            error = ""
            try:
                for local in pending:
                    if cancelled.is_set():
                        break
                    secret = new_secret()
                    starts_at, kind = active[local]
                    issued.append(
                        (local, client.create_code(secret, starts_at, title=title, kind=kind), secret)
                    )
                if not pending and not cancelled.is_set():
                    rejected = client.sync_codes(states)
            except HubError as failure:
                error = str(failure)
            self._main(
                lambda: self._hub_done(hub.domain, states, issued, rejected, error, synced=not pending)
            )

        self._hub_tasks.start(lambda _: work(), lambda _: None)

    def _hub_done(
        self,
        domain: str,
        states: list[CodeState],
        issued: list[tuple[str, str, str]],
        rejected: set[str],
        error: str,
        *,
        synced: bool,
    ) -> None:
        request, self._hub_request = self._hub_request, None
        again, self._hub_again = self._hub_again, False
        if not self._hosting_enabled():
            return
        hub = resolve_hub()
        if hub is None or hub.domain != domain:
            self.refresh_links()
            return
        if request is not None and request.is_set():
            # Hosting was disabled and re-enabled before the previous request returned.
            if again:
                self.refresh_links()
            return
        before = self._settings.links()
        state = before
        for local, code, secret in issued:
            if self.is_active() and local == self._code:
                continue
            if local in state.codes_in_use() - set(state.retired):  # not renewed meanwhile
                state = state.issue(local, code, secret)
        if rejected:
            # The server does not know these as ours (e.g. it lost its registry): they get new codes.
            log.info("meeting server: %d code(s) not known as ours; getting new ones", len(rejected))
            state = state.forget_secrets(rejected)
        if state != before:
            self._settings.set_links(state)
        if synced and not error and not rejected:
            self._hub_synced = (domain, states)
        self._update(hub_error=error)
        if (state != before or again) and not error:
            self.refresh_links()

    def _issue_for_start(self, hub: HubServer, local: str) -> tuple[str, str]:
        """Exchange a pending code without blocking the worker on the Qt event loop."""
        state = self._settings.links()
        if state.issued(local):
            return local, state.secrets[local]
        secret = new_secret()
        try:
            code = self._hub_client(hub).create_code(
                secret, self._info.starts_at, title=self._settings.hall_name(), kind=self._running_kind(state)
            )
        except HubError as error:
            self._post_warning(f"No public link: {error}. The meeting is reachable on this network only.")
            self._post(lambda: self._update(**self._link_fields(local, self._password, use_hub=False)))
            return local, ""

        def apply() -> None:
            self._code = code
            self._settings.set_links(self._settings.links().issue(local, code, secret))
            self._update(**self._link_fields(code, self._password))
            self.refresh_links()

        self._post(apply)
        return code, secret

    def new_link(self, meeting_id: str = "") -> bool:
        """Replace a link (and its password); every approved stage/moderator device is forgotten.

        Same-link mode: the permanent link, never during a meeting. Per-meeting mode: one
        meeting's link; the running meeting's link only after it has ended.
        """

        now = self._clock()
        state = self._prepared_links()
        if self._settings.link_mode() is LinkMode.SAME:
            if self.is_active():
                return False
            state = state.new_permanent(now)
        else:
            if state.find(meeting_id) is None or (self.is_active() and meeting_id == self._info.meeting_id):
                return False
            state = state.renew(meeting_id, now)
        self._settings.set_links(state)
        self._forget_devices()
        self.refresh_links()
        return True

    def renew_upcoming(self) -> bool:
        """Per-meeting mode: new links for every meeting ahead (skipping the running one)."""

        if self._settings.link_mode() is not LinkMode.PER_MEETING:
            return False
        skip = self._info.meeting_id if self.is_active() else ""
        self._settings.set_links(self._prepared_links().renew_upcoming(self._clock(), skip=skip))
        self._forget_devices()
        self.refresh_links()
        return True

    def set_password(self, password: str, meeting_id: str = "") -> bool:
        """Change only the password (the code and approved devices stay)."""

        cleaned = clean_password(password)
        if cleaned is None or self.state in (MeetingState.STARTING, MeetingState.ENDING):
            return False
        state = self._prepared_links()
        if self._settings.link_mode() is LinkMode.SAME:
            state = state.set_permanent_password(cleaned)
            running = self.is_active()
        else:
            if state.find(meeting_id) is None:
                return False
            state = state.set_meeting_password(meeting_id, cleaned)
            running = self.is_active() and meeting_id == self._info.meeting_id
        self._settings.set_links(state)
        if running:
            self._password = cleaned
            self._command("set_password", cleaned)
            self._update(password=cleaned)
        self.refresh_links()
        return True

    def move_meeting(self, meeting_id: str, starts_at: datetime) -> bool:
        if starts_at.tzinfo is None or (self.is_active() and meeting_id == self._info.meeting_id):
            return False
        state = self._prepared_links()
        if state.find(meeting_id) is None:
            return False
        self._settings.set_links(state.move(meeting_id, starts_at))
        self.refresh_links()
        return True

    def set_meeting_cancelled(self, meeting_id: str, cancelled: bool) -> bool:
        if self.is_active() and meeting_id == self._info.meeting_id:
            return False
        state = self._prepared_links()
        if state.find(meeting_id) is None:
            return False
        self._settings.set_links(state.set_cancelled(meeting_id, cancelled))
        self.refresh_links()
        return True

    def add_meeting(self, starts_at: datetime) -> str:
        """A one-off meeting (a special talk, the Memorial)."""

        if starts_at.tzinfo is None:
            return ""
        per_meeting = self._settings.link_mode() is LinkMode.PER_MEETING
        state, meeting_id = self._prepared_links().add_meeting(starts_at, with_link=per_meeting)
        self._settings.set_links(state)
        self.refresh_links()
        return meeting_id

    def remove_meeting(self, meeting_id: str) -> bool:
        """Remove a one-off meeting (weekly meetings are cancelled instead)."""

        state = self._prepared_links()
        meeting = state.find(meeting_id)
        if (
            meeting is None
            or meeting.kind in ("midweek", "weekend")
            or (self.is_active() and meeting_id == self._info.meeting_id)
        ):
            return False
        self._settings.set_links(state.remove_meeting(meeting_id, self._clock()))
        self.refresh_links()
        return True

    def _forget_devices(self) -> None:
        runtime = self._runtime
        if runtime is not None and runtime.running:
            self._command("forget_all_devices")
        self._settings.set_devices([])

    # ── stage and moderator devices ───────────────────────────────────────

    def approve_staff(self, device: str) -> None:
        self._command("approve_staff", device)

    def refuse_staff(self, device: str) -> None:
        self._command("refuse_staff", device)

    def remove_device(self, device: str) -> None:
        runtime = self._runtime
        if runtime is not None and runtime.running:
            self._command("remove_device", device)
            return
        registry = DeviceRegistry.from_json(self._settings.devices())
        if registry.remove(device):
            self._settings.set_devices(registry.to_json())
            self._update(devices=self._device_rows())

    def _on_devices(self, devices: list[dict[str, Any]]) -> None:
        self._settings.set_devices(devices)
        self._update(devices=self._device_rows())

    # ── the schedule ──────────────────────────────────────────────────────

    def check_schedule(self) -> None:
        """Every 30 s: keep four weeks of links ready; open a scheduled meeting when its window opens."""

        if not self._hosting_enabled():
            return
        if not self.is_active():
            self.refresh_links()
        else:
            self._hub_timer.start()
        if self._auto_timer is None or self.is_active():
            return
        meeting = self._prepared_links().in_window(self._clock())
        if meeting is None or not meeting.scheduled or meeting.id in self._handled:
            return
        if self.start_meeting(meeting.id, auto=True):
            self.auto_started.emit(
                {"id": meeting.id, "kind": meeting.kind, "startsAt": meeting.starts_at.isoformat()}
            )

    def _update(self, **changes: Any) -> None:
        for key, value in changes.items():
            setattr(self._info, key, value)
        self.info_changed.emit(self.info)

    def _warn(self, message: str) -> None:
        if message not in self._info.warnings:
            self._update(warnings=[*self._info.warnings, message])

    @Slot(object)
    def _run_on_main(self, fn: Callable[[], None]) -> None:
        if not self._closed:
            fn()

    def _main(self, fn: Callable[[], None]) -> None:
        if not self._closed:
            self._call_on_main.emit(fn)

    def _post(self, fn: Callable[[], None]) -> None:
        """Discard session callbacks queued before cancellation."""
        cancelled = self._cancelled

        def deliver() -> None:
            if not cancelled.is_set():
                fn()

        self._main(deliver)

    def _post_warning(self, message: str) -> None:
        self._post(lambda: self._warn(message))

    # ── lifecycle ─────────────────────────────────────────────────────────

    def _choose_meeting(self, meeting_id: str = "") -> tuple[ScheduledMeeting | None, str, str]:
        """The meeting to open and the code and password to use.

        ``meeting_id``: that upcoming meeting, opened early; otherwise the scheduled meeting
        open now (if any).
        """

        now = self._clock()
        state = self._prepared_links()
        meeting = state.find(meeting_id) if meeting_id else state.in_window(now)
        if self._settings.link_mode() is LinkMode.SAME:
            assert state.permanent is not None
            return meeting, state.permanent.code, state.permanent.password
        if meeting is not None and meeting.code:
            return meeting, meeting.code, meeting.password
        # Nothing scheduled now: an unscheduled meeting with its own link.
        state, meeting_id = state.add_meeting(now, with_link=True, kind=UNSCHEDULED)
        self._settings.set_links(state)
        created = state.find(meeting_id)
        assert created is not None
        return created, created.code, created.password

    def start_meeting(self, meeting_id: str = "", *, auto: bool = False) -> bool:
        """Open the meeting due now, or ``meeting_id`` (an upcoming one) ahead of its time."""

        if not self._hosting_enabled():
            return False
        if self.is_active() or (auto and self._auto_timer is None) or not self.available():
            return False
        if meeting_id:
            chosen = self._prepared_links().find(meeting_id)
            if chosen is None or chosen.cancelled:
                return False
        meeting, code, password = self._choose_meeting(meeting_id)
        self._meeting, self._code, self._password = meeting, code, password
        if meeting is not None:
            self._handled.add(meeting.id)
        scheduled = meeting is not None and meeting.scheduled
        self._cancelled = threading.Event()
        self._info = MeetingInfo(
            state=MeetingState.STARTING,
            **self._link_fields(code, password),
            meeting_id=meeting.id if meeting else "",
            auto_started=auto,
            starts_at=meeting.starts_at.isoformat() if scheduled and meeting else "",
            count_at=meeting.count_at.isoformat() if scheduled and meeting else "",
        )
        self._lifecycle.start(lambda _: self._start_worker(), lambda _: None)
        self.refresh_links()
        return True

    def _started(self) -> None:
        if self._meeting is not None and self._meeting.scheduled:
            self._schedule_count(self._meeting)
        self._update(state=MeetingState.LIVE)
        self._request_output()

    def _schedule_count(self, meeting: ScheduledMeeting) -> None:
        now = self._clock()
        count_at = meeting.count_at
        if count_at <= now:
            if now >= meeting.closes_at:
                return
            count_at = now + _LATE_COUNT_DELAY
        # A manually opened future meeting can be more than one Qt timer interval away.
        self._count_timer.start(min(2**31 - 1, max(0, int((count_at - now).total_seconds() * 1000))))

    def _take_official_count(self) -> None:
        runtime = self._runtime
        if runtime is None or not runtime.running or self.state is not MeetingState.LIVE:
            return
        if self._meeting and self._clock() < self._meeting.count_at:
            self._schedule_count(self._meeting)
            return
        try:
            future = runtime.command("take_official_count", self._clock().isoformat(timespec="minutes"))
        except RuntimeError:
            log.warning("Meeting closed before the official count")
            return

        def done(f: Future[Any]) -> None:
            if f.cancelled():
                return
            if f.exception() is not None:
                log.warning("official count failed: %s", f.exception())
                return
            result = f.result()

            def publish() -> None:
                if self._runtime is not runtime:
                    return
                self._update(official_count=result)
                self.official_count_taken.emit(result)

            self._post(publish)

        future.add_done_callback(done)

    def _start_worker(self) -> None:
        try:
            self._start_services()
        except Exception as error:  # noqa: BLE001 - reported to the operator
            log.exception("could not start the hosted meeting")
            self._stop_services()
            message = str(error) or type(error).__name__
            self._post(lambda: self._failed(message))

    def _failed(self, message: str) -> None:
        self._cancelled.set()
        self._clear_preview()
        if self._closed or self.state is not MeetingState.STARTING:
            return
        self._update(
            state=MeetingState.FAILED,
            error=message,
            galene="stopped",
            tunnel="off",
            commenter_audio="stopped",
        )

    def _load_admitted(self, code: str) -> AdmissionRows:
        try:
            return self._admissions.load(code)
        except Exception:  # noqa: BLE001 - an unavailable recovery store must never grant entry
            log.warning("Could not load room admissions", exc_info=True)
            return ()

    def _start_services(self) -> None:
        if self._cancelled.is_set():
            return
        settings = self._settings
        hub = resolve_hub()
        slug, secret = self._issue_for_start(hub, self._code) if hub else (self._code, "")
        if self._cancelled.is_set():
            return
        turn: TurnServer | None = None
        if hub is not None and secret:
            try:
                credentials = self._hub_client(hub).turn_credentials(slug, secret)
                if credentials is not None:
                    turn = TurnServer(
                        urls=credentials.urls,
                        secret=credentials.credential,
                        username=credentials.username,
                        credential_type="",
                    )
            except HubError as error:
                # The public link does not depend on it: attendees whose network allows a direct
                # connection still join; the others need the relay.
                self._post_warning(f"No TURN relay: {error}. Some attendees' networks may not connect.")
        cancelled = self._cancelled
        if cancelled.is_set():
            return

        def galene_state(state: ProcessState, detail: str) -> None:
            if not cancelled.is_set():
                self._post(lambda: self._on_galene_state(state, detail))

        self._galene = GaleneServer(self._data_dir / "galene", on_state=galene_state)
        self._galene.start(turn=turn)
        if cancelled.is_set():
            return
        title = settings.hall_name() or "Meeting"
        self._group_key = new_group_key()
        self._galene.layout.clear_groups()
        self._galene.layout.write_group(slug, self._group_key, display_name=title)

        port = settings.web_port()
        # Hall echo cancellation needs a hall feed to clean and the bridge's reference port.
        self._echo_port = (
            free_udp_port()
            if settings.echo_cancellation() and settings.hall_feed().get("mode") != "none"
            else 0
        )
        admitted = self._load_admitted(slug)
        if cancelled.is_set():
            return
        self._writer = _AdmissionWriter(self._admissions, slug)
        self._runtime = MeetingRuntime(
            MeetingRuntimeConfig(
                slug=slug,
                title=title,
                group_key=self._group_key,
                galene_port=self._galene.port,
                web_port=port,
                page_texts=self._page_texts,
                bind_host="0.0.0.0",
                password=self._password,
                starts_at=self._info.starts_at,
                devices=tuple(settings.devices()),
                admitted=admitted,
                hall_echo_cancelled=bool(self._echo_port),
            ),
            on_snapshot=lambda rows: (
                self._post(lambda: self._on_snapshot(rows)) if not cancelled.is_set() else None
            ),
            on_devices=lambda rows: (
                self._post(lambda: self._on_devices(rows)) if not cancelled.is_set() else None
            ),
            on_admitted=self._writer.submit,
        )
        self._runtime.start()
        if cancelled.is_set():
            return
        if hub is not None and secret:
            self._start_tunnel(hub, slug, secret, port)
        self._start_receiver(slug)
        self._post(self._started)

    def _start_tunnel(self, hub: HubServer, slug: str, secret: str, port: int) -> None:
        binary = find_bridge()
        if binary is None:
            self._post_warning("The meeting bridge is not installed. Only local links are available.")
            self._post(
                lambda: self._update(
                    tunnel="failed", **self._link_fields(slug, self._password, use_hub=False)
                )
            )
            return
        cancelled = self._cancelled

        def on_state(state: TunnelState, detail: str) -> None:
            if cancelled.is_set():
                return
            self._post(lambda: self._update(tunnel=state.value))
            if state is TunnelState.REFUSED and detail:
                self._post_warning(f"The meeting server refused the public link: {detail}.")

        self._tunnel = HubTunnel(binary, hub, code=slug, secret=secret, local_port=port, on_state=on_state)
        self._post(lambda: self._update(tunnel="connecting"))
        self._tunnel.start()

    def _start_receiver(self, slug: str) -> None:
        binary = find_bridge()
        if binary is None or self._galene is None:
            self._post_warning("The meeting bridge is missing. Remote audio and video are unavailable.")
            return
        token = sign_token(
            self._group_key,
            username=HALL_LISTENER_USERNAME,
            audience=self._audience(slug),
            permissions=OBSERVE,
            ttl_seconds=_LONG_TOKEN_TTL,
        )
        device = self._settings.remote_audio_device()
        command: list[str | Path] = [
            binary,
            "receive",
            "--ws",
            f"ws://127.0.0.1:{self._galene.port}/ws",
            "--group",
            slug,
            "--token",
            token,
            "--ignore-user",
            PROGRAM_USERNAME,
            "--video-ports",
            bridge_ports_argument(),
        ]
        if device.get("id"):
            command += ["--device", device["id"]]
        if self._echo_port:
            command += ["--echo-ref-addr", f"127.0.0.1:{self._echo_port}"]

        cancelled = self._cancelled

        def on_state(state: ProcessState, _detail: str) -> None:
            def apply() -> None:
                if state is not ProcessState.RUNNING:
                    self._streams.clear()
                    self._sync_video()
                self._update(commenter_audio=state.value)

            if not cancelled.is_set():
                self._post(apply)

        def on_line(line: str) -> None:
            if not cancelled.is_set() and line.startswith("{"):
                self._post(lambda: self._on_receiver_line(line))

        self._receiver = SupervisedProcess(
            "commenter-audio",
            command,
            max_restarts=20,
            on_state=on_state,
            on_line=on_line,
        )
        self._receiver.start(wait=False)

    def _on_receiver_line(self, line: str) -> None:
        try:
            event = json.loads(line)
        except ValueError:
            return
        if not isinstance(event, dict):
            return
        if event.get("event") == "state" and event.get("state") == "reconnecting":
            if self._streams:
                report("room.part.receiver_disconnected")
                self._streams.clear()
                self._sync_video()
            return
        source, stream = event.get("source"), event.get("id")
        if event.get("event") == "stream":
            if self._runtime is not None and isinstance(source, str) and isinstance(stream, str):
                self._runtime.set_voice_heard(source, stream, event.get("state") == "started")
            return
        if event.get("event") != "video":
            return
        slot = event.get("slot")
        if not valid_slot(slot) or not isinstance(slot, int):
            return
        if not isinstance(source, str) or not source or not isinstance(stream, str) or not stream:
            return
        if event.get("state") == "started":
            self._streams[slot] = (source, stream, str(event.get("user") or ""))
        elif event.get("state") == "stopped" and self._streams.get(slot, ())[:2] == (source, stream):
            del self._streams[slot]
        else:
            return
        self._sync_video()

    @property
    def ready_slots(self) -> frozenset[int]:
        """Confirmed publishers forwarding RTP. Decoded frame checks belong to the preview."""
        return frozenset(self._ready)

    def video_slots_for(self, devices: dict[int, str]) -> frozenset[int]:
        """Return receiving slots still owned by the caller's assigned participants."""
        return frozenset(slot for slot, (device, _, _) in self._ready.items() if devices.get(slot) == device)

    def _sync_video(self) -> None:
        # The first packet and the browser confirmation may arrive in either order.
        ready: dict[int, Publication] = {}
        for row in self._snapshot.get("next", ()):
            slot = row.get("nextSlot")
            if not valid_slot(slot) or slot not in self._streams:
                continue
            source, stream, _ = self._streams[slot]
            publication = row["device"], source, stream
            if (
                row["connected"]
                and row["cameraReady"]
                and source == row["cameraSource"]
                and source in row["galeneIds"]
                and stream == row["cameraStream"]
                and self._retired.get(slot) != publication
            ):
                ready[slot] = publication

        # A coalesced snapshot may replace a publication without an intervening off
        # row. Retire its decoder before exposing the new one, even for the same user.
        previous = self._ready
        for slot, publication in list(previous.items()):
            if ready.get(slot) != publication:
                # Keep a first packet from a new publisher that beat its snapshot.
                if self._streams.get(slot, ())[:2] == publication[1:]:
                    del self._streams[slot]
                    ready.pop(slot, None)
                del previous[slot]
                self.slot_ready_changed.emit(slot, False)
                if self._ready is not previous:
                    return
        self._ready = ready
        video = {slot: self._streams[slot][2] for slot in ready}
        if video != self._info.participant_video:
            self._update(participant_video=video)
        for slot in ready.keys() - previous.keys():
            if self._ready is not ready:
                return
            self.slot_ready_changed.emit(slot, True)

    def prepare_group(self, devices: list[str]) -> bool:
        """Assign participants in order. The runtime commits the entire group or rejects it."""
        if not 1 <= len(devices) <= SLOT_COUNT or not all(isinstance(d, str) and d for d in devices):
            return False
        connected = {row["device"] for row in self._snapshot.get("attendees", ()) if row["connected"]}
        if len(set(devices)) != len(devices) or not connected.issuperset(devices):
            return False
        return self._command("prepare_group", devices.copy())

    def set_stage_slots(self, slots: Iterable[int], devices: dict[int, str] | None = None) -> bool:
        """Validate assignment ownership here and again when the runtime applies the take."""
        requested = list(slots)
        if not all(valid_slot(slot) for slot in requested) or len(set(requested)) != len(requested):
            return False
        assigned = {
            row["nextSlot"]: row["device"]
            for row in self._snapshot.get("next", ())
            if row["nextSlot"] in requested
        }
        if len(assigned) != len(requested) or (devices is not None and devices != assigned):
            return False
        return self._command("set_stage_slots", sorted(requested), assigned)

    def _retire_video(self, devices: dict[int, str] | None) -> None:
        # A queued bridge start must not restore a publication while the runtime
        # processes a local revocation and publishes its next snapshot.
        for row in self._snapshot.get("next", ()):
            slot, device = row["nextSlot"], row["device"]
            if row["cameraReady"] and (devices is None or devices.get(slot) == device):
                self._retired[slot] = device, row["cameraSource"], row["cameraStream"]
        self._sync_video()

    def _clear_preview(self) -> None:
        self._retired.clear()
        self._streams.clear()
        self._snapshot = {}
        self._sync_video()
        self.snapshot_changed.emit({})

    def _audience(self, slug: str) -> str:
        return f"https://solin.invalid/group/{slug}/"

    def _request_output(self) -> None:
        galene = self._galene
        if self._closed or self.state is not MeetingState.LIVE or galene is None:
            return
        binary = find_bridge()
        if binary is None:
            self._update(output="failed")
            return
        quality = self._settings.quality()
        width, height, bitrate = quality.video or (640, 360, 0)
        feed = self._settings.hall_feed()
        token = sign_token(
            self._group_key,
            username=PROGRAM_USERNAME,
            audience=self._audience(self._code),
            permissions=PRESENT,
            ttl_seconds=_LONG_TOKEN_TTL,
        )
        request = MeetingOutputSettings(
            bridge=str(binary),
            whip_url=f"http://127.0.0.1:{galene.port}/group/{self._code}/.whip",
            token=token,
            width=width,
            height=height,
            video_kbps=bitrate,
            audio_only=quality is MeetingQuality.AUDIO,
            hall_feed_mode=feed.get("mode", "system_default"),
            hall_feed_device=feed.get("device_id", ""),
            hall_feed_delay_ms=self._settings.hall_feed_delay_ms(),
            hall_level=self._settings.hall_level(),
            echo_ref_port=self._echo_port,
        )
        self._output_active = True
        self.set_output_state("starting")
        if self._output_active:
            self.output_requested.emit(request)

    @Slot(str)
    def set_output_state(self, state: str) -> None:
        if not self._output_active:
            return
        if state == "failed":
            self._output_retry.start()
        else:
            self._output_retry.stop()
        self._update(output=state)

    @Slot(float, float, float)
    def set_levels(self, hall: float, program: float, gain: float) -> None:
        if self._output_active:
            self.levels_changed.emit({"hall": hall, "program": program, "gain": gain})

    def end_meeting(self) -> None:
        """End explicitly, including during startup. Release the output on the owner thread."""
        if self._closed or self.state not in (MeetingState.STARTING, MeetingState.LIVE, MeetingState.FAILED):
            return
        self._cancelled.set()
        self._info.state = MeetingState.ENDING
        self._lifecycle.start(lambda _: self._end_worker(), self._ended)
        self._stop_output()
        if not self._closed:
            self.info_changed.emit(self.info)

    def _end_worker(self) -> None:
        self._stop_services()
        self._admissions.clear()

    def _ended(self, _result: None) -> None:
        if self._closed:
            return
        self._meeting = None
        self._info = MeetingInfo()
        if self._hosting_enabled():
            self.refresh_links()
        else:
            self.info_changed.emit(self.info)

    def _stop_output(self) -> None:
        self._count_timer.stop()
        self._output_retry.stop()
        if self._output_active:
            self._output_active = False
            self.output_stop_requested.emit()
            self.levels_changed.emit({})
        self._clear_preview()

    def _stop_services(self) -> None:
        runtime, writer = self._runtime, self._writer
        self._writer = None
        components = (runtime, self._receiver, self._tunnel, self._galene)
        self._runtime = self._receiver = self._tunnel = self._galene = None
        self._group_key = b""
        for component in components:
            if component is None:
                continue
            try:
                component.stop()
            except Exception:  # noqa: BLE001 - a failed stop must not leak the other helpers
                log.warning("Could not stop %s", type(component).__name__, exc_info=True)
        if writer is not None:
            try:
                # The runtime debounces notifications. After its thread exits the final
                # roster is authoritative, including changes made during retirement.
                if runtime and runtime.keep_attendees_waiting and not runtime.running and runtime.core:
                    writer.submit(runtime.core.export_admitted())
            finally:
                writer.close()

    @property
    def running(self) -> bool:
        return not self._shutdown and (self.is_active() or self._lifecycle.running or self._hub_tasks.running)

    @Slot()
    def _check_idle(self) -> None:
        if not self.running:
            self.idle.emit()

    def retire(self) -> None:
        """Detach immediately on a profile switch. Retain the owner until idle."""
        if self._closed:
            return
        self._closed = True
        self._cancelled.set()
        self._stop_link_updates()
        if self.state in (MeetingState.STARTING, MeetingState.LIVE):
            self._lifecycle.start(lambda _: self._retire_worker(), lambda _: None)
        self._stop_output()
        self._info = MeetingInfo()

    def _retire_worker(self) -> None:
        if self._runtime is not None:
            self._runtime.keep_attendees_waiting = True
        self._stop_services()

    def shutdown(self) -> None:
        """Process exit only. Drain queued teardown even if Qt stops dispatching."""
        self.retire()
        self._lifecycle.shutdown(cancel_pending=False)
        self._hub_tasks.shutdown()
        self._shutdown = True

    # ── observers ─────────────────────────────────────────────────────────

    def _on_galene_state(self, state: ProcessState, detail: str) -> None:
        self._update(galene=state.value)
        if state is ProcessState.FAILED and self._info.state is MeetingState.LIVE:
            self._warn(f"The media server stopped: {detail}")

    def _on_snapshot(self, snapshot: dict[str, Any]) -> None:
        self._snapshot = snapshot
        self._sync_video()
        if self._snapshot is snapshot:
            self.snapshot_changed.emit(snapshot)

    def _command(self, name: str, *args: object) -> bool:
        runtime = self._runtime
        if self._closed or self.state is not MeetingState.LIVE or runtime is None or not runtime.running:
            return False
        try:
            future = runtime.command(name, *args)
        except RuntimeError:
            # The runtime loop may have closed between the liveness check and submission.
            return False

        if name in ("prepare_group", "end_part"):
            self._preview_generation += 1
        generation = self._preview_generation

        def done(result: Future[Any]) -> None:
            if result.cancelled() or result.exception() is not None:
                log.warning("Meeting command failed: %s", name)
            elif result.result() is not False:
                return
            if name in ("prepare_group", "set_stage_slots"):

                def reject() -> None:
                    if self._runtime is runtime and self._preview_generation == generation:
                        self.stage_rejected.emit()

                self._post(reject)

        future.add_done_callback(done)
        return True

    def admit(self, device: str) -> None:
        self._command("admit", device)

    def admit_all(self) -> None:
        self._command("admit_all")

    def _retire_device(self, device: str) -> None:
        for row in self._snapshot.get("next", ()):
            if row["device"] == device:
                self._retire_video({row["nextSlot"]: device})
                break

    def remove(self, device: str) -> None:
        if self._command("remove", device):
            self._retire_device(device)

    def rename(self, device: str, name: str) -> None:
        self._command("rename", device, name)

    def call_on(self, device: str) -> None:
        self._command("call_on", device)

    def done(self, device: str) -> None:
        self._command("done", device)

    def lower_hand(self, device: str) -> None:
        self._command("lower_hand", device)

    def lower_all_hands(self) -> None:
        self._command("lower_all_hands")

    def set_part_holder(self, device: str, value: bool) -> None:
        if self._command("set_part_holder", device, bool(value)) and not value:
            self._retire_device(device)

    def set_next(self, device: str, value: bool) -> None:
        if self._command("set_next", device, bool(value)) and not value:
            self._retire_device(device)

    def end_part(self, devices: dict[int, str] | None = None) -> None:
        args = () if devices is None else (devices.copy(),)
        if self._command("end_part", *args):
            self._retire_video(devices)

    def lock_mics(self, locked: bool) -> None:
        self._command("lock_mics", bool(locked))

    def attendance_text(self) -> str:
        """The people watching now, to paste where the attendance is recorded."""

        official = self._info.official_count
        totals = official or self._snapshot
        if not totals or "people" not in totals:
            return ""
        return str(int(totals["people"]))
