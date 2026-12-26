from __future__ import annotations

from typing import Any

import pytest

from solin.core.hosted_meeting.galene_client import GaleneUser
from solin.core.hosted_meeting.meeting_core import JoinStatus, MeetingCore

SECRET = "s" * 32


class Effects:
    def __init__(self) -> None:
        self.notes: list[tuple[str, dict[str, Any]]] = []
        self.staff_notes: list[tuple[str, dict[str, Any]]] = []
        self.actions: list[tuple[str, str]] = []
        self.devices: list[list[dict[str, Any]]] = []
        self.changes = 0

    def can_notify(self, device_id: str) -> bool:
        return True

    def notify(self, device_id: str, message: dict[str, Any]) -> None:
        self.notes.append((device_id, message))

    def notify_staff(self, device_id: str, message: dict[str, Any]) -> None:
        self.staff_notes.append((device_id, message))

    def devices_changed(self, devices: list[dict[str, Any]]) -> None:
        self.devices.append(devices)

    def present(self, galene_id: str) -> None:
        self.actions.append(("present", galene_id))

    def unpresent(self, galene_id: str) -> None:
        self.actions.append(("unpresent", galene_id))

    def kick(self, galene_id: str, reason: str) -> None:
        self.actions.append(("kick", galene_id))

    def changed(self) -> None:
        self.changes += 1


@pytest.fixture
def core():
    effects = Effects()
    tick = iter(range(1, 10_000))
    meeting = MeetingCore(
        effects,
        lambda name, perms, device: f"token:{name}:{','.join(perms)}",
        clock=lambda: float(next(tick)),
    )
    meeting.fx = effects  # type: ignore[attr-defined]
    return meeting


def admit(core: MeetingCore, device: str, name: str = "Ana") -> None:
    assert core.request_join(device, SECRET, name).status is JoinStatus.LOBBY
    assert core.admit(device)


def connect(
    core: MeetingCore, device: str, galene_id: str, *, present: bool = False, **data: Any
) -> GaleneUser:
    user = GaleneUser(
        id=galene_id,
        username="x",
        permissions=("present",) if present else (),
        data={"device": device, **data},
    )
    core.on_galene_user("add", user)
    return user


def test_join_waits_in_lobby_until_admitted(core):
    assert core.request_join("d1", SECRET, "  Ana   Souza ").status is JoinStatus.LOBBY
    assert core.snapshot()["lobby"][0]["name"] == "Ana Souza"
    assert core.token_for("d1", SECRET).status is JoinStatus.LOBBY
    assert core.admit("d1")
    assert core.fx.notes[-1] == ("d1", {"type": "admitted", "token": "token:Ana Souza:", "name": "Ana Souza"})
    assert core.token_for("d1", SECRET).token == "token:Ana Souza:"


def test_admitted_device_is_readmitted_on_return(core):
    admit(core, "d1")
    decision = core.request_join("d1", SECRET, "Ana")
    assert decision.status is JoinStatus.ADMITTED and decision.token


def test_wrong_secret_and_bad_input_are_refused(core):
    admit(core, "d1")
    assert core.request_join("d1", "x" * 32, "Eve").status is JoinStatus.REFUSED
    assert core.token_for("d1", "x" * 32).status is JoinStatus.REFUSED
    assert core.request_join("d2", "short", "Eve").status is JoinStatus.REFUSED
    assert core.request_join("d3", SECRET, "   ").status is JoinStatus.REFUSED


def test_admit_all(core):
    for device in ("a", "b", "c"):
        core.request_join(device, SECRET, device)
    assert core.admit_all() == 3
    assert core.snapshot()["lobby"] == [] and len(core.snapshot()["attendees"]) == 3


def test_locked_mics_unpresent_a_client_that_sneaks_present(core):
    admit(core, "d1")
    connect(core, "d1", "g1", present=True)
    assert ("unpresent", "g1") in core.fx.actions


def test_several_can_comment_at_once(core):
    admit(core, "d1", "Ana")
    admit(core, "d2", "Bia")
    admit(core, "d3", "Caio")
    for device, galene_id in (("d1", "g1"), ("d2", "g2"), ("d3", "g3")):
        connect(core, device, galene_id, raisehand=True)
    assert [h["name"] for h in core.snapshot()["hands"]] == ["Ana", "Bia", "Caio"]
    assert core.call_on("d1")
    assert ("present", "g1") in core.fx.actions
    assert core.snapshot()["live"] == ["d1"]
    # Only the called-on hand comes down: the others may be called on too.
    assert [h["name"] for h in core.snapshot()["hands"]] == ["Bia", "Caio"]
    assert core.call_on("d2")
    assert ("unpresent", "g1") not in core.fx.actions and ("present", "g2") in core.fx.actions
    assert core.snapshot()["live"] == ["d1", "d2"]
    assert core.done("d2")
    assert core.fx.actions[-1] == ("unpresent", "g2")
    assert core.snapshot()["live"] == ["d1"]


