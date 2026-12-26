"""Desktop presentation for one independent online meeting session."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING

from PySide6.QtCore import Property, QObject, QPermission, Qt, Signal, Slot

from solin.core.hosted_meeting.service import AdmissionStore, HostedMeetingService, MeetingState
from solin.core.hosted_meeting.settings import MeetingQuality
from solin.core.media import microphone
from solin.core.media.capture_devices import CaptureDevices
from solin.core.media.protocol import HallAudio, MeetingOutputSettings
from solin.core.qr import qr_image
from solin.core.scenes.room import PROGRAM_FEED
from solin.core.tasks import Tasks
from solin.platform.clipboard import copy_text

from .groups import Groups
from .pages import page_texts
from .presentation import edited, form_values, meeting_time, playback_devices
from .rows import MeetingRowsModel

if TYPE_CHECKING:
    from solin.core.media.engine import PlaybackEngine
    from solin.features.profiles.preferences import Preferences
    from solin.features.scenes.presenter import Scenes
    from solin.features.timer.clock_output import ClockOutput


class Room(QObject):
    infoChanged = Signal()
    snapshotChanged = Signal()
    levelsChanged = Signal()
    preferencesChanged = Signal()
    devicesChanged = Signal()
    inputsChanged = Signal()
    qrChanged = Signal()
    tabChanged = Signal()
    idle = Signal()
    errorChanged = Signal()

    def __init__(
        self,
        prefs: Preferences,
        directory: Path,
        admissions: AdmissionStore,
        clock: ClockOutput,
        scenes: Scenes,
        engine: PlaybackEngine,
        parent: QObject,
    ):
        super().__init__(parent)
        self._closed = False
        self._settings = prefs.room
        self._tasks = Tasks(self, concurrency=2)
        self._tasks.idle.connect(self.idle)
        self._devices: list[dict] = []
        self._discovery: Event | None = None
        self._capture = CaptureDevices(engine, self)
        self._capture.changed.connect(self.inputsChanged)
        self._qr = ""
        self._qr_task: Event | None = None
        self._tab = False
        self._clock = clock
        self._error = ""
        self._scenes = scenes
        self._service = service = HostedMeetingService(
            self._settings,
            directory,
            admissions=admissions,
            page_texts=page_texts,
            auto_start=True,
            parent=self,
        )
        service.idle.connect(self.idle)
        self._engine = engine
        self._pending: MeetingOutputSettings | None = None
        self._denied = False
        service.output_requested.connect(self._start_output)
        service.output_stop_requested.connect(self._stop_output)
        engine.meetingOutputState.connect(service.set_output_state)
        engine.meetingLevels.connect(service.set_levels)
        self._groups = Groups(service, scenes, self)
        self._info = service.info
        self._levels: dict = {}
        self._snapshot: dict = {}
        self._lobby = MeetingRowsModel(self)
        self._attendees = MeetingRowsModel(self)
        self._hands = MeetingRowsModel(self)
        service.info_changed.connect(self._info_updated)
        service.snapshot_changed.connect(self._roster)
        service.levels_changed.connect(self._measure)
        prefs.roomChanged.connect(self.preferencesChanged)
        prefs.scheduleChanged.connect(service.refresh_links)
        clock.handAlertsAvailableChanged.connect(self._alerts)
        self._available = service.available()

    def _start_output(self, request: MeetingOutputSettings) -> None:
        if self._closed or not self.live:
            return
        self._pending = request
        status = (
            microphone.request(self, self._permission)
            if request.hall_feed_mode != "none"
            else Qt.PermissionStatus.Granted
        )
        if status != Qt.PermissionStatus.Undetermined:
            self._publish(status)

    @Slot(QPermission)
    def _permission(self, permission: QPermission) -> None:
        self._publish(permission.status())

    def _publish(self, status: Qt.PermissionStatus) -> None:
        request, self._pending = self._pending, None
        if request is None or self._closed or not self.live:
            return
        self._denied = status != Qt.PermissionStatus.Granted
        if self._denied:
            request = replace(request, hall_feed_mode="none", hall_feed_device="", echo_ref_port=0)
        self.errorChanged.emit()
        self._engine.start_meeting_output(request)

    def _stop_output(self) -> None:
        self._pending = None
        self._denied = False
        self._engine.stop_meeting_output()

    def _info_updated(self, info: dict) -> None:
        if self._closed:
            return
        was_live = bool(self.live)
        self._info = info
        if was_live and not self.live:
            self._groups.clear()
            self._roster({})
            self._measure({})
            self.setGroupsTab(False)
        elif info.get("output") in ("failed", "reconnecting") and self._groups.active:
            self._groups.release()
        if was_live != self.live or info["output"] == "starting":
            self._scenes.set_room_output(
                bool(self.live) and self._settings.quality() is not MeetingQuality.AUDIO
            )
        self.infoChanged.emit()
        self.errorChanged.emit()

    def _measure(self, levels: dict) -> None:
        self._levels = levels
        self.levelsChanged.emit()

    def _roster(self, snapshot: dict) -> None:
        if self._closed:
            return
        self._snapshot = snapshot
        self._groups.update(snapshot)
        self._lobby.replace(snapshot.get("lobby", []))
        self._attendees.replace(snapshot.get("attendees", []))
        self._hands.replace(snapshot.get("hands", []))
        self._alerts()
        self.snapshotChanged.emit()

    def _alerts(self) -> None:
        names = tuple(a["name"] for a in self._snapshot.get("hands", [])) if not self._closed else ()
        self._clock.set_hand_names(names, owner=self)

    @Property(str, constant=True)
    def programFeed(self) -> str:
        return PROGRAM_FEED

    @Property(QObject, constant=True)
    def groups(self) -> Groups:
        return self._groups

    @Property(QObject, constant=True)
    def lobby(self) -> MeetingRowsModel:
        return self._lobby

    @Property(QObject, constant=True)
    def hands(self) -> MeetingRowsModel:
        return self._hands

    @Property(QObject, constant=True)
    def attendees(self) -> MeetingRowsModel:
        return self._attendees

    @Property(dict, notify=snapshotChanged)
    def snapshot(self) -> dict:
        return {
            k: self._snapshot[k]
            for k in ("people", "devices", "staffRequests", "micsLocked")
            if k in self._snapshot
        }

    @Property(dict, notify=levelsChanged)
    def levels(self) -> dict:
        return self._levels

    @Property(dict, notify=infoChanged)
    def info(self) -> dict:
        return self._info

    @Property(bool, notify=infoChanged)
    def active(self) -> bool:
        return self._service.is_active()

    @Property(bool, notify=infoChanged)
    def live(self) -> bool:
        return self._info["state"] == MeetingState.LIVE

    @Property(bool, constant=True)
    def available(self) -> bool:
        return self._available

    @Property(str, notify=infoChanged)
    def status(self) -> str:
        match self._service.state:
            case MeetingState.LIVE:
                return self.tr("Live")
            case MeetingState.STARTING:
                return self.tr("Opening room…")
            case MeetingState.ENDING:
                return self.tr("Ending meeting…")
            case MeetingState.FAILED:
                return self.tr("Unavailable")
            case _:
                return self.tr("Not started")

    @Property(str, notify=infoChanged)
    def outputStatus(self) -> str:
        match self._info["output"]:
            case "live":
                return self.tr("Broadcasting")
            case "failed":
                return self.tr("Broadcast interrupted. Retrying…")
            case "reconnecting":
                return self.tr("Reconnecting…")
            case _:
                return self.tr("Starting broadcast…")

    @Property(str, notify=errorChanged)
    def error(self) -> str:
        if self._denied:
            return self.tr("Hall audio is off. Allow microphone access before opening the next meeting.")
        if self._error:
            return self._error
        if self._service.state == MeetingState.FAILED:
            return self.tr("Couldn’t open the room. Check the meeting components and network settings.")
        if self.live and self._info.get("warnings"):
            return self.tr("Some meeting services are unavailable. See details.")
        return ""

    def _feedback(self, ok: bool) -> None:
        self._error = (
            "" if ok else self.tr("Couldn’t complete the request. Check your settings and try again.")
        )
        self.errorChanged.emit()

    @Property(bool, notify=tabChanged)
    def groupsTab(self) -> bool:
        return self._tab

    @Slot(bool)
    def setGroupsTab(self, groups: bool) -> None:
        if groups != self._tab:
            self._tab = groups
            self.tabChanged.emit()

    @Property(bool, notify=preferencesChanged)
    def enabled(self) -> bool:
        return self._settings.enabled()

    @Property(bool, notify=preferencesChanged)
    def pinned(self) -> bool:
        return self._settings.pinned()

    @Slot(bool)
    def setPinned(self, pinned: bool) -> None:
        self._settings.set_pinned(pinned)

    @Property(dict, notify=preferencesChanged)
    def config(self) -> dict:
        return form_values(self._settings.snapshot)

    @Property(list, notify=inputsChanged)
    def inputs(self) -> list[dict[str, str]]:
        return self._capture.devices.get("microphone", [])

    @Property(bool, notify=inputsChanged)
    def scanningInputs(self) -> bool:
        return self._capture.scanning

    @Property(bool, notify=inputsChanged)
    def inputsFailed(self) -> bool:
        return self._capture.failed

    @Property(list, notify=devicesChanged)
    def outputs(self) -> list[dict]:
        return self._devices

    @Slot()
    def discover(self) -> None:
        if self._closed:
            return
        self._capture.refresh()
        if self._discovery:
            return

        def loaded(devices: list[dict] | None) -> None:
            self._discovery = None
            self._devices = devices or []
            self.devicesChanged.emit()

        self._discovery = self._tasks.start(lambda _: playback_devices(), loaded)

    @Property(bool, notify=infoChanged)
    def canAdjustAudio(self) -> bool:
        return (
            self.live
            and self._info["output"] == "live"
            and not self._denied
            and self._settings.snapshot.hall_feed_mode != "none"
        )

    @Slot("QVariantMap")
    def configure(self, form: dict) -> None:
        if self._closed:
            return
        current = self._settings.snapshot
        active = self.active
        try:
            update = edited(current, form)
            if active:
                # Never change permissions, receiver routing or the session
                # contract from a stale form (the meeting can start mid-edit).
                allowed = replace(
                    current,
                    hall_feed_mode=update.hall_feed_mode,
                    hall_feed_id=update.hall_feed_id,
                    hall_feed_name=update.hall_feed_name,
                    hall_feed_delay_ms=update.hall_feed_delay_ms,
                    hall_level=update.hall_level,
                )
                if not self.canAdjustAudio or update.hall_feed_mode == "none" or update != allowed:
                    raise ValueError("Cannot change room topology while broadcasting")
        except (KeyError, TypeError, ValueError):
            self._feedback(False)
            return
        # Refresh may mint invitations, advancing the snapshot beyond this edit.
        changed = self._settings.apply(update)
        self._feedback(changed or self._settings.snapshot == update)
        if changed and active:
            self._engine.adjust_meeting_audio(
                HallAudio(update.hall_feed_id, update.hall_feed_delay_ms, update.hall_level)
            )
        elif changed:
            self._service.refresh_links()

    @Property(str, notify=qrChanged)
    def qr(self) -> str:
        return self._qr

    @Slot(str)
    def showQr(self, url: str) -> None:
        if self._qr_task:
            self._qr_task.set()
            self._qr_task = None
        self._qr = ""
        self.qrChanged.emit()
        if not url or self._closed:
            return

        def ready(result: str | None) -> None:
            self._qr_task = None
            self._qr = result or "failed"
            self.qrChanged.emit()

        self._qr_task = self._tasks.start(lambda _: qr_image(url), ready)

    @Slot(str)
    def start(self, key: str) -> None:
        self._feedback(self._service.start_meeting(key))

    @Slot()
    def end(self) -> None:
        self._groups.clear()
        self._service.end_meeting()

    @Slot(str, str, str, result=bool)
    def schedule(self, key: str, date: str, time: str) -> bool:
        when = meeting_time(date, time)
        if when is None or when.timestamp() <= datetime.now().timestamp():
            return False
        if key:
            return self._service.move_meeting(key, when)
        return bool(self._service.add_meeting(when))

    @Slot(str, str, result=bool)
    def password(self, key: str, value: str) -> bool:
        return self._service.set_password(value, key)

    @Slot(str)
    def renew(self, key: str) -> None:
        self._feedback(self._service.renew_upcoming() if key == "*" else self._service.new_link(key))

    @Slot(result=bool)
    def copyCount(self) -> bool:
        return copy_text(self._service.attendance_text())

    @Slot(str, result=bool)
    def copy(self, text: str) -> bool:
        return copy_text(text)

    @property
    def running(self) -> bool:
        return self._service.running or self._tasks.running

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._groups.clear()
        self._alerts()
        self._capture.cancel()
        self._service.retire()
        self._tasks.close()
        self._scenes.set_room_output(False)

    def shutdown(self) -> None:
        self.close()
        self._service.shutdown()
        self._tasks.shutdown()

    @Slot(str, bool)
    def setMeetingCancelled(self, meeting_id: str, cancelled: bool) -> None:  # noqa: N802 - QML API
        self._service.set_meeting_cancelled(meeting_id, cancelled)

    @Slot(str)
    def removeMeeting(self, meeting_id: str) -> None:  # noqa: N802 - QML API
        self._service.remove_meeting(meeting_id)

    @Slot(str)
    def approveStaff(self, device: str) -> None:  # noqa: N802 - QML API
        self._service.approve_staff(device)

    @Slot(str)
    def refuseStaff(self, device: str) -> None:  # noqa: N802 - QML API
        self._service.refuse_staff(device)

    @Slot(str)
    def removeDevice(self, device: str) -> None:  # noqa: N802 - QML API
        self._service.remove_device(device)

    @Slot(str)
    def admit(self, device: str) -> None:
        self._service.admit(device)

    @Slot()
    def admitAll(self) -> None:  # noqa: N802 - QML API
        self._service.admit_all()

    @Slot(str)
    def callOn(self, device: str) -> None:  # noqa: N802 - QML API
        self._service.call_on(device)

    @Slot(str)
    def done(self, device: str) -> None:
        self._service.done(device)

    @Slot(str)
    def lowerHand(self, device: str) -> None:  # noqa: N802 - QML API
        self._service.lower_hand(device)

    @Slot()
    def lowerAllHands(self) -> None:  # noqa: N802 - QML API
        self._service.lower_all_hands()

    @Slot(str)
    def remove(self, device: str) -> None:
        self._service.remove(device)

    @Slot(str, str)
    def rename(self, device: str, name: str) -> None:
        self._service.rename(device, name)

    @Slot(bool)
    def lockMics(self, locked: bool) -> None:  # noqa: N802 - QML API
        self._service.lock_mics(locked)
