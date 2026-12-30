"""Meeting access rules: password, attendance count, stage/moderator approval, moderator power."""

from __future__ import annotations

import base64
from typing import Any

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from solin.core.hosted_meeting.devices import (
    APPROVAL_LIFETIME_S,
    MAX_DEVICES,
    DeviceRegistry,
    challenge_message,
)
from solin.core.hosted_meeting.galene_client import GaleneUser
from solin.core.hosted_meeting.meeting_core import (
    RECONNECT_GRACE_S,
    STAFF_VIDEO_PREFIX,
    JoinStatus,
    MeetingCore,
    StaffConnection,
    StaffStatus,
)
from solin.core.hosted_meeting.tokens import OBSERVE

SECRET = "s" * 32
STAFF_SECRET = "t" * 32
PASSWORD = "482913"


class Effects:
    def __init__(self) -> None:
        self.notes: list[tuple[str, dict[str, Any]]] = []
        self.staff_notes: list[tuple[str, dict[str, Any]]] = []
        self.actions: list[tuple[str, str]] = []
        self.devices: list[list[dict[str, Any]]] = []

    def can_notify(self, device_id: str) -> bool:
        return True

    def notify(self, device_id, message):
        self.notes.append((device_id, message))

    def notify_staff(self, device_id, message):
        self.staff_notes.append((device_id, message))

    def present(self, galene_id):
        self.actions.append(("present", galene_id))

    def unpresent(self, galene_id):
        self.actions.append(("unpresent", galene_id))

    def kick(self, galene_id, reason):
        self.actions.append(("kick", galene_id))

    def changed(self):
        pass

    def devices_changed(self, devices):
        self.devices.append(devices)


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def core(clock):
    meeting = MeetingCore(
        Effects(), lambda name, perms, device: f"token:{name}", clock=clock, password=PASSWORD
    )
    meeting.fx = meeting._effects  # type: ignore[attr-defined]
    return meeting


def join(core, device, name="Ana", count=1, password=PASSWORD):
    return core.request_join(device, SECRET, name, password=password, count=count)


def connect(core, device, galene_id):
    core.on_galene_user("add", GaleneUser(id=galene_id, username="x", data={"device": device}))


# ── password and count ───────────────────────────────────────────────────


def test_attendees_need_the_password(core):
    assert join(core, "d1", password="000000").reason == "password"
    assert join(core, "d1", password="").reason == "password"
    assert join(core, "d1", password=" 482913 ").status is JoinStatus.LOBBY


@pytest.mark.parametrize("count", [None, -1, 21, "x", True, 2.5])
def test_the_count_is_required_and_bounded(core, count):
    decision = join(core, "d1", count=count)
    if count == 2.5:  # a number is truncated, like the page's number field
        assert decision.status is JoinStatus.LOBBY
    else:
        assert decision.reason == "count required"


def test_already_counted_is_zero_and_the_count_never_changes(core):
    assert join(core, "d1", count=0).status is JoinStatus.LOBBY
    assert join(core, "d1", count=5).status is JoinStatus.LOBBY  # the page reloaded
    assert core.snapshot()["lobby"][0]["count"] == 0


def test_a_waiting_or_admitted_device_returns_without_the_password(core):
    join(core, "d1")
    assert core.request_join("d1", SECRET, "Ana").status is JoinStatus.LOBBY
    core.admit("d1")
    assert core.request_join("d1", SECRET, "Ana").status is JoinStatus.ADMITTED


def test_a_new_password_keeps_people_in(core):
    join(core, "d1")
    core.admit("d1")
    core.set_password("777777")
    assert core.request_join("d1", SECRET, "Ana").status is JoinStatus.ADMITTED
    assert join(core, "d2").reason == "password"
    assert join(core, "d2", password="777777").status is JoinStatus.LOBBY


def test_totals_count_people_and_keep_dropped_connections_for_a_while(core, clock):
    for device, count in (("d1", 3), ("d2", 1), ("d3", 0)):
        join(core, device, name=device, count=count)
        core.admit(device)
        connect(core, device, f"g-{device}")
    join(core, "d4", name="waiting", count=4)  # in the lobby: not counted
    assert core.totals() == {"people": 4, "devices": 3}
    core.on_galene_user("delete", GaleneUser(id="g-d1", username="x", data={}))
    clock.now += RECONNECT_GRACE_S - 1
    assert core.totals() == {"people": 4, "devices": 3}
    clock.now += 2
    assert core.totals() == {"people": 1, "devices": 2}


