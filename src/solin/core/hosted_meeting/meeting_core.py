"""The meeting's rules, independent of Qt, the web server and Galene's wire format.

Attendees are identified by a *device*: a random id plus a secret the browser keeps in
``localStorage``. The core decides who waits in the lobby, who is admitted (and gets
short-lived Galene join tokens), whose microphone is open, the raised-hands queue and
the attendance count. It talks to the outside through :class:`CoreEffects`:

* ``notify(device, message)`` — push a message to that browser (lobby → admitted,
  hand lowered, renamed, removed, meeting ended);
* ``notify_staff(device, message)`` — the same for stage and moderator pages;
* ``present`` / ``unpresent`` / ``kick`` — Galene moderation on a Galene client id;
* ``changed()`` — the operator-facing snapshot changed;
* ``devices_changed(json)`` — the approved stage/moderator devices changed (persist them).

Meeting rules (JW guidance): attendees cannot unmute themselves while the microphones
are locked; the operator calls on commenters (microphone only); a raised
hand is lowered when called on; prepared participants can opt into private video and, on stage, audio;
removed devices get no new tokens.

Access: every page asks for the meeting password. Attendees also say how many people
watch on their device (0 = "already counted"); the number is fixed once given. Stage
devices and remote moderators are approved by the operator (never by a moderator),
then remembered (:mod:`.devices`). Moderators have the
operator's power over people — lobby, calling on, microphones, hands, removal — but not
over the program, the links or the end of the meeting.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol

from solin.core.diagnostics import report

from .devices import (
    ApprovedDevice,
    DeviceRegistry,
    KeyKind,
    StaffRole,
    load_public_key,
    new_challenge,
    secret_hash,
)
from .galene_client import GaleneUser
from .participant_video import SLOT_COUNT, valid_slot
from .tokens import OBSERVE, PRESENT

MAX_NAME_LENGTH = 60
MAX_LOBBY = 500
MAX_COUNT = 20
MAX_PENDING_STAFF = 20
# Someone whose connection dropped still counts for this long (a bad network, a reload).
RECONNECT_GRACE_S = 180.0
# What a moderator may do: the operator's power over people, nothing else.
MODERATOR_COMMANDS = frozenset(
    {
        "admit",
        "admit_all",
        "remove",
        "call_on",
        "done",
        "lower_hand",
        "lower_all_hands",
        "lock_mics",
        "set_part_holder",
        "set_next",
        "end_part",
    }
)


# Marks a stage or moderator page's video in its join token, apart from attendees' devices.
STAFF_VIDEO_PREFIX = "staff:"


class AttendeeState(StrEnum):
    LOBBY = "lobby"
    ADMITTED = "admitted"
    REMOVED = "removed"


class JoinStatus(StrEnum):
    LOBBY = "lobby"
    ADMITTED = "admitted"
    REFUSED = "refused"
    ENDED = "ended"


class StaffStatus(StrEnum):
    READY = "ready"  # approved and verified: the page may be used
    CHALLENGE = "challenge"  # sign this challenge with the device key
    LOGIN = "login"  # unknown device: ask for name and password
    PENDING = "pending"  # waiting for the operator's approval
    REFUSED = "refused"


@dataclass(frozen=True, slots=True)
class JoinDecision:
    status: JoinStatus
    token: str = ""
    reason: str = ""


@dataclass(frozen=True, slots=True)
class StaffDecision:
    status: StaffStatus
    challenge: str = ""
    reason: str = ""
    replaced: StaffConnection | None = None


class CoreEffects(Protocol):
    def can_notify(self, device_id: str) -> bool: ...
    def notify(self, device_id: str, message: dict[str, Any]) -> None: ...
    def notify_staff(self, device_id: str, message: dict[str, Any]) -> None: ...
    def present(self, galene_id: str) -> None: ...
    def unpresent(self, galene_id: str) -> None: ...
    def kick(self, galene_id: str, reason: str) -> None: ...
    def changed(self) -> None: ...
    def devices_changed(self, devices: list[dict[str, Any]]) -> None: ...


TokenMinter = Callable[[str, tuple[str, ...], str], str]  # username, permissions, device


@dataclass(slots=True)
class Attendee:
    device_id: str
    name: str
    secret_hash: str
    count: int = 1
    state: AttendeeState = AttendeeState.LOBBY
    requested_at: float = 0.0
    admitted_at: float | None = None
    part_holder: bool = False
    galene_ids: set[str] = field(default_factory=set)
    disconnected_at: float | None = None
    hand_raised_at: float | None = None
    hand_value: Any = None  # the client's raisehand value currently counted as raised
    hand_lowered: Any = None  # a value the hall lowered: ignored until the client sends a new one
    speaking_grant: str = ""
    next_slot: int = 0
    part_request: str = ""
    camera_state: str = "idle"
    camera_source: str = ""
    camera_stream: str = ""
    retired_camera: tuple[str, str] | None = None
    on_stage: bool = False

    @property
    def connected(self) -> bool:
        return bool(self.galene_ids)

    @property
    def live(self) -> bool:
        return bool(self.speaking_grant)

    @property
    def comment_grant(self) -> str:
        """A stage microphone belongs to the part, independently of speaking turns."""
        return "" if self.next_slot else self.speaking_grant

    def part_message(self) -> dict[str, Any]:
        """Replay the full assignment, including revocation after an offline change."""
        if not self.next_slot:
            return {"type": "next", "value": False, "slot": 0}
        return {
            "type": "next",
            "value": True,
            "slot": self.next_slot,
            "request": self.part_request,
            "sources": sorted(self.galene_ids),
            "cameraState": self.camera_state,
            "onStage": self.on_stage,
        }

    def stop_camera(self, state: str) -> None:
        if self.camera_stream:
            self.retired_camera = self.camera_source, self.camera_stream
        self.camera_state = state
        self.camera_source = self.camera_stream = ""


@dataclass(eq=False, slots=True)
class StaffConnection:
    """One socket's identity and single-use challenge. A device can have several tabs."""

    device_id: str
    role: str
    network: str
    challenge: str = ""
    page: str = field(default="", repr=False)