def test_cannot_call_on_someone_not_connected(core):
    admit(core, "d1")
    assert not core.call_on("d1")


def test_a_late_done_cannot_end_a_new_speaking_turn(core):
    admit(core, "d1")
    connect(core, "d1", "g1")
    assert core.call_on("d1")
    grant = core.fx.notes[-1][1]["grant"]
    assert grant and core.done("d1", grant=grant)
    assert core.call_on("d1")
    assert not core.done("d1", grant=grant)
    assert core.snapshot()["live"] == ["d1"]
    assert core.done("d1")


def test_unlocked_mics_let_everyone_present(core):
    admit(core, "d1")
    connect(core, "d1", "g1")
    core.lock_mics(False)
    assert ("present", "g1") in core.fx.actions
    admit(core, "d2")
    connect(core, "d2", "g2")
    assert ("present", "g2") in core.fx.actions
    core.lock_mics(True)
    assert ("unpresent", "g1") in core.fx.actions and ("unpresent", "g2") in core.fx.actions


def test_four_private_previews_and_slot_reuse(core):
    for device in ("a", "b", "c", "d", "e"):
        admit(core, device)
        assert core.set_part_holder(device, True)
        assert not core.set_next(device, True)
        connect(core, device, "g" + device)
    assert all(core.set_next(device, True) for device in "abcd")
    assert not core.set_next("e", True)
    rows = core.snapshot()["next"]
    assert [(r["nextSlot"], r["galeneIds"]) for r in rows] == [
        (i, ["g" + d]) for i, d in enumerate("abcd", 1)
    ]
    assert all(not row["onStage"] and not row["cameraReady"] for row in rows)
    assert core.set_next("b", False)
    assert core.attendees["b"].part_holder
    assert core.set_next("e", True) and core.attendees["e"].next_slot == 2


def ready(core: MeetingCore, device: str) -> None:
    attendee = core.attendees[device]
    assert core.camera_status(
        device, attendee.part_request, "ready", next(iter(attendee.galene_ids)), "video"
    )


def test_preparing_authorizes_optional_video_and_spotlight_authorizes_audio(core):
    admit(core, "d1")
    connect(core, "d1", "g1")
    assert core.set_part_holder("d1", True)
    # Being a part-holder prepares the device; nothing opens yet.
    assert ("present", "g1") not in core.fx.actions
    assert core.token_for("d1", SECRET).token.endswith(":")
    assert core.set_next("d1", True)
    # The token allows publication. The proxy gates each track separately.
    assert core.fx.actions[-1] == ("present", "g1")
    assert core.token_for("d1", SECRET).token.endswith("present,message")
    request = core.attendees["d1"].part_request
    assert not core.set_stage_slots([2])
    assert not core.set_stage_slots([1, 2])
    assert core.attendees["d1"].on_stage is False
    assert core.set_stage_slots([1], {1: "d1"})
    assert core.fx.notes[-1] == ("d1", {"type": "on_stage", "value": True, "slot": 1, "request": request})
    assert core.snapshot()["attendees"][0]["onStage"] is True
    core.lock_mics(False)
    core.lock_mics(True)
    assert ("unpresent", "g1") not in core.fx.actions
    core.set_stage_slots([])
    assert core.fx.notes[-1] == ("d1", {"type": "on_stage", "value": False, "slot": 1, "request": request})
    assert ("unpresent", "g1") not in core.fx.actions  # still prepared: video remains optional
    assert core.set_part_holder("d1", False)  # no longer a part-holder: no longer next either
    assert core.fx.actions[-1] == ("unpresent", "g1")
    assert ("d1", {"type": "next", "value": False, "slot": 0}) in core.fx.notes


def test_end_part_closes_the_next_participants_and_drops_their_tags(core):
    for device, galene_id in (("d1", "g1"), ("d2", "g2"), ("d3", "g3")):
        admit(core, device)
        connect(core, device, galene_id)
        core.set_part_holder(device, True)
    core.set_next("d1", True)
    core.set_next("d2", True)
    ready(core, "d1")
    ready(core, "d2")
    assert core.set_stage_slots([1, 2])
    assert core.end_part() == 2
    for device, galene_id in (("d1", "g1"), ("d2", "g2")):
        attendee = core.attendees[device]
        assert (attendee.part_holder, attendee.next_slot, attendee.on_stage) == (False, 0, False)
        assert ("unpresent", galene_id) in core.fx.actions
        assert (device, {"type": "part_holder", "value": False}) in core.fx.notes
    assert core.attendees["d3"].part_holder  # a later part keeps its part-holder
    snapshot = core.snapshot()
    assert snapshot["next"] == [] and snapshot["stageSlots"] == [] and snapshot["partsEnded"] == 1