def test_the_official_count_reaches_moderators(core):
    join(core, "d1", count=2)
    core.admit("d1")
    registry_moderator(core, "m1")
    count = core.take_official_count("2026-11-18T21:00-03:00")
    assert count == {"people": 2, "devices": 1, "at": "2026-11-18T21:00-03:00"}
    assert ("m1", {"type": "official_count", **count}) in core.fx.staff_notes
    assert core.snapshot()["officialCount"] == count


def test_admitted_people_survive_a_restart(core, clock):
    join(core, "d1", count=3)
    core.admit("d1")
    rows = core.export_admitted()
    restarted = MeetingCore(
        Effects(), lambda name, perms, device: f"token:{name}", clock=clock, password=PASSWORD
    )
    assert restarted.restore_admitted(rows) == 1
    assert restarted.request_join("d1", SECRET, "Ana").status is JoinStatus.ADMITTED
    assert restarted.totals() == {"people": 3, "devices": 1}  # counted while they reconnect
    assert restarted.restore_admitted([{"device": "x", "secret": "short", "name": "X", "count": 1}]) == 0


# ── stage devices and moderators ─────────────────────────────────────────


def registry_moderator(core, device_id, *, network="198.51.100.0/24"):
    """A moderator that logged in with a secret, was approved and is online."""

    session = StaffConnection(device_id, "moderator", network)
    assert core.staff_hello(session, "").status is StaffStatus.LOGIN
    assert (
        core.staff_login(
            session,
            "Irmão Lima",
            PASSWORD,
            key_kind="secret",
            key=STAFF_SECRET,
        ).status
        is StaffStatus.PENDING
    )
    assert core.approve_staff(device_id)
    return session


def test_staff_need_the_password_and_the_operators_approval(core):
    stage = StaffConnection("s1", "stage", "n")
    assert core.staff_hello(stage, "").status is StaffStatus.LOGIN
    assert core.staff_login(stage, "Tablet", "bad", key_kind="secret", key=STAFF_SECRET).reason == "password"
    assert (
        core.staff_login(stage, "Tablet", PASSWORD, key_kind="secret", key=STAFF_SECRET).status
        is StaffStatus.PENDING
    )
    assert core.snapshot()["staffRequests"] == [{"device": "s1", "name": "Tablet", "role": "stage"}]
    assert core.staff_role(stage) is None  # nothing before approval
    assert core.approve_staff("s1")
    assert core.fx.staff_notes[-1] == ("s1", {"type": "ready"})
    assert core.staff_role(stage).value == "stage"
    assert core.snapshot()["staff"] == [
        {"device": "s1", "name": "Tablet", "role": "stage", "networkChanged": False}
    ]
    assert core.fx.devices[-1][0]["device_id"] == "s1"


def test_a_remembered_device_skips_password_and_approval(core, clock):
    registry_moderator(core, "m1")
    devices = DeviceRegistry.from_json(core.devices.to_json())
    later = MeetingCore(Effects(), lambda n, p, device: "t", clock=clock, password="other", devices=devices)
    assert (
        later.staff_hello(StaffConnection("m1", "moderator", "198.51.100.0/24"), STAFF_SECRET).status
        is StaffStatus.READY
    )
    assert later.staff_hello(StaffConnection("m1", "moderator", "x"), "wrong" * 8).status is StaffStatus.LOGIN
    assert (
        later.staff_hello(StaffConnection("m1", "stage", "x"), STAFF_SECRET).status is StaffStatus.LOGIN
    )  # other role


def test_a_moderator_on_a_new_network_is_flagged(core, clock):
    session = registry_moderator(core, "m1", network="198.51.100.0/24")
    core.disconnect_staff(session)
    assert (
        core.staff_hello(StaffConnection("m1", "moderator", "203.0.113.0/24"), STAFF_SECRET).status
        is StaffStatus.READY
    )
    assert core.snapshot()["staff"][0]["networkChanged"] is True


