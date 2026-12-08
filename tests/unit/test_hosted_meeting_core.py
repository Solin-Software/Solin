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
    meeting = MeetingCore(effects, lambda name, perms: f"token:{name}:{','.join(perms)}", clock=lambda: float(next(tick)))
    meeting.fx = effects  # type: ignore[attr-defined]
    return meeting


def admit(core: MeetingCore, device: str, name: str = "Ana") -> None:
    assert core.request_join(device, SECRET, name).status is JoinStatus.LOBBY
    assert core.admit(device)


def connect(core: MeetingCore, device: str, galene_id: str, *, present: bool = False, **data: Any) -> GaleneUser:
    user = GaleneUser(id=galene_id, username="x", permissions=("present",) if present else (), data={"device": device, **data})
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


def test_any_number_of_part_holders_and_two_next_participants(core):
    for device in ("d1", "d2", "d3", "d4"):
        admit(core, device)
        assert core.set_part_holder(device, True)  # no limit: a meeting has several parts
    assert core.fx.notes[-1] == ("d4", {"type": "part_holder", "value": True})
    assert core.set_next("d1", True) and core.set_next("d2", True)
    assert [core.attendees[d].next_slot for d in ("d1", "d2")] == [1, 2]
    assert ("d2", {"type": "next", "value": True, "slot": 2}) in core.fx.notes
    assert not core.set_next("d3", True)  # one scene video slot each, and there are two
    assert [row["device"] for row in core.snapshot()["next"]] == ["d1", "d2"]
    assert core.set_next("d1", False)
    assert core.attendees["d1"].part_holder and core.attendees["d1"].next_slot == 0
    assert core.set_next("d3", True) and core.attendees["d3"].next_slot == 1


def test_next_opens_the_camera_and_the_scene_on_air_the_microphone(core):
    admit(core, "d1")
    connect(core, "d1", "g1")
    assert core.set_part_holder("d1", True)
    # Being a part-holder prepares the device; nothing opens yet.
    assert ("present", "g1") not in core.fx.actions
    assert core.token_for("d1", SECRET).token.endswith(":")
    assert core.set_next("d1", True)
    # Next: allowed to send (the page opens the camera only), and its token says so.
    assert core.fx.actions[-1] == ("present", "g1")
    assert core.token_for("d1", SECRET).token.endswith("present,message")
    core.set_stage_slots([2])  # the other slot's scene: not on air
    assert core.attendees["d1"].on_stage is False
    core.set_stage_slots([1, 2])
    assert core.fx.notes[-1] == ("d1", {"type": "on_stage", "value": True, "slot": 1})
    assert core.snapshot()["attendees"][0]["onStage"] is True
    core.lock_mics(False)
    core.lock_mics(True)
    assert ("unpresent", "g1") not in core.fx.actions
    core.set_stage_slots([])
    assert core.fx.notes[-1] == ("d1", {"type": "on_stage", "value": False, "slot": 1})
    assert ("unpresent", "g1") not in core.fx.actions  # still next: the camera stays open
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
    core.set_stage_slots([1, 2])
    assert core.end_part() == 2
    for device, galene_id in (("d1", "g1"), ("d2", "g2")):
        attendee = core.attendees[device]
        assert (attendee.part_holder, attendee.next_slot, attendee.on_stage) == (False, 0, False)
        assert ("unpresent", galene_id) in core.fx.actions
        assert (device, {"type": "part_holder", "value": False}) in core.fx.notes
    assert core.attendees["d3"].part_holder  # a later part keeps its part-holder
    snapshot = core.snapshot()
    assert snapshot["next"] == [] and snapshot["partsEnded"] == 1


def test_show_part_and_moving_a_next_participant(core):
    admit(core, "d1")
    admit(core, "d2")
    assert not core.show_part()  # nobody is next
    core.set_next("d1", True)
    core.set_next("d2", True)
    core.set_next("d1", False)  # Bia alone, in slot 2
    assert core.show_part() and core.snapshot()["partsShown"] == 1
    assert not core.move_next("d2", 2) and not core.move_next("d2", 3) and not core.move_next("d1", 1)
    core.set_stage_slots([1])  # a one-person scene showing slot 1 went on air
    assert core.attendees["d2"].on_stage is False
    assert core.move_next("d2", 1)
    assert core.attendees["d2"].next_slot == 1 and core.attendees["d2"].on_stage is True
    assert core.fx.notes[-2:] == [("d2", {"type": "next", "value": True, "slot": 1}),
                                  ("d2", {"type": "on_stage", "value": True, "slot": 1})]


def test_a_participant_on_air_who_comments_keeps_the_microphone(core):
    admit(core, "d1")
    connect(core, "d1", "g1")
    core.set_next("d1", True)  # next makes a part-holder too
    assert core.attendees["d1"].part_holder
    core.set_stage_slots([1])
    assert core.call_on("d1") and core.done("d1")
    assert ("unpresent", "g1") not in core.fx.actions


def test_next_participants_survive_a_restart(core):
    admit(core, "d1", "Ana")
    admit(core, "d2", "Bia")
    core.set_part_holder("d1", True)
    core.set_next("d2", True)
    core.set_next("d1", True)
    core.set_next("d2", False)  # Ana keeps slot 2
    rows = core.export_admitted()
    fresh = MeetingCore(Effects(), lambda name, perms: "token", clock=lambda: 0.0)
    assert fresh.restore_admitted(rows) == 2
    assert [(a.name, a.part_holder, a.next_slot) for a in fresh.attendees.values()] == [
        ("Ana", True, 2), ("Bia", True, 0)]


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
    assert core.fx.notes[-1] == ("d1", {"type": "renamed", "name": "Ana e Bia Souza", "token": "token:Ana e Bia Souza:"})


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
    assert ("d1", {"type": "hand_lowered"}) in core.fx.notes and ("d2", {"type": "hand_lowered"}) in core.fx.notes
    assert core.lower_all_hands() == 0


def test_a_lowered_hand_does_not_come_back_from_stale_galene_data(core):
    admit(core, "d1", "Ana")
    connect(core, "d1", "g1", raisehand=111)
    assert core.call_on("d1")
    assert core.done("d1")
    # Galene re-sends the user (permissions changed) with the old raisehand value.
    core.on_galene_user("change", GaleneUser(id="g1", username="Ana", data={"device": "d1", "raisehand": 111}))
    assert core.snapshot()["hands"] == []
    # The operator lowers a hand; the stale value is ignored the same way.
    core.on_galene_user("change", GaleneUser(id="g1", username="Ana", data={"device": "d1", "raisehand": 222}))
    assert [h["name"] for h in core.snapshot()["hands"]] == ["Ana"]
    assert core.lower_hand("d1")
    core.on_galene_user("change", GaleneUser(id="g1", username="Ana", data={"device": "d1", "raisehand": 222}))
    assert core.snapshot()["hands"] == []
    # A new raise (a new value) counts again, as does clearing and raising.
    core.on_galene_user("change", GaleneUser(id="g1", username="Ana", data={"device": "d1", "raisehand": None}))
    core.on_galene_user("change", GaleneUser(id="g1", username="Ana", data={"device": "d1", "raisehand": 333}))
    assert [h["name"] for h in core.snapshot()["hands"]] == ["Ana"]