def test_consent_is_scoped_to_the_assignment_and_current_device(core):
    admit(core, "a")
    user = connect(core, "a", "ga")
    assert core.set_next("a", True)
    assert not core.call_on("a")
    previous = core.attendees["a"].part_request
    core.end_part()
    assert core.set_next("a", True)
    request = core.attendees["a"].part_request
    assert request != previous
    assert not core.camera_status("a", previous, "ready", "ga", "stale")
    assert not core.camera_status("a", request, "ready", "unknown", "stream")
    assert not core.camera_status("a", request, "ready", "ga", "")
    ready(core, "a")
    for slots in ([0], [True], [1.0], [5], [1, 1], [1, 2]):
        assert not core.set_stage_slots(slots)
    assert not core.set_stage_slots([1], {1: "b"})
    assert core.set_stage_slots([1], {1: "a"})
    core.on_galene_user("delete", user)
    (row,) = core.snapshot()["next"]
    assert row["onStage"] and not row["connected"] and not row["cameraReady"]
    assert not row["cameraSource"] and not row["cameraStream"]
    assert core.set_stage_slots([]) and core.set_stage_slots([1], {1: "a"})
    connect(core, "a", "gb")
    assert core.attendees["a"].part_request == request
    assert not core.camera_status("a", request, "ready", "ga", "stale")
    assert core.camera_status("a", request, "ready", "gb", "fresh")
    assert core.snapshot()["next"][0]["onStage"]


@pytest.mark.parametrize("state", ["off", "failed"])
def test_camera_toggle_and_failure_leave_stage_and_voice_intact(core, state):
    admit(core, "a")
    connect(core, "a", "ga")
    assert core.set_next("a", True)
    request = core.attendees["a"].part_request
    assert core.set_stage_slots([1])
    assert not core.snapshot()["live"]
    assert core.allow_offer("ga", "camera", "m=audio 9", "mic")
    ready(core, "a")
    assert core.camera_status("a", request, state, "ga", "video")
    assert not core.allow_offer("ga", "participant-1", "m=video 9", "video")
    assert core.allow_offer("ga", "camera", "m=audio 9", "mic")
    assert core.snapshot()["stageSlots"] == [1]
    assert not core.camera_status("a", request, "ready", "ga", "video")
    assert core.camera_status("a", request, "ready", "ga", "fresh")
    assert not core.camera_status("a", request, "off", "ga", "video")
    assert not core.allow_offer("ga", "participant-1", "m=video 9", "video")
    assert core.allow_offer("ga", "participant-1", "m=video 9", "fresh")
    core.remove("a")
    assert not core.snapshot()["stageSlots"]
    assert not core.camera_status("a", request, "ready", "ga", "stale")


def test_a_participant_on_air_who_comments_keeps_the_microphone(core):
    admit(core, "d1")
    connect(core, "d1", "g1")
    core.set_next("d1", True)  # next makes a part-holder too
    assert core.attendees["d1"].part_holder
    ready(core, "d1")
    assert core.set_stage_slots([1])
    assert core.call_on("d1") and core.done("d1")
    assert ("unpresent", "g1") not in core.fx.actions


def test_restart_preserves_membership_without_restoring_consent(core):
    admit(core, "d1", "Ana")
    admit(core, "d2", "Bia")
    connect(core, "d1", "ga")
    connect(core, "d2", "gb")
    core.set_part_holder("d1", True)
    core.set_next("d2", True)
    core.set_next("d1", True)
    core.set_next("d2", False)  # Ana keeps slot 2
    rows = core.export_admitted()
    fresh = MeetingCore(Effects(), lambda name, perms, device: "token", clock=lambda: 0.0)
    assert fresh.restore_admitted(rows) == 2
    assert [(a.name, a.part_holder, a.next_slot) for a in fresh.attendees.values()] == [
        ("Ana", True, 0),
        ("Bia", True, 0),
    ]