def test_refused_and_removed_devices(core):
    stage = StaffConnection("s1", "stage", "n")
    core.staff_login(stage, "Tablet", PASSWORD, key_kind="secret", key=STAFF_SECRET)
    assert core.refuse_staff("s1")
    assert core.fx.staff_notes[-1] == ("s1", {"type": "refused"})
    session = registry_moderator(core, "m1")
    assert core.remove_device("m1")
    assert core.fx.staff_notes[-1] == ("m1", {"type": "removed"})
    assert core.devices.get("m1", core._clock()) is None
    assert core.moderator_command(session, "admit_all", []) is False


def test_only_verified_staff_may_watch_and_they_are_never_attendees(core):
    minted = []
    core._mint = lambda *claims: minted.append(claims) or "token"
    stage = StaffConnection("s1", "stage", "n")
    assert core.staff_video_token(stage) == ""
    core.staff_login(stage, "Tablet", PASSWORD, key_kind="secret", key=STAFF_SECRET)
    assert core.staff_video_token(stage) == ""  # still waiting for approval
    assert core.approve_staff("s1")
    assert core.staff_video_token(stage) == "token"
    ((name, permissions, device),) = minted
    assert (name, permissions) == ("Tablet", OBSERVE)
    core.on_galene_user("add", GaleneUser("g1", name, data={"device": device}))
    assert core.snapshot()["attendees"] == [] and core.totals() == {"people": 0, "devices": 0}
    assert core.staff_may_watch(device)
    core.disconnect_staff(stage)
    assert core.staff_may_watch(device)  # the video outlives a dropped staff connection
    assert core.staff_video_token(stage) == ""
    assert core.remove_device("s1")
    assert not core.staff_may_watch(device)


def test_staff_video_stops_with_the_meeting(core):
    session = registry_moderator(core, "m1")
    core.end()
    assert core.staff_video_token(session) == ""
    assert not core.staff_may_watch(STAFF_VIDEO_PREFIX + "m1")


def test_expired_approval_blocks_access_even_before_the_deadline_callback(core, clock):
    session = registry_moderator(core, "first")
    clock.now += 1
    other = registry_moderator(core, "second")
    clock.now += APPROVAL_LIFETIME_S - 1
    assert not core.staff_video_token(session)
    assert not core.moderator_command(session, "lock_mics", [False])
    assert not core.staff_may_watch(STAFF_VIDEO_PREFIX + "first")
    assert [m["device"] for m in core.snapshot()["staff"]] == ["second"]
    assert core.staff_video_token(other)
    assert core.mics_locked


def test_expiry_retires_only_due_sessions_and_allows_fresh_approval(core, clock):
    first = registry_moderator(core, "first")
    registry_moderator(core, "same-time")
    clock.now += 10
    second = registry_moderator(core, "second")
    clock.now += APPROVAL_LIFETIME_S - 10
    core.expire_devices()
    assert {device for device, msg in core.fx.staff_notes if msg["type"] == "removed"} == {
        "first",
        "same-time",
    }
    assert [d["device_id"] for d in core.fx.devices[-1]] == ["second"]
    assert core.staff_role(second) is not None
    assert [m["device"] for m in core.snapshot()["staff"]] == ["second"]
    replacement = registry_moderator(core, "first")
    assert core.staff_role(first) is None
    assert core.staff_role(replacement) is not None
    clock.now += 10
    core.expire_devices()
    assert core.staff_role(second) is None
    assert core.staff_role(replacement) is not None


@pytest.mark.parametrize("clock_change", [1, -2])
def test_approval_at_capacity_retires_only_the_least_recent_device(core, clock, clock_change):
    first = registry_moderator(core, "first")
    clock.now += 1
    for index in range(MAX_DEVICES - 2):
        core.disconnect_staff(registry_moderator(core, f"offline-{index}"))
    other = registry_moderator(core, "other")
    # Even if the wall clock moves back, the new approval must survive.
    clock.now += clock_change
    newest = registry_moderator(core, "newest")
    assert [device for device, msg in core.fx.staff_notes if msg["type"] == "removed"] == ["first"]
    assert core.staff_role(first) is None
    assert core.staff_role(other) is not None
    assert core.staff_role(newest) is not None
    assert len(core.fx.devices[-1]) == MAX_DEVICES
    assert core.staff_role(registry_moderator(core, "first")) is not None