@dataclass(slots=True)
class StaffMember:
    """A stage device or moderator during this meeting (pending, or approved and online)."""

    device_id: str
    role: StaffRole
    name: str
    network: str = ""
    applicant: StaffConnection | None = None
    key_kind: KeyKind = KeyKind.SECRET
    key: str = ""
    requested_at: float = 0.0
    verified: set[StaffConnection] = field(default_factory=set)
    network_changed: bool = False

    @property
    def pending(self) -> bool:
        return self.applicant is not None and not self.applicant.challenge

    def resume_application(self, connection: StaffConnection, secret: str) -> StaffConnection | None:
        """Move a pending request to the same page before its old socket times out."""
        previous = self.applicant
        if previous is None or not self.pending or connection.role != self.role:
            return None
        if not connection.page or not hmac.compare_digest(previous.page, connection.page):
            return None
        # Approval grants secret-based applicants immediate access. Key-based applicants
        # must still sign a fresh challenge after the operator approves the original key.
        if self.key_kind is KeyKind.SECRET and not hmac.compare_digest(self.key, secret_hash(secret)):
            return None
        self.applicant = connection
        self.network = connection.network
        return previous


def clean_name(name: str) -> str:
    cleaned = " ".join(str(name or "").split())
    return cleaned[:MAX_NAME_LENGTH]


def clean_count(value: Any) -> int | None:
    """0 ("already counted") to :data:`MAX_COUNT`; None when missing or invalid."""

    if isinstance(value, bool):
        return None
    try:
        count = int(value)
    except (TypeError, ValueError):
        return None
    return count if 0 <= count <= MAX_COUNT else None


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


