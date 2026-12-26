"""Session-only groups. Membership never opens a device or changes a route."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import StrEnum
from uuid import uuid4

from PySide6.QtCore import Property, QObject, QTimer, Signal, Slot

from solin.core.diagnostics import report
from solin.core.hosted_meeting.participant_video import SLOT_COUNT
from solin.core.hosted_meeting.service import HostedMeetingService
from solin.features.scenes.presenter import Scenes

# Allow preparation (15 s), concurrent presets (10 s), transition (10 s) and acknowledgement.
_ROUTE_TIMEOUT_MS = 45_000


class _Failure(StrEnum):
    ASSIGNMENT = "assignment"
    DISCONNECTED = "disconnected"
    TIMEOUT = "timeout"
    COMPOSITION = "composition"
    DELIVERY = "delivery"
    OFFLINE = "offline"
    RESTORE = "restore"


@dataclass(frozen=True, slots=True)
class Group:
    key: str
    title: str
    members: tuple[str, ...]
    assigned_slots: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        if not self.title or not 1 <= len(self.members) <= SLOT_COUNT:
            raise ValueError("Invalid group size or title")
        if len(set(self.members)) != len(self.members):
            raise ValueError("Duplicate participant")

    @property
    def slots(self) -> tuple[int, ...]:
        return self.assigned_slots or tuple(range(1, len(self.members) + 1))

    def remaining(self, rows: list[dict]) -> Group | None:
        """Only shrink a live lineup. A new device must never inherit a seat on air."""
        assigned = {row["nextSlot"]: row for row in rows}
        devices = self.devices
        if not assigned or any(devices.get(slot) != row["device"] for slot, row in assigned.items()):
            return None
        slots = tuple(slot for slot in self.slots if slot in assigned)
        title = self.title if self.key else ", ".join(assigned[slot]["name"] for slot in slots)
        return Group(self.key, title, tuple(assigned[slot]["device"] for slot in slots), slots)

    @property
    def devices(self) -> dict[int, str]:
        return dict(zip(self.slots, self.members, strict=True))


class Groups(QObject):
    changed = Signal()

    def __init__(self, service: HostedMeetingService, scenes: Scenes, parent: QObject):
        super().__init__(parent)
        self._service = service
        self._scenes = scenes
        self._groups: dict[str, Group] = {}
        self._current: Group | None = None
        self._offer: Group | None = None
        self._assigned = False
        self._sent = False
        self._issue = ""
        self._held_program = ""
        self._people: dict[str, dict] = {}
        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)
        self._timeout.timeout.connect(lambda: self._fail(_Failure.TIMEOUT))
        service.slot_ready_changed.connect(self._video_changed)
        service.stage_rejected.connect(self._assignment_failed)
        scenes.roomChanged.connect(self._scene_changed)
        scenes.roomReturned.connect(self.release)
        scenes.roomTakeRejected.connect(self._take_rejected)
        scenes.statusChanged.connect(self._status_changed)
        scenes.roomFailed.connect(self._render_failed)

    @Property(int, constant=True)
    def capacity(self) -> int:
        return SLOT_COUNT

    @Property(list, notify=changed)
    def items(self) -> list[dict]:
        return [
            dict(key=g.key, title=g.title, members=list(g.members), available=self._available(g))
            for g in self._groups.values()
        ]

    def _available(self, g: Group) -> bool:
        return all(self._people.get(device, {}).get("connected") for device in g.members)

    @Property(dict, notify=changed)
    def selection(self) -> dict:
        group = self._current
        return dict(title=group.title, count=len(group.members)) if group else {}

    @Property(str, notify=changed)
    def offered(self) -> str:
        return self._offer.title if self._offer else ""

    @Slot()
    def review(self) -> None:
        """Use the participant assignments already prepared by a moderator."""
        group = self._offer
        if not group or self._current or not self._scenes.ready:
            return
        self._offer = None
        self._issue = ""
        self._current = group
        self._assigned = True
        self._timeout.start(_ROUTE_TIMEOUT_MS)
        self._compose(group)
        self.changed.emit()

    @Property(bool, notify=changed)
    def active(self) -> bool:
        return self._current is not None

    @Property(bool, notify=changed)
    def live(self) -> bool:
        return self._sent

    @Property(str, notify=changed)
    def issue(self) -> str:
        return self._issue

    @Property(list, notify=changed)
    def participants(self) -> list[dict]:
        return [dict(device=d, name=p["name"], connected=p["connected"]) for d, p in self._people.items()]

    @Slot(str, str, "QVariantList", result=bool)
    def save(self, key: str, title: str, members: list[str]) -> bool:
        if self._current or (key and key not in self._groups) or any(d not in self._people for d in members):
            return False
        try:
            group = Group(key or uuid4().hex, title.strip()[:80], tuple(members))
        except ValueError:
            return False
        self._groups[group.key] = group
        self._issue = ""
        self.changed.emit()
        return True

    @Slot(str)
    def remove(self, key: str) -> None:
        if not self._current and self._groups.pop(key, None):
            self.changed.emit()

    @Slot(str)
    def prepare(self, key: str) -> None:
        group = self._groups.get(key)
        if self._current or not group or not self._available(group) or not self._scenes.ready:
            return
        self._issue = ""
        self._current = group
        self._offer = None
        self._timeout.start(_ROUTE_TIMEOUT_MS)
        if not self._service.prepare_group(list(group.members)):
            self._assignment_failed()
        self.changed.emit()

    def update(self, snapshot: dict) -> None:
        people = {
            p["device"]: dict(name=p["name"], connected=p["connected"]) for p in snapshot.get("attendees", [])
        }
        changed = people != self._people
        self._people = people
        group = self._current
        rows = snapshot.get("next", [])
        if not group:
            offer = None
            if rows:
                offer = Group(
                    "",
                    ", ".join(r["name"] for r in rows),
                    tuple(r["device"] for r in rows),
                    assigned_slots=tuple(r["nextSlot"] for r in rows),
                )
            changed = changed or offer != self._offer
            self._offer = offer
        else:
            # The server retains seats during reconnect grace. Require the full
            # lineup through the take, then allow departures without a new take.
            matches = {r["nextSlot"]: r["device"] for r in rows} == group.devices
            if self._assigned and not matches:
                remaining = group.remaining(rows) if self._sent else None
                if remaining:
                    self._current = remaining
                    self._scenes.retain_room_slots(remaining.slots)
                    changed = True
                else:
                    self._fail(_Failure.DISCONNECTED)
            elif matches and not self._assigned:
                self._assigned = True
                self._compose(group)
        if changed:
            self.changed.emit()

    def _compose(self, group: Group) -> None:
        video = self._service.video_slots_for(group.devices)
        if not self._scenes.preview_room(group.slots, video_slots=video):
            self._fail(_Failure.COMPOSITION)

    @Slot(int, bool)
    def _video_changed(self, slot: int, ready: bool) -> None:
        group = self._current
        if self._assigned and group and slot in group.slots:
            # The service can report a new publisher before publishing the roster.
            authorized = ready and slot in self._service.video_slots_for(group.devices)
            self._scenes.set_slot_ready(slot, authorized)

    @Slot()
    def take(self) -> None:
        if not self._current or self._scenes.routesLocked:
            return
        if self._scenes.roomReady and self._service.info["output"] == "live":
            self._issue = ""
            self._timeout.start(_ROUTE_TIMEOUT_MS)
            if not self._scenes.take_room():
                self._timeout.stop()
                self.changed.emit()

    def _take_rejected(self) -> None:
        if self._current:
            self._timeout.stop()
            self._held_program = self._scenes.property("programId")
            self._issue = self.tr(
                "Could not prepare the camera position. Check the PTZ preset and try again."
            )
            self.changed.emit()

    def _status_changed(self) -> None:
        # An unrelated edit or feed update can clear the editor error without a successful take.
        if self._sent and self._issue and self._scenes.programId != self._held_program:
            self._issue = ""
            self.changed.emit()

    def _scene_changed(self) -> None:
        # Allow microphone controls only after the renderer confirms both destinations.
        group = self._current
        if not group:
            return
        if self._scenes.roomLive and not self._sent:
            self._sent = True
            self._timeout.stop()
            if not self._service.set_stage_slots(group.slots, group.devices):
                self._assignment_failed()
                return
        elif self._scenes.roomReady and not self._scenes.routesLocked:
            self._timeout.stop()
        self.changed.emit()

    @Slot()
    def _assignment_failed(self) -> None:
        self._fail(_Failure.ASSIGNMENT)

    @Slot(str)
    def _render_failed(self, reason: str) -> None:
        try:
            failure = _Failure(reason)
        except ValueError:
            failure = _Failure.COMPOSITION
        self._fail(failure)

    def _fail(self, reason: _Failure) -> None:
        if not self._current:
            return
        report("room.part.failed", level=logging.WARNING, reason=reason)
        match reason:
            case _Failure.DISCONNECTED:
                issue = self.tr("A participant disconnected or left the part.")
            case _Failure.TIMEOUT:
                issue = self.tr("The part took too long to respond. Try again.")
            case _Failure.ASSIGNMENT:
                issue = self.tr("Couldn’t prepare the part. Check the participants and try again.")
            case _:
                issue = self.tr("Couldn’t display the part. Check the broadcast and try again.")
        self.release(issue)

    @Slot()
    def stop(self) -> None:
        if not self._sent:
            self.release()
        elif not self._timeout.isActive():
            self._issue = ""
            self._timeout.start(_ROUTE_TIMEOUT_MS)
            self._scenes.return_room()

    def release(self, issue: str = "") -> None:
        """Revoke immediately on failure, shutdown or confirmed return."""
        if not self._current:
            return
        self._timeout.stop()
        self._issue = issue
        self._held_program = ""
        devices = self._current.devices
        self._current = None
        self._sent = self._assigned = False
        self._scenes.clear_room()
        self._service.end_part(devices)
        self.changed.emit()

    def clear(self) -> None:
        self.release()
        self._offer = None
        self._people.clear()
        self._groups.clear()
        self._issue = ""
        self.changed.emit()