def test_an_attendee_cannot_pose_as_a_staff_device(core):
    assert join(core, STAFF_VIDEO_PREFIX + "m1").status is JoinStatus.REFUSED


def test_new_link_forgets_every_device(core):
    registry_moderator(core, "m1")
    core.forget_all_devices()
    assert core.devices.to_json() == [] and core.staff == {}
    assert ("m1", {"type": "removed"}) in core.fx.staff_notes


def test_moderators_have_the_operators_power_over_people_only(core):
    session = registry_moderator(core, "m1")
    join(core, "d1")
    assert core.moderator_command(session, "admit", ["d1"])
    connect(core, "d1", "g1")
    assert core.moderator_command(session, "call_on", ["d1"])
    assert core.moderator_command(session, "done", ["d1"])
    assert core.moderator_command(session, "lower_all_hands", [])
    assert (
        core.moderator_command(session, "set_part_holder", ["d1", True]) and core.attendees["d1"].part_holder
    )
    assert core.moderator_command(session, "set_part_holder", ["d1"]) is False
    assert core.moderator_command(session, "set_next", ["d1", True]) and core.attendees["d1"].next_slot == 1
    assert core.moderator_command(session, "end_part", []) and not core.attendees["d1"].part_holder
    assert core.moderator_command(session, "lock_mics", [False]) and core.mics_locked is False
    assert core.moderator_command(session, "remove", ["d1"])
    for forbidden in (
        "set_stage_slots",
        "show_part",
        "end",
        "rename",
        "approve_staff",
        "forget_all_devices",
        "take_official_count",
    ):
        assert core.moderator_command(session, forbidden, ["d1"]) is False
    assert core.ended is False


def test_stage_devices_cannot_moderate(core):
    stage = StaffConnection("s1", "stage", "n")
    core.staff_login(stage, "Tablet", PASSWORD, key_kind="secret", key=STAFF_SECRET)
    core.approve_staff("s1")
    join(core, "d1")
    assert core.moderator_command(stage, "admit", ["d1"]) is False