def test_remove_kicks_and_refuses_new_tokens(core):
    admit(core, "d1")
    connect(core, "d1", "g1")
    assert core.remove("d1")
    assert ("kick", "g1") in core.fx.actions
    assert core.token_for("d1", SECRET).status is JoinStatus.REFUSED
    assert core.request_join("d1", SECRET, "Ana").status is JoinStatus.REFUSED
    connect(core, "d1", "g9")  # an old token used again
    assert ("kick", "g9") in core.fx.actions


def test_rename_sends_a_token_in_the_new_name(core):
    admit(core, "d1", "Ana")
    assert core.rename("d1", "Ana e Bia Souza")
    assert core.fx.notes[-1] == (
        "d1",
        {"type": "renamed", "name": "Ana e Bia Souza", "token": "token:Ana e Bia Souza:"},
    )


def test_hand_and_disconnect_tracking(core):
    admit(core, "d1")
    user = connect(core, "d1", "g1", raisehand=True)
    assert core.snapshot()["hands"]
    core.lower_hand("d1")
    assert core.fx.notes[-1] == ("d1", {"type": "hand_lowered"})
    core.call_on("d1")
    core.on_galene_user("delete", user)
    snapshot = core.snapshot()
    assert snapshot["attendees"][0]["connected"] is False and snapshot["live"] == []


def test_end_notifies_everyone_and_blocks_joins(core):
    admit(core, "d1")
    core.request_join("d2", SECRET, "Bia")
    core.end()
    assert {note[0] for note in core.fx.notes if note[1] == {"type": "ended"}} == {"d1", "d2"}
    assert core.request_join("d3", SECRET, "Caio").status is JoinStatus.ENDED
    assert core.token_for("d1", SECRET).status is JoinStatus.ENDED


def test_stage_view(core):
    admit(core, "d1", "Ana")
    admit(core, "d2", "Bia")
    connect(core, "d2", "g2")
    core.call_on("d2")  # Bia speaks; hands raised afterwards stay up
    connect(core, "d1", "g1", raisehand=True)
    admit(core, "d3", "Caio")
    connect(core, "d3", "g3", raisehand=True)
    # Raised hands in order, then everyone else alphabetically; no staff, no "speaking".
    assert core.stage_view() == {"hands": ["Ana", "Caio"], "others": ["Bia"], "ended": False}


def test_calling_on_someone_lowers_only_their_hand(core):
    for device, galene_id in (("d1", "g1"), ("d2", "g2"), ("d3", "g3")):
        admit(core, device, device)
        connect(core, device, galene_id, raisehand=True)
    assert core.call_on("d2")
    assert [a.device_id for a in core.hands()] == ["d1", "d3"]
    assert ("d1", {"type": "hand_lowered"}) not in core.fx.notes
    assert core.attendees["d2"].live


def test_lower_all_hands(core):
    for device, galene_id in (("d1", "g1"), ("d2", "g2"), ("d3", "g3")):
        admit(core, device, device)
        connect(core, device, galene_id, raisehand=device != "d3")
    assert core.lower_all_hands() == 2
    assert core.hands() == []
    assert ("d1", {"type": "hand_lowered"}) in core.fx.notes and (
        "d2",
        {"type": "hand_lowered"},
    ) in core.fx.notes
    assert core.lower_all_hands() == 0


def test_a_lowered_hand_does_not_come_back_from_stale_galene_data(core):
    admit(core, "d1", "Ana")
    connect(core, "d1", "g1", raisehand=111)
    assert core.call_on("d1")
    assert core.done("d1")
    # Galene re-sends the user (permissions changed) with the old raisehand value.
    core.on_galene_user(
        "change", GaleneUser(id="g1", username="Ana", data={"device": "d1", "raisehand": 111})
    )
    assert core.snapshot()["hands"] == []
    # The operator lowers a hand; the stale value is ignored the same way.
    core.on_galene_user(
        "change", GaleneUser(id="g1", username="Ana", data={"device": "d1", "raisehand": 222})
    )
    assert [h["name"] for h in core.snapshot()["hands"]] == ["Ana"]
    assert core.lower_hand("d1")
    core.on_galene_user(
        "change", GaleneUser(id="g1", username="Ana", data={"device": "d1", "raisehand": 222})
    )
    assert core.snapshot()["hands"] == []
    # A new raise (a new value) counts again, as does clearing and raising.
    core.on_galene_user(
        "change", GaleneUser(id="g1", username="Ana", data={"device": "d1", "raisehand": None})
    )
    core.on_galene_user(
        "change", GaleneUser(id="g1", username="Ana", data={"device": "d1", "raisehand": 333})
    )
    assert [h["name"] for h in core.snapshot()["hands"]] == ["Ana"]