class MeetingCore:
    def __init__(
        self,
        effects: CoreEffects,
        mint: TokenMinter,
        *,
        clock: Callable[[], float] = time.time,
        password: str = "",
        devices: DeviceRegistry | None = None,
    ) -> None:
        self._effects = effects
        self._mint = mint
        self._clock = clock
        self.password = password
        self.devices = devices or DeviceRegistry()
        self.attendees: dict[str, Attendee] = {}
        self.staff: dict[str, StaffMember] = {}
        self._by_galene: dict[str, str] = {}
        self.mics_locked = True
        self.ended = False
        self.stage_slots: frozenset[int] = frozenset()  # video slots in the scenes on air
        self.parts_ended = 0  # "End part" presses: the hall takes the participants' scene off air
        self.official_count: dict[str, Any] | None = None

    # ── password ──────────────────────────────────────────────────────────

    def password_ok(self, password: str) -> bool:
        if not self.password:
            return True
        return hmac.compare_digest(str(password or "").strip().encode("utf-8"), self.password.encode("utf-8"))

    def set_password(self, password: str) -> None:
        """A new password: people already admitted stay, new arrivals need it."""

        self.password = password

    # ── browser side (attendees) ──────────────────────────────────────────

    def _authenticate(self, device_id: str, secret: str) -> Attendee | None:
        attendee = self.attendees.get(device_id)
        if attendee is None or not hmac.compare_digest(attendee.secret_hash, _hash(secret)):
            return None
        return attendee

    def request_join(
        self, device_id: str, secret: str, name: str, *, password: str = "", count: Any = 1
    ) -> JoinDecision:
        if self.ended:
            return JoinDecision(JoinStatus.ENDED)
        if not device_id or device_id.startswith(STAFF_VIDEO_PREFIX) or len(secret) < 16:
            return JoinDecision(JoinStatus.REFUSED, reason="invalid device")
        attendee = self.attendees.get(device_id)
        if attendee is not None:
            if not hmac.compare_digest(attendee.secret_hash, _hash(secret)):
                return JoinDecision(JoinStatus.REFUSED, reason="invalid device")
            if attendee.state is AttendeeState.REMOVED:
                return JoinDecision(JoinStatus.REFUSED, reason="removed")
            if attendee.state is AttendeeState.ADMITTED:
                # Same device coming back (reload, network change, Solin restarted): straight in.
                return JoinDecision(JoinStatus.ADMITTED, token=self._token(attendee))
            # Already waiting (the page reloaded): the password was checked when it first asked.
            return JoinDecision(JoinStatus.LOBBY)
        if not self.password_ok(password):
            return JoinDecision(JoinStatus.REFUSED, reason="password")
        name = clean_name(name)
        if not name:
            return JoinDecision(JoinStatus.REFUSED, reason="name required")
        people = clean_count(count)
        if people is None:
            return JoinDecision(JoinStatus.REFUSED, reason="count required")
        if sum(1 for a in self.attendees.values() if a.state is AttendeeState.LOBBY) >= MAX_LOBBY:
            return JoinDecision(JoinStatus.REFUSED, reason="lobby full")
        self.attendees[device_id] = Attendee(
            device_id=device_id,
            name=name,
            secret_hash=_hash(secret),
            count=people,
            requested_at=self._clock(),
        )
        self._effects.changed()
        return JoinDecision(JoinStatus.LOBBY)

    def token_for(self, device_id: str, secret: str) -> JoinDecision:
        """A fresh join token for an admitted device (used on every reconnect)."""

        if self.ended:
            return JoinDecision(JoinStatus.ENDED)
        attendee = self._authenticate(device_id, secret)
        if attendee is None:
            return JoinDecision(JoinStatus.REFUSED, reason="unknown device")
        if attendee.state is AttendeeState.REMOVED:
            return JoinDecision(JoinStatus.REFUSED, reason="removed")
        if attendee.state is AttendeeState.LOBBY:
            return JoinDecision(JoinStatus.LOBBY)
        return JoinDecision(JoinStatus.ADMITTED, token=self._token(attendee))

    def is_authenticated(self, device_id: str, secret: str) -> bool:
        attendee = self._authenticate(device_id, secret)
        return bool(attendee and attendee.state is not AttendeeState.REMOVED and not self.ended)

    def _permissions(self, attendee: Attendee) -> tuple[str, ...]:
        return PRESENT if attendee.next_slot else OBSERVE

    def _token(self, attendee: Attendee) -> str:
        return self._mint(attendee.name, self._permissions(attendee), attendee.device_id)

    # ── operator side ─────────────────────────────────────────────────────

    def admit(self, device_id: str) -> bool:
        attendee = self.attendees.get(device_id)
        if attendee is None or attendee.state is not AttendeeState.LOBBY:
            return False
        attendee.state = AttendeeState.ADMITTED
        attendee.admitted_at = self._clock()
        self._effects.notify(
            device_id, {"type": "admitted", "token": self._token(attendee), "name": attendee.name}
        )
        self._update_stage(attendee)
        self._effects.changed()
        return True

    def admit_all(self) -> int:
        waiting = [a.device_id for a in self.attendees.values() if a.state is AttendeeState.LOBBY]
        return sum(1 for device_id in waiting if self.admit(device_id))

    def remove(self, device_id: str) -> bool:
        attendee = self.attendees.get(device_id)
        if attendee is None or attendee.state is AttendeeState.REMOVED:
            return False
        self._clear_next(attendee)
        attendee.state = AttendeeState.REMOVED
        attendee.hand_raised_at = None
        attendee.speaking_grant = ""
        attendee.part_holder = False
        self._effects.notify(device_id, {"type": "removed"})
        for galene_id in list(attendee.galene_ids):
            self._effects.kick(galene_id, "Removed from the meeting")
        self._effects.changed()
        return True

    def rename(self, device_id: str, name: str) -> bool:
        attendee = self.attendees.get(device_id)
        name = clean_name(name)
        if attendee is None or not name or attendee.state is AttendeeState.REMOVED:
            return False
        attendee.name = name
        if attendee.state is AttendeeState.ADMITTED:
            # Galene can't rename a user: the browser rejoins with a token in the new name.
            self._effects.notify(device_id, {"type": "renamed", "name": name, "token": self._token(attendee)})
        self._effects.changed()
        return True

    def set_part_holder(self, device_id: str, part_holder: bool) -> bool:
        """Mark membership without requesting device access."""
        attendee = self.attendees.get(device_id)
        if attendee is None or attendee.state is AttendeeState.REMOVED or attendee.part_holder == part_holder:
            return False
        attendee.part_holder = part_holder
        if not part_holder:
            self._clear_next(attendee)
        if attendee.state is AttendeeState.ADMITTED:
            self._effects.notify(device_id, {"type": "part_holder", "value": part_holder})
        self._effects.changed()
        return True

    def prepare_group(self, devices: list[str]) -> bool:
        """Validate the complete replacement before releasing the previous preview."""
        if (
            self.ended
            or not isinstance(devices, list)
            or not 1 <= len(devices) <= SLOT_COUNT
            or not all(isinstance(d, str) for d in devices)
            or len(set(devices)) != len(devices)
        ):
            return False
        group: list[Attendee] = []
        for device in devices:
            attendee = self.attendees.get(device)
            if attendee is None or attendee.state is not AttendeeState.ADMITTED or not attendee.connected:
                return False
            group.append(attendee)
        for attendee in self._admitted():
            self._clear_next(attendee)
        for slot, attendee in enumerate(group, 1):
            self._assign(attendee, slot)
        self._effects.changed()
        return True

    def set_next(self, device_id: str, value: bool) -> bool:
        """Prepare or release one participant without changing other assignments."""
        attendee = self.attendees.get(device_id)
        if (
            self.ended
            or attendee is None
            or attendee.state is not AttendeeState.ADMITTED
            or bool(attendee.next_slot) == value
        ):
            return False
        if value:
            taken = {a.next_slot for a in self.attendees.values()}
            slot = next((n for n in range(1, SLOT_COUNT + 1) if n not in taken), None)
            if slot is None or not attendee.connected or self.stage_slots:
                return False
            self._assign(attendee, slot)
        else:
            self._clear_next(attendee)
        self._effects.changed()
        return True

    def _assign(self, attendee: Attendee, slot: int) -> None:
        if attendee.live:
            self.done(attendee.device_id)
        attendee.part_holder = True
        attendee.next_slot = slot
        attendee.part_request = secrets.token_urlsafe(16)
        attendee.stop_camera("off")
        self._effects.notify(attendee.device_id, {"type": "part_holder", "value": True})
        self._effects.notify(attendee.device_id, attendee.part_message())
        self._sync_present(attendee)

    def camera_status(self, device_id: str, request: str, state: str, source: str, stream: str) -> bool:
        """Only the assigned device can authorize its current Galene publication."""
        attendee = self.attendees.get(device_id)
        if (
            self.ended
            or attendee is None
            or not attendee.next_slot
            or request != attendee.part_request
            or source not in attendee.galene_ids
            or state not in ("ready", "off", "failed")
            or (attendee.camera_source and attendee.camera_source != source)
        ):
            return False
        if state == "ready":
            if not stream or len(stream) > 128 or (source, stream) == attendee.retired_camera:
                return False
            if attendee.camera_stream and stream != attendee.camera_stream:
                attendee.retired_camera = attendee.camera_source, attendee.camera_stream
            attendee.camera_state = state
            attendee.camera_source = source
            attendee.camera_stream = stream
        else:
            if stream and attendee.camera_stream and attendee.camera_stream != stream:
                return False
            if state == "failed":
                report("room.camera.failed", level=logging.WARNING)
            attendee.stop_camera(state)
        self._effects.changed()
        return True

    def interrupt_camera(self, device_id: str) -> None:
        attendee = self.attendees.get(device_id)
        if attendee and attendee.camera_source:
            attendee.stop_camera("interrupted")
            self._effects.changed()

    def allow_offer(self, source: str, label: str, sdp: str, stream: str) -> bool:
        """Galene's present grant covers both tracks. Enforce their separate lifetimes."""
        media = {line.split(" ", 1)[0] for line in sdp.splitlines() if line.startswith("m=")}
        expected = "m=audio" if label == "camera" else "m=video"
        return media == {expected} and self.may_publish(source, label, stream)

    def may_publish(self, source: str, label: str, stream: str) -> bool:
        attendee = self.attendees.get(self._by_galene.get(source, ""))
        if self.ended or not attendee or attendee.state is not AttendeeState.ADMITTED or not stream:
            return False
        if label == "camera":
            if attendee.next_slot:
                return attendee.on_stage
            return attendee.live or not self.mics_locked
        return (
            label == f"participant-{attendee.next_slot}"
            and attendee.camera_source == source
            and attendee.camera_stream == stream
        )

    def end_part(self, devices: dict[int, str] | None = None) -> int:
        """Release only matching assignments when the caller owns a specific group."""
        ended = [
            a
            for a in self._admitted()
            if a.next_slot and (devices is None or devices.get(a.next_slot) == a.device_id)
        ]
        for attendee in ended:
            self._clear_next(attendee)
            attendee.part_holder = False
            self._effects.notify(attendee.device_id, {"type": "part_holder", "value": False})
        if devices is None:
            self.parts_ended += 1
        if devices is None or ended:
            self._effects.changed()
        return len(ended)

    def _unstage(self, attendee: Attendee) -> None:
        if attendee.on_stage:
            self.stage_slots = self.stage_slots - {attendee.next_slot}
            self._update_stage(attendee)

    def _clear_next(self, attendee: Attendee) -> None:
        if not attendee.next_slot:
            return
        self._unstage(attendee)
        attendee.next_slot = 0
        attendee.part_request = ""
        attendee.stop_camera("idle")
        self._sync_present(attendee)
        self._effects.notify(attendee.device_id, attendee.part_message())

    def set_stage_slots(self, slots: Iterable[int], devices: dict[int, str] | None = None) -> bool:
        """Validate ownership independently of optional video and transient connectivity."""
        requested = list(slots)
        if any(not valid_slot(slot) for slot in requested):
            return False
        stage = frozenset(requested)
        if len(stage) != len(requested) or (self.ended and stage):
            return False
        actual = {a.next_slot: a.device_id for a in self._admitted() if a.next_slot in stage}
        if stage != actual.keys() or (devices is not None and devices != actual):
            return False
        if stage != self.stage_slots:
            self.stage_slots = stage
            for attendee in self._admitted():
                self._update_stage(attendee)
            self._effects.changed()
        return True

    def _update_stage(self, attendee: Attendee) -> None:
        on_stage = attendee.next_slot in self.stage_slots
        if on_stage == attendee.on_stage:
            return
        if not on_stage and attendee.live:
            self.done(attendee.device_id)
        attendee.on_stage = on_stage
        self._effects.notify(
            attendee.device_id,
            {
                "type": "on_stage",
                "value": on_stage,
                "slot": attendee.next_slot,
                "request": attendee.part_request,
            },
        )

    def _should_present(self, attendee: Attendee) -> bool:
        return bool(attendee.next_slot) or attendee.live or not self.mics_locked

    def _sync_present(self, attendee: Attendee) -> None:
        if attendee.state is not AttendeeState.ADMITTED:
            return
        present = self._should_present(attendee)
        for galene_id in attendee.galene_ids:
            (self._effects.present if present else self._effects.unpresent)(galene_id)

    def lock_mics(self, locked: bool) -> None:
        """Locked (during the meeting): only called-on commenters and part-holders speak."""

        if self.mics_locked == locked:
            return
        self.mics_locked = locked
        for attendee in self._admitted():
            if attendee.next_slot or attendee.live:
                continue
            for galene_id in attendee.galene_ids:
                (self._effects.unpresent if locked else self._effects.present)(galene_id)
        self._effects.changed()

    def call_on(self, device_id: str) -> bool:
        attendee = self.attendees.get(device_id)
        if attendee is None or attendee.state is not AttendeeState.ADMITTED or not attendee.connected:
            return False
        if attendee.next_slot and not attendee.on_stage:
            return False
        # Several people may comment at once: the others keep the floor and their hands.
        if attendee.live:
            return True
        if not self._effects.can_notify(device_id):
            return False
        attendee.speaking_grant = secrets.token_urlsafe(16)
        self._lower(attendee)
        for galene_id in attendee.galene_ids:
            self._effects.present(galene_id)
        self._effects.notify(device_id, {"type": "called_on", "grant": attendee.speaking_grant})
        self._effects.changed()
        return True

    def done(self, device_id: str, *, grant: str | None = None) -> bool:
        attendee = self.attendees.get(device_id)
        if attendee is None or not attendee.live:
            return False
        if grant is not None and grant != attendee.speaking_grant:
            return False
        ended = attendee.speaking_grant
        attendee.speaking_grant = ""
        if not self._should_present(attendee):
            for galene_id in attendee.galene_ids:
                self._effects.unpresent(galene_id)
        self._effects.notify(device_id, {"type": "done", "grant": ended})
        self._effects.changed()
        return True

    def lower_hand(self, device_id: str) -> bool:
        attendee = self.attendees.get(device_id)
        if attendee is None or attendee.hand_raised_at is None:
            return False
        self._lower(attendee)
        self._effects.notify(device_id, {"type": "hand_lowered"})
        self._effects.changed()
        return True

    def lower_all_hands(self) -> int:
        raised = self.hands()
        for attendee in raised:
            self._lower(attendee)
            self._effects.notify(attendee.device_id, {"type": "hand_lowered"})
        if raised:
            self._effects.changed()
        return len(raised)

    def end(self) -> None:
        if self.ended:
            return
        self.ended = True
        self.end_part()
        for attendee in self.attendees.values():
            if attendee.state is not AttendeeState.REMOVED:
                self._effects.notify(attendee.device_id, {"type": "ended"})
        for member in self.staff.values():
            self._effects.notify_staff(member.device_id, {"type": "ended"})
        self._effects.changed()

    # ── stage devices and moderators ──────────────────────────────────────

    def staff_hello(self, connection: StaffConnection, secret: str) -> StaffDecision:
        """Only bind a returning connection after it proves its credential."""
        if self.ended:
            return StaffDecision(StaffStatus.REFUSED, reason="ended")
        try:
            role = StaffRole(connection.role)
        except ValueError:
            return StaffDecision(StaffStatus.REFUSED, reason="invalid role")
        if not connection.device_id:
            return StaffDecision(StaffStatus.REFUSED, reason="invalid device")
        now = self._clock()
        device = self.devices.get(connection.device_id, now)
        if device is None:
            member = self.staff.get(connection.device_id)
            if member and (previous := member.resume_application(connection, secret)):
                return StaffDecision(StaffStatus.PENDING, replaced=previous)
            return StaffDecision(StaffStatus.LOGIN)
        if device.role is not role:
            return StaffDecision(StaffStatus.LOGIN)
        if device.key_kind is KeyKind.ECDSA:
            connection.challenge = new_challenge()
            return StaffDecision(StaffStatus.CHALLENGE, challenge=connection.challenge)
        if self.devices.check_secret(device.device_id, secret, now) is None:
            return StaffDecision(StaffStatus.LOGIN)
        self._staff_ready(device, connection)
        return StaffDecision(StaffStatus.READY)

    def staff_proof(self, connection: StaffConnection, signature: str) -> StaffDecision:
        challenge, connection.challenge = connection.challenge, ""
        if self.ended or not challenge:
            return StaffDecision(StaffStatus.REFUSED)
        device = self.devices.check_signature(connection.device_id, challenge, signature, self._clock())
        if device is None or device.role.value != connection.role:
            self.disconnect_staff(connection)
            return StaffDecision(StaffStatus.LOGIN, reason="signature")
        self._staff_ready(device, connection)
        return StaffDecision(StaffStatus.READY)

    def staff_login(
        self, connection: StaffConnection, name: str, password: str, *, key_kind: str, key: str
    ) -> StaffDecision:
        """Register a new device. A remembered key must be explicitly revoked before replacement."""
        device_id = connection.device_id
        if self.ended:
            return StaffDecision(StaffStatus.REFUSED, reason="ended")
        try:
            staff_role = StaffRole(connection.role)
            kind = KeyKind(key_kind)
        except ValueError:
            return StaffDecision(StaffStatus.REFUSED, reason="invalid request")
        name = clean_name(name)
        if not device_id or not name:
            return StaffDecision(StaffStatus.REFUSED, reason="name required")
        if not self.password_ok(password):
            return StaffDecision(StaffStatus.LOGIN, reason="password")
        # A reconnect can reach the loop just before the expiry callback.
        self.expire_devices()
        now = self._clock()
        if device_id in self.staff or self.devices.get(device_id, now) is not None:
            return StaffDecision(StaffStatus.REFUSED, reason="registered")
        if kind is KeyKind.ECDSA and load_public_key(key) is None:
            return StaffDecision(StaffStatus.REFUSED, reason="invalid key")
        if kind is KeyKind.SECRET:
            if len(key) < 16:
                return StaffDecision(StaffStatus.REFUSED, reason="invalid key")
            key = secret_hash(key)
        if sum(1 for m in self.staff.values() if m.pending) >= MAX_PENDING_STAFF:
            return StaffDecision(StaffStatus.REFUSED, reason="too many requests")
        self.staff[device_id] = StaffMember(
            device_id,
            staff_role,
            name,
            network=connection.network,
            applicant=connection,
            key_kind=kind,
            key=key,
            requested_at=now,
        )
        self._effects.changed()
        return StaffDecision(StaffStatus.PENDING)

    def approve_staff(self, device_id: str) -> bool:
        """The operator approves a pending device: it is remembered from now on."""

        member = self.staff.get(device_id)
        if self.ended or member is None or member.applicant is None or not member.pending:
            return False
        applicant = member.applicant
        now = self._clock()
        if self.devices.get(device_id, now) is not None:
            return False
        device = ApprovedDevice(
            device_id,
            member.role,
            member.name,
            member.key_kind,
            member.key,
            approved_at=now,
            last_seen=now,
            last_network=member.network,
        )
        evicted = self.devices.approve(device)
        if evicted is not None:
            self._retire_staff(evicted)
        self._devices_changed()
        if member.key_kind is KeyKind.ECDSA:
            # Approval remembers the key. Only the applicant receives this challenge.
            applicant.challenge = new_challenge()
            self._effects.notify_staff(device_id, {"type": "challenge", "challenge": applicant.challenge})
        else:
            member.applicant = None
            member.verified.add(applicant)
            self._effects.notify_staff(device_id, {"type": "ready"})
        self._effects.changed()
        return True

    def refuse_staff(self, device_id: str) -> bool:
        member = self.staff.get(device_id)
        if member is None or not member.pending:
            return False
        del self.staff[device_id]
        self._effects.notify_staff(device_id, {"type": "refused"})
        self._effects.changed()
        return True

    def device_expiry_delay(self) -> float | None:
        deadline = self.devices.next_expiry()
        return None if deadline is None else max(0.0, deadline - self._clock())

    def expire_devices(self) -> None:
        expired = self.devices.prune(self._clock())
        if not expired:
            return
        for device_id in expired:
            self._retire_staff(device_id)
        self._devices_changed()
        self._effects.changed()

    def _retire_staff(self, device_id: str) -> bool:
        if self.staff.pop(device_id, None) is None:
            return False
        self._effects.notify_staff(device_id, {"type": "removed"})
        return True

    def remove_device(self, device_id: str) -> bool:
        """Forget an approved device; if it is online, its page closes at once."""

        removed = self.devices.remove(device_id)
        if removed:
            self._devices_changed()
        if self._retire_staff(device_id):
            removed = True
        if removed:
            self._effects.changed()
        return removed

    def forget_all_devices(self) -> None:
        """New link: every approved device must be approved again."""

        for device_id in list(self.staff):
            self._retire_staff(device_id)
        self.devices.clear()
        self._devices_changed()
        self._effects.changed()

    def disconnect_staff(self, connection: StaffConnection) -> None:
        connection.challenge = ""
        member = self.staff.get(connection.device_id)
        if member is None:
            return
        if member.applicant is connection:
            member.applicant = None
        elif connection in member.verified:
            member.verified.remove(connection)
        else:
            return
        if not member.verified and member.applicant is None:
            del self.staff[connection.device_id]
        self._effects.changed()

    def staff_role(self, connection: StaffConnection) -> StaffRole | None:
        member = self.staff.get(connection.device_id)
        if member is None or connection not in member.verified or not self._approved(connection.device_id):
            return None
        return member.role

    def staff_video_token(self, connection: StaffConnection) -> str:
        """A watch-only join token for a verified stage or moderator page; empty for others.

        Its device is not an attendee: it is neither listed nor counted.
        """
        if self.staff_role(connection) is None:
            return ""
        device_id = connection.device_id
        return self._mint(self.staff[device_id].name, OBSERVE, STAFF_VIDEO_PREFIX + device_id)

    def staff_may_watch(self, video_device: str) -> bool:
        return self._approved(video_device.removeprefix(STAFF_VIDEO_PREFIX))

    def _approved(self, device_id: str) -> bool:
        return not self.ended and self.devices.get(device_id, self._clock()) is not None

    def moderator_command(self, connection: StaffConnection, name: str, args: Iterable[Any]) -> bool:
        if self.staff_role(connection) is not StaffRole.MODERATOR or name not in MODERATOR_COMMANDS:
            return False
        args = list(args)
        if name == "lock_mics":
            self.lock_mics(bool(args[0]) if args else True)
            return True
        if name in ("admit_all", "lower_all_hands", "end_part"):
            getattr(self, name)()
            return True
        if name in ("set_part_holder", "set_next"):
            if len(args) != 2 or not isinstance(args[0], str) or not isinstance(args[1], bool):
                return False
            return bool(getattr(self, name)(args[0], bool(args[1])))
        if len(args) != 1 or not isinstance(args[0], str):
            return False
        return bool(getattr(self, name)(args[0]))

    def _staff_ready(self, device: ApprovedDevice, connection: StaffConnection) -> None:
        member = self.staff.get(device.device_id)
        if member is None:
            member = self.staff[device.device_id] = StaffMember(device.device_id, device.role, device.name)
        if member.applicant is connection:
            member.applicant = None
        member.verified.add(connection)
        member.network_changed = self.devices.seen(device.device_id, connection.network, self._clock())
        self._devices_changed()
        self._effects.changed()

    def _devices_changed(self) -> None:
        self._effects.devices_changed(self.devices.to_json())

    # ── attendance ────────────────────────────────────────────────────────

    def _counted(self, attendee: Attendee, now: float) -> bool:
        if attendee.state is not AttendeeState.ADMITTED:
            return False
        if attendee.connected:
            return True
        since = attendee.disconnected_at if attendee.disconnected_at is not None else attendee.admitted_at
        return since is not None and now - since < RECONNECT_GRACE_S

    def totals(self) -> dict[str, int]:
        """People watching now (each device's count) and the devices they watch on."""

        now = self._clock()
        counted = [a for a in self.attendees.values() if self._counted(a, now)]
        return {"people": sum(a.count for a in counted), "devices": len(counted)}

    def take_official_count(self, at: str) -> dict[str, Any]:
        """The official attendance, taken at 0.75 of the meeting; moderators see it too."""

        self.official_count = {**self.totals(), "at": at}
        for member in self.staff.values():
            if member.role is StaffRole.MODERATOR and member.verified:
                self._effects.notify_staff(
                    member.device_id, {"type": "official_count", **self.official_count}
                )
        self._effects.changed()
        return dict(self.official_count)

    # ── Solin restarts during a meeting ───────────────────────────────────

    def export_admitted(self) -> list[dict[str, Any]]:
        """Who was admitted, so a restarted Solin lets them straight back in."""

        return [
            {
                "device": a.device_id,
                "secret": a.secret_hash,
                "name": a.name,
                "count": a.count,
                "partHolder": a.part_holder,
            }
            for a in self.attendees.values()
            if a.state is AttendeeState.ADMITTED
        ]

    def restore_admitted(self, rows: Iterable[Any]) -> int:
        restored = 0
        now = self._clock()
        for row in rows:
            if not isinstance(row, dict):
                continue
            device_id, secret, name = (
                str(row.get("device") or ""),
                str(row.get("secret") or ""),
                clean_name(str(row.get("name") or "")),
            )
            count = clean_count(row.get("count"))
            if not device_id or len(secret) != 64 or not name or count is None or device_id in self.attendees:
                continue
            self.attendees[device_id] = Attendee(
                device_id=device_id,
                name=name,
                secret_hash=secret,
                count=count,
                state=AttendeeState.ADMITTED,
                requested_at=now,
                admitted_at=now,
                part_holder=bool(row.get("partHolder")),
                disconnected_at=now,
            )
            restored += 1
        if restored:
            self._effects.changed()
        return restored

    # ── Galene side ───────────────────────────────────────────────────────

    def _detach_source(self, attendee: Attendee, source: str, *, switched: bool) -> None:
        self._by_galene.pop(source)
        attendee.galene_ids.discard(source)
        if not attendee.connected:
            attendee.speaking_grant = ""
            attendee.disconnected_at = self._clock()
        if not attendee.next_slot:
            return
        if switched and (not attendee.connected or attendee.camera_source == source):
            self._clear_next(attendee)
            return
        if attendee.camera_source == source:
            attendee.stop_camera("interrupted")
        if not attendee.connected:
            report("room.part.media_disconnected")
        self._effects.notify(attendee.device_id, attendee.part_message())

    def drop_source(self, device_id: str, source: str) -> None:
        """Release a connection already known to be dead, ahead of Galene's own notice."""
        if self._by_galene.get(source) == device_id:
            self._detach_source(self.attendees[device_id], source, switched=False)
            self._effects.changed()

    def on_galene_user(self, kind: str, user: GaleneUser) -> None:
        """Track Galene clients: their marked device maps them to attendees."""
        device_id = str(user.data.get("device") or "")
        previous = self._by_galene.get(user.id)
        if kind == "delete":
            # A delayed delete for the former owner must not detach its successor.
            if previous and (not device_id or previous == device_id):
                self._detach_source(self.attendees[previous], user.id, switched=False)
                self._effects.changed()
            return
        if previous and previous != device_id:
            self._detach_source(self.attendees[previous], user.id, switched=True)
            self._effects.changed()
        attendee = self.attendees.get(device_id)
        if attendee is None or attendee.state is not AttendeeState.ADMITTED:
            if device_id and attendee is not None and attendee.state is AttendeeState.REMOVED:
                self._effects.kick(user.id, "Removed from the meeting")
            return
        new_client = user.id not in attendee.galene_ids
        self._by_galene[user.id] = device_id
        attendee.galene_ids.add(user.id)
        attendee.disconnected_at = None
        should_present = self._should_present(attendee)
        if new_client and should_present != user.present:
            (self._effects.present if should_present else self._effects.unpresent)(user.id)
        elif not should_present and user.present:
            # Never let a client keep a microphone it was not given.
            self._effects.unpresent(user.id)
        if new_client and attendee.next_slot:
            self._effects.notify(device_id, attendee.part_message() | {"source": user.id})
        self._track_hand(attendee, user.data.get("raisehand"))
        self._effects.changed()

    def _track_hand(self, attendee: Attendee, value: Any) -> None:
        if not value:
            attendee.hand_raised_at = attendee.hand_value = attendee.hand_lowered = None
            return
        if value == attendee.hand_lowered or attendee.live:
            return  # stale: the hall already lowered this raise (or called on them)
        if attendee.hand_raised_at is None or value != attendee.hand_value:
            if attendee.hand_raised_at is None:
                attendee.hand_raised_at = self._clock()
            attendee.hand_value = value

    def _lower(self, attendee: Attendee) -> None:
        if attendee.hand_value is not None:
            attendee.hand_lowered = attendee.hand_value
        attendee.hand_raised_at = attendee.hand_value = None

    # ── views ─────────────────────────────────────────────────────────────

    def _admitted(self) -> Iterable[Attendee]:
        return [a for a in self.attendees.values() if a.state is AttendeeState.ADMITTED]

    def hands(self) -> list[Attendee]:
        raised = [a for a in self._admitted() if a.hand_raised_at is not None]
        return sorted(raised, key=lambda a: a.hand_raised_at or 0.0)

    def _staff_rows(self) -> list[dict[str, Any]]:
        online = [m for m in self.staff.values() if m.verified and self._approved(m.device_id)]
        return [
            {"device": m.device_id, "name": m.name, "role": m.role.value, "networkChanged": m.network_changed}
            for m in sorted(online, key=lambda m: (m.role.value, m.name.casefold()))
        ]

    def snapshot(self) -> dict[str, Any]:
        def row(a: Attendee) -> dict[str, Any]:
            return {
                "device": a.device_id,
                "name": a.name,
                "state": a.state.value,
                "count": a.count,
                "connected": a.connected,
                "live": a.live,
                "canCall": a.connected and not a.next_slot and self._effects.can_notify(a.device_id),
                "partHolder": a.part_holder,
                "nextSlot": a.next_slot,
                "onStage": a.on_stage,
                "galeneIds": sorted(a.galene_ids),
                "cameraState": a.camera_state,
                "cameraReady": a.camera_state == "ready",
                "cameraSource": a.camera_source,
                "cameraStream": a.camera_stream,
                "hand": a.hand_raised_at is not None,
            }

        lobby = sorted(
            (a for a in self.attendees.values() if a.state is AttendeeState.LOBBY),
            key=lambda a: a.requested_at,
        )
        admitted = sorted(self._admitted(), key=lambda a: a.name.casefold())
        pending = sorted((m for m in self.staff.values() if m.pending), key=lambda m: m.requested_at)
        now = self._clock()
        return {
            "micsLocked": self.mics_locked,
            "ended": self.ended,
            "lobby": [row(a) for a in lobby],
            "attendees": [row(a) for a in admitted],
            "hands": [row(a) for a in self.hands()],
            "connected": sum(1 for a in admitted if a.connected),
            **self.totals(),
            "live": [a.device_id for a in admitted if a.live],
            "next": [row(a) for a in sorted((a for a in admitted if a.next_slot), key=lambda a: a.next_slot)],
            "stageSlots": sorted(self.stage_slots),
            "partsEnded": self.parts_ended,
            "slotCount": SLOT_COUNT,
            "staffRequests": [{"device": m.device_id, "name": m.name, "role": m.role.value} for m in pending],
            "staff": self._staff_rows(),
            "approvedDevices": [
                {
                    "device": d.device_id,
                    "name": d.name,
                    "role": d.role.value,
                    "lastSeen": d.last_seen,
                    "online": d.device_id in self.staff and bool(self.staff[d.device_id].verified),
                }
                for d in self.devices.all(now)
            ],
            "officialCount": dict(self.official_count) if self.official_count else None,
        }

    def moderator_view(self) -> dict[str, Any]:
        """What a remote moderator's page shows (no approved-device list, no pending staff)."""

        snapshot = self.snapshot()
        snapshot.pop("approvedDevices", None)
        snapshot.pop("staffRequests", None)
        snapshot["staff"] = [{"name": row["name"], "role": row["role"]} for row in snapshot["staff"]]
        return snapshot

    def stage_view(self) -> dict[str, Any]:
        """The read-only stage page: raised hands in order, then everyone else present."""

        hands = self.hands()
        raised = {a.device_id for a in hands}
        others = sorted(
            (a for a in self._admitted() if a.device_id not in raised), key=lambda a: a.name.casefold()
        )
        return {"hands": [a.name for a in hands], "others": [a.name for a in others], "ended": self.ended}