def _signature(private_key: ec.EllipticCurvePrivateKey, challenge: str) -> str:
    """What WebCrypto produces: raw r||s."""

    der = private_key.sign(challenge_message(challenge), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    return base64.b64encode(r.to_bytes(32, "big") + s.to_bytes(32, "big")).decode()


def _spki(private_key: ec.EllipticCurvePrivateKey) -> str:
    raw = private_key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return base64.b64encode(raw).decode()


def test_a_moderator_device_key_must_sign_every_visit(core, clock):
    session = StaffConnection("m1", "moderator", "n")
    key = ec.generate_private_key(ec.SECP256R1())
    assert (
        core.staff_login(session, "Lima", PASSWORD, key_kind="ecdsa", key=_spki(key)).status
        is StaffStatus.PENDING
    )
    assert core.approve_staff("m1")
    challenge = core.fx.staff_notes[-1][1]["challenge"]
    assert core.staff_role(session) is None  # approved, but the key is not proven yet
    assert core.staff_proof(session, _signature(key, challenge)).status is StaffStatus.READY
    assert core.staff_role(session).value == "moderator"

    # Next visit: a fresh challenge; another device's key (a copied identity) fails.
    core.disconnect_staff(session)
    session = StaffConnection("m1", "moderator", "n")
    decision = core.staff_hello(session, "")
    assert decision.status is StaffStatus.CHALLENGE
    impostor = ec.generate_private_key(ec.SECP256R1())
    assert core.staff_proof(session, _signature(impostor, decision.challenge)).status is StaffStatus.LOGIN
    session = StaffConnection("m1", "moderator", "n")
    decision = core.staff_hello(session, "")
    assert core.staff_proof(session, _signature(key, "a-different-challenge")).status is StaffStatus.LOGIN
    session = StaffConnection("m1", "moderator", "n")
    decision = core.staff_hello(session, "")
    assert core.staff_proof(session, _signature(key, decision.challenge)).status is StaffStatus.READY


def test_bad_keys_are_refused(core):
    session = StaffConnection("m1", "moderator", "n")
    rsa_like = base64.b64encode(b"not a key").decode()
    assert core.staff_login(session, "Lima", PASSWORD, key_kind="ecdsa", key=rsa_like).reason == "invalid key"
    assert core.staff_login(session, "Lima", PASSWORD, key_kind="secret", key="short").reason == "invalid key"


def test_moderator_roster_contains_only_the_public_staff_fields(core):
    registry_moderator(core, "m1")
    assert core.moderator_view()["staff"] == [{"name": "Irmão Lima", "role": "moderator"}]
    assert core.snapshot()["staff"][0]["device"] == "m1"


def test_an_existing_staff_registration_cannot_be_replaced(core):
    session = registry_moderator(core, "m1")
    before = core.devices.to_json()
    other = StaffConnection("m1", "stage", "n")
    result = core.staff_login(other, "New", PASSWORD, key_kind="secret", key="k" * 32)
    assert result.status is StaffStatus.REFUSED
    assert not core.approve_staff("m1")
    assert core.devices.to_json() == before
    assert core.staff_role(session).value == "moderator"


def test_staff_reauthentication_keeps_the_original_connection_active(core):
    session = StaffConnection("m1", "moderator", "n")
    key = ec.generate_private_key(ec.SECP256R1())
    core.staff_login(session, "Lima", PASSWORD, key_kind="ecdsa", key=_spki(key))
    assert core.approve_staff("m1")
    proof = _signature(key, core.fx.staff_notes[-1][1]["challenge"])
    assert core.staff_proof(session, proof).status is StaffStatus.READY
    before = core.snapshot()["staff"]
    assert before
    second = StaffConnection("m1", "moderator", "n")
    third = StaffConnection("m1", "moderator", "n")
    request = core.staff_hello(second, "")
    assert request.status is StaffStatus.CHALLENGE
    assert core.staff_hello(third, "").status is StaffStatus.CHALLENGE
    assert not core.moderator_command(second, "lock_mics", [False])
    assert core.staff_proof(third, _signature(key, request.challenge)).status is StaffStatus.LOGIN
    assert core.staff_role(third) is None
    assert core.staff_role(session) is not None
    assert core.staff_proof(second, _signature(key, request.challenge)).status is StaffStatus.READY
    core.disconnect_staff(second)
    assert core.staff_role(session) is not None
    assert core.snapshot()["staff"] == before

    core.remove_device("m1")
    registry_moderator(core, "m1")
    assert core.staff_role(session) is None


def test_resuming_a_pending_moderator_still_requires_approval_and_the_original_key(core):
    page = "a" * 32
    key = ec.generate_private_key(ec.SECP256R1())
    first = StaffConnection("m1", "moderator", "old", page=page)
    core.staff_login(first, "Lima", PASSWORD, key_kind="ecdsa", key=_spki(key))
    for role, other_page in (("stage", page), ("moderator", "b" * 32)):
        other = StaffConnection("m1", role, "new", page=other_page)
        assert core.staff_hello(other, "").status is StaffStatus.LOGIN

    current = StaffConnection("m1", "moderator", "new", page=page)
    assert core.staff_hello(current, "").status is StaffStatus.PENDING
    core.disconnect_staff(first)
    assert core.staff_role(current) is None
    assert core.approve_staff("m1")
    challenge = core.fx.staff_notes[-1][1]["challenge"]
    assert core.staff_role(current) is None
    assert core.staff_proof(current, _signature(key, challenge)).status is StaffStatus.READY
    assert core.staff_role(first) is None


def test_pending_staff_request_cannot_be_replaced_by_another_applicant(core):
    first = StaffConnection("s", "stage", "n")
    second = StaffConnection("s", "stage", "n")
    assert (
        core.staff_login(first, "One", PASSWORD, key_kind="secret", key=STAFF_SECRET).status
        is StaffStatus.PENDING
    )
    assert core.staff_hello(second, "").status is StaffStatus.LOGIN
    assert (
        core.staff_login(second, "Two", PASSWORD, key_kind="secret", key="b" * 32).status
        is StaffStatus.REFUSED
    )
    core.disconnect_staff(second)
    assert core.approve_staff("s")
    assert core.staff_role(second) is None
    assert core.staff_role(first) is not None
    core.disconnect_staff(first)
    assert (
        core.staff_login(second, "Two", PASSWORD, key_kind="secret", key="b" * 32).status
        is StaffStatus.REFUSED
    )