def test_prepare_group_is_atomic_and_ordered(core):
    for device in "abcde":
        admit(core, device)
        if device != "e":
            connect(core, device, "g" + device)
    assert core.prepare_group(["b", "a"])
    ready(core, "a")
    ready(core, "b")
    assert core.set_stage_slots([1, 2], {1: "b", 2: "a"})
    for invalid in ([], ["a", "a"], ["c", "e"], ["d", "missing"], list("abcde")):
        assert not core.prepare_group(invalid)
        assert core.snapshot()["stageSlots"] == [1, 2]
    assert core.prepare_group(list("dcba"))
    assert core.snapshot()["stageSlots"] == []
    assert [r["device"] for r in core.snapshot()["next"]] == list("dcba")
    assert all(not r["cameraReady"] for r in core.snapshot()["next"])


def test_publication_rules_separate_private_camera_from_spotlight_microphone(core):
    for name in "abcd":
        admit(core, name)
        connect(core, name, "g" + name)
    core.lock_mics(False)
    assert core.prepare_group(list("abcd"))
    audio = "m=audio 9 UDP/TLS/RTP/SAVPF 111"
    video = "m=video 9 UDP/TLS/RTP/SAVPF 96"
    assert not core.allow_offer("gd", "camera", audio, "mic")
    ready(core, "d")
    assert core.allow_offer("gd", "participant-4", video, "video")
    assert not core.allow_offer("gd", "participant-3", video, "video")
    assert not core.allow_offer("gd", "participant-4", video + "\r\n" + audio, "video")
    assert not core.allow_offer("gd", "camera", audio, "mic")
    assert core.set_stage_slots([4], {4: "d"})
    assert core.allow_offer("gd", "camera", audio, "mic")
    assert core.set_stage_slots([])
    assert not core.allow_offer("gd", "camera", audio, "mic")
    core.end_part()
    assert not core.allow_offer("gd", "participant-4", video, "video")


def test_overlapping_media_connections_do_not_transfer_camera_consent(core):
    admit(core, "a")
    first = connect(core, "a", "ga")
    assert core.prepare_group(["a"])
    ready(core, "a")
    request = core.attendees["a"].part_request
    connect(core, "a", "gb")
    assert not core.camera_status("a", request, "ready", "gb", "copy")
    assert not core.camera_status("a", request, "off", "gb", "")
    core.on_galene_user("delete", first)
    (row,) = core.snapshot()["next"]
    assert row["connected"] and not row["cameraReady"]
    assert core.camera_status("a", request, "ready", "gb", "new")
    core.on_galene_user("delete", first)
    assert core.snapshot()["next"][0]["cameraStream"] == "new"


def test_delayed_group_release_only_removes_remaining_owners(core):
    for device in "abc":
        admit(core, device)
        connect(core, device, "g" + device)
    assert core.prepare_group(["a", "b"])
    original = {1: "a", 2: "b"}
    assert core.prepare_group(["a", "c"])
    assert not core.set_stage_slots([1, 2], original)
    assert core.set_stage_slots([1, 2], {1: "a", 2: "c"})
    ready(core, "c")
    assert core.end_part(original) == 1
    assert core.end_part(original) == 0
    (remaining,) = core.snapshot()["next"]
    assert remaining["device"] == "c" and remaining["onStage"] and remaining["cameraReady"]


def test_reassignment_does_not_transfer_old_publication_or_stage(core):
    for device in "ab":
        admit(core, device)
        connect(core, device, "g" + device)
    assert core.prepare_group(["a"])
    ready(core, "a")
    old = core.attendees["a"].part_request
    assert core.set_stage_slots([1])
    assert core.prepare_group(["b"])
    assert not core.allow_offer("ga", "participant-1", "m=video 9", "video")
    assert not core.allow_offer("ga", "camera", "m=audio 9", "mic")
    assert not core.camera_status("a", old, "ready", "ga", "video")
    assert not core.camera_status("b", old, "ready", "gb", "video")
    assert not core.set_stage_slots([1], {1: "a"})
    assert not core.snapshot()["stageSlots"]


def test_media_id_switch_revokes_previous_device_and_ignores_late_delete(core):
    for device in "ab":
        admit(core, device)
    previous = connect(core, "a", "peer")
    assert core.prepare_group(["a"])
    ready(core, "a")
    assert core.set_stage_slots([1])
    connect(core, "b", "peer")
    assert not core.snapshot()["next"] and not core.stage_slots
    assert not core.allow_offer("peer", "camera", "m=audio 9", "mic")
    assert core.prepare_group(["b"])
    core.on_galene_user("delete", previous)
    assert core.snapshot()["next"][0]["connected"]
