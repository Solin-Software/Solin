from __future__ import annotations

import threading
import time
import uuid
from dataclasses import replace
from typing import cast

import pytest

from solin.core.remote_control.command_gate import CommandDisposition
from solin.core.remote_control.features import TimerRemoteFeatureFlags, TimerRemoteHandAlertPolicy
from solin.core.remote_control.timer.contracts import (
    AdjustPartCommand,
    CreateCustomScheduleCommand,
    CustomSchedulePartWireItem,
    CustomScheduleSectionWireItem,
    CustomScheduleWireItem,
    DeleteCustomScheduleCommand,
    DuplicateCustomScheduleCommand,
    EditCustomScheduleCommand,
    NavigateWeekCommand,
    PacingTransitionsWireSnapshot,
    RenamePartCommand,
    ResetAllCommand,
    ResetPartCommand,
    SelectCustomScheduleCommand,
    SelectMeetingScheduleCommand,
    SetMeetingTypeCommand,
    SetPacingModeCommand,
    SetPartSecondsCommand,
    SetSectionCountCommand,
    StartPartCommand,
    StopPartCommand,
    TimerCommandError,
    TimerCommandErrorCode,
    TimerControlCapabilities,
    TimerLiveWireSnapshot,
    TimerPacingWireSnapshot,
    TimerPartWireItem,
    TimerScheduleWireSnapshot,
    TimerWeekTarget,
    hand_alert_payload,
    parse_timer_command,
)
from solin.core.remote_control.timer.state import (
    RemoteTimerStateStore,
    TimerCommandSession,
)
from solin.features.timer.hand_alert import TimerHandAlert
from solin.features.timer.models import (
    MAX_PLANNED_PART_SECONDS,
    MAX_SECTION_PART_COUNT,
    MIN_PLANNED_PART_SECONDS,
    MIN_SECTION_PART_COUNT,
    CustomSectionIcon,
    Direction,
    MeetingType,
    PartState,
    Section,
)
from solin.features.timer.pacing import PacingAvailability
from solin.features.timer.pacing_models import PacingMode


def rejected(error: TimerCommandError | None) -> TimerCommandErrorCode:
    assert error is not None
    return error.code


def test_custom_commands_round_trip_and_validate_action_arguments() -> None:
    cid = str(uuid.uuid4())
    commands = [
        CreateCustomScheduleCommand(cid, 2, "Event"),
        EditCustomScheduleCommand(cid, 2, "s", 3, "add_part", title="Part", planned_seconds=1),
        EditCustomScheduleCommand(cid, 2, "s", 3, "move_part", part_id="p", before_id="q"),
        DeleteCustomScheduleCommand(cid, 2, "s", 3),
        DuplicateCustomScheduleCommand(cid, 2, "s", 3, "Copy"),
        SelectCustomScheduleCommand(cid, 2, "s", 3),
        SelectMeetingScheduleCommand(cid, 2),
        RenamePartCommand(cid, 2, "p", None),
        ResetAllCommand(cid, 2),
        SetPartSecondsCommand(cid, 2, "p", 1),
    ]
    for command in commands:
        assert parse_timer_command(command.to_dict()) == command
    with pytest.raises(ValueError):
        EditCustomScheduleCommand(cid, 2, "s", 3, "delete_part", part_id="p", title="extra")
    with pytest.raises(ValueError):
        EditCustomScheduleCommand(cid, 2, "s", 3, "move_section", section_id=None)
    with pytest.raises((TypeError, ValueError)):
        parse_timer_command({**commands[1].to_dict(), "values": {"title": "x", "planned_seconds": True}})


def test_atomic_custom_commands_validate_payload_and_capabilities() -> None:
    base = {
        "commandId": str(uuid.uuid4()),
        "scheduleRevision": 0,
        "scheduleId": "schedule",
        "customRevision": 0,
    }
    entries = {
        **base,
        "type": "replace_custom_schedule_entries",
        "entries": [
            {
                "type": "section",
                "title": "Section",
                "parts": [
                    {"type": "part", "title": "Part", "plannedSeconds": 30},
                ],
            },
        ],
    }
    timing = {
        **base,
        "type": "replace_custom_timing_settings",
        "startTime": "19:30",
        "endTime": "20:30",
        "weights": {"part": 50},
        "closingSeconds": None,
    }
    custom = TimerControlCapabilities.from_feature_flags(
        TimerRemoteFeatureFlags(allow_custom_schedules=True, allow_pacing=False)
    )
    pacing = TimerControlCapabilities.from_feature_flags(
        TimerRemoteFeatureFlags(allow_custom_schedules=True, allow_pacing=True)
    )
    for payload in (entries, timing):
        command = parse_timer_command(payload)
        assert parse_timer_command(command.to_dict()) == command
    assert custom.allows_command(parse_timer_command(entries))
    assert not custom.allows_command(parse_timer_command(timing))
    assert pacing.allows_command(parse_timer_command(timing))
    for invalid in (
        {**entries, "entries": [{"type": "part", "title": "Part", "plannedSeconds": True}]},
        {**entries, "entries": [{"type": "section", "title": "S", "parts": [{"type": "section"}]}]},
        {**timing, "weights": {"part": True}},
        {**timing, "beforeParts": {"part": -1}},
        {**timing, "unexpected": 1},
    ):
        with pytest.raises((TypeError, ValueError)):
            parse_timer_command(invalid)


def test_pacing_commands_are_strict_gated_and_revision_checked() -> None:
    command_id = str(uuid.uuid4())
    commands = (
        SetPacingModeCommand(command_id, 0, PacingMode.AUTOMATIC),
        EditCustomScheduleCommand(
            command_id,
            0,
            "schedule",
            1,
            "set_pacing_window",
            start_time="19:30",
            end_time="20:30",
            untracked_seconds=30,
        ),
        EditCustomScheduleCommand(
            command_id,
            0,
            "schedule",
            1,
            "set_pacing_window",
            start_time=None,
            end_time=None,
        ),
        EditCustomScheduleCommand(
            command_id,
            0,
            "schedule",
            1,
            "set_adjustment_weight",
            part_id="part",
            adjustment_weight=100,
        ),
    )
    for command in commands:
        assert parse_timer_command(command.to_dict()) == command

    payload = commands[1].to_dict()
    for values in (
        {"start_time": "19:30"},
        {"start_time": "19:30", "end_time": None},
        {"start_time": None, "end_time": "20:30"},
        {"start_time": "19:30", "end_time": "19:30"},
        {"start_time": None, "end_time": None, "untracked_seconds": 30},
        {"start_time": True, "end_time": "20:30"},
        {"start_time": "25:00", "end_time": "20:30"},
        {"start_time": "19:30", "end_time": "20:30", "untracked_seconds": -1},
        {"start_time": "19:30", "end_time": "20:30", "untracked_seconds": True},
    ):
        with pytest.raises((TypeError, ValueError)):
            parse_timer_command({**payload, "values": values})
    nullable = {"start_time": None, "end_time": None, "untracked_seconds": None}
    assert parse_timer_command({**payload, "values": nullable}) == commands[2]
    with pytest.raises(ValueError):
        parse_timer_command({**commands[0].to_dict(), "mode": "invalid"})
    for bad_weight in (-1, 101):
        with pytest.raises((TypeError, ValueError)):
            EditCustomScheduleCommand(
                command_id,
                0,
                "schedule",
                1,
                "set_adjustment_weight",
                part_id="part",
                adjustment_weight=bad_weight,
            )

    disabled = RemoteTimerStateStore(
        schedule=TimerScheduleWireSnapshot.empty(
            capabilities=TimerControlCapabilities(can_manage_custom_schedules=True)
        )
    )
    for command in commands:
        assert rejected(disabled.validate_command_preconditions(command)) is TimerCommandErrorCode.BLOCKED

    enabled = RemoteTimerStateStore(
        schedule=TimerScheduleWireSnapshot.empty(
            capabilities=TimerControlCapabilities(can_manage_custom_schedules=True, can_manage_pacing=True)
        )
    )
    for command in commands:
        assert enabled.validate_command_preconditions(command) is None
    stale = replace(commands[0], schedule_revision=1)
    assert rejected(enabled.validate_command_preconditions(stale)) is TimerCommandErrorCode.SCHEDULE_STALE


def test_transition_edit_contract_and_capabilities() -> None:
    command = EditCustomScheduleCommand(
        str(uuid.uuid4()),
        0,
        "schedule",
        1,
        "set_pacing_transition",
        before_part_id=None,
        estimated_seconds=None,
    )
    assert parse_timer_command(command.to_dict()) == command
    for values in (
        {},
        {"before_part_id": None},
        {"estimated_seconds": None},
        {"before_part_id": "", "estimated_seconds": 1},
        {"before_part_id": "part", "estimated_seconds": True},
        {"before_part_id": "part", "estimated_seconds": -1},
        {"before_part_id": "part", "estimated_seconds": 1, "extra": 1},
    ):
        with pytest.raises((TypeError, ValueError)):
            parse_timer_command({**command.to_dict(), "values": values})
    for custom, pacing in ((False, False), (True, False), (False, True), (True, True)):
        capabilities = TimerControlCapabilities(
            can_manage_custom_schedules=custom,
            can_manage_pacing=pacing,
        )
        assert capabilities.allows_command(command) is (custom and pacing)


def test_transition_catalog_wire_data_is_immutable() -> None:
    transitions = PacingTransitionsWireSnapshot((("part", 60),), 300)
    schedule = CustomScheduleWireItem("id", "Event", 1, ())
    assert "pacingConfig" not in schedule.to_dict()
    configured = replace(schedule, start_time="19:30", end_time="20:30", transitions=transitions)
    data = cast(dict, configured.to_dict())
    data["pacingConfig"]["transitions"]["before_parts"]["part"] = 0
    assert cast(dict, configured.to_dict())["pacingConfig"]["transitions"] == {
        "before_parts": {"part": 60},
        "closing_seconds": 300,
    }
    assert "transitions" not in cast(dict, replace(configured, transitions=None).to_dict())["pacingConfig"]


def test_pacing_wire_snapshot_is_immutable_and_readable_without_edit_permission() -> None:
    assert "pacing" not in TimerScheduleWireSnapshot.empty().to_dict()
    schedule = replace(
        TimerScheduleWireSnapshot.empty(),
        pacing=TimerPacingWireSnapshot(50, 200, False, 100, 100, 0, 0, 30),
        pacing_mode=PacingMode.MONITOR,
        pacing_availability=PacingAvailability.READY,
    )
    payload = cast(dict, schedule.to_dict())
    assert payload["capabilities"]["managePacing"] is False
    assert payload["pacingMode"] == "monitor"
    payload["pacing"]["end_epoch"] = 999
    assert cast(dict, schedule.to_dict())["pacing"]["end_epoch"] == 200
    store = RemoteTimerStateStore(schedule=schedule)
    assert store.update_schedule(schedule).schedule_revision == 0


def test_custom_snapshot_keeps_empty_sections_progress_and_policy() -> None:
    part = CustomSchedulePartWireItem("p", "Part", 1, PartState.RUNNING, 12.0, 100.0, 120.0)
    custom = CustomScheduleWireItem(
        "s", "Event", 4, (CustomScheduleSectionWireItem("empty", "Empty", ()), part)
    )
    state = RemoteTimerStateStore(
        schedule=replace(
            TimerScheduleWireSnapshot.empty(),
            custom_schedule=custom,
        )
    )
    cid = str(uuid.uuid4())
    assert (
        rejected(state.validate_command_preconditions(StartPartCommand(cid, 0, "p")))
        is TimerCommandErrorCode.BLOCKED
    )
    assert cast(dict, state.schedule.to_dict())["capabilities"]["manageCustomSchedules"] is False
    assert "customSchedule" not in state.schedule.to_dict()
    assert cast(dict, custom.to_dict())["entries"][0]["parts"] == []
    assert cast(dict, custom.to_dict())["entries"][0]["icon"] == "default"
    assert cast(dict, custom.to_dict())["entries"][1]["startedAtEpoch"] == 120.0
    with pytest.raises(ValueError):
        CustomSchedulePartWireItem("p", "Part", 1, PartState.RUNNING)


def test_section_icon_contract_validates_choices_and_uses_custom_schedule_permissions() -> None:
    cid = str(uuid.uuid4())
    for icon in (CustomSectionIcon.DEFAULT, CustomSectionIcon.BOOK, CustomSectionIcon.NONE):
        command = EditCustomScheduleCommand(
            cid,
            0,
            "schedule-1",
            1,
            "set_section_icon",
            section_id="sec-1",
            icon=icon,
        )
        assert parse_timer_command(command.to_dict()) == command

    base = EditCustomScheduleCommand(
        cid,
        0,
        "schedule-1",
        1,
        "set_section_icon",
        section_id="sec-1",
        icon=CustomSectionIcon.BOOK,
    ).to_dict()
    for bad_values in (
        {"section_id": "sec-1"},
        {"icon": "book"},
        {"section_id": "sec-1", "icon": "bogus"},
        {"section_id": "sec-1", "icon": None},
        {"section_id": "sec-1", "icon": True},
        {"section_id": "sec-1", "icon": "book", "title": "extra"},
    ):
        with pytest.raises((TypeError, ValueError)):
            parse_timer_command({**base, "values": bad_values})

    disabled = RemoteTimerStateStore(schedule=TimerScheduleWireSnapshot.empty())
    command = EditCustomScheduleCommand(
        cid,
        0,
        "schedule-1",
        1,
        "set_section_icon",
        section_id="sec-1",
        icon=CustomSectionIcon.NONE,
    )
    assert rejected(disabled.validate_command_preconditions(command)) is TimerCommandErrorCode.BLOCKED

    enabled = RemoteTimerStateStore(
        schedule=TimerScheduleWireSnapshot.empty(
            capabilities=TimerControlCapabilities(can_manage_custom_schedules=True)
        )
    )
    assert enabled.validate_command_preconditions(command) is None
    assert (
        rejected(enabled.validate_command_preconditions(replace(command, schedule_revision=1)))
        is TimerCommandErrorCode.SCHEDULE_STALE
    )

    section_wire = CustomScheduleSectionWireItem(
        "sec-1",
        "Study",
        (),
        icon=CustomSectionIcon.TREASURES,
        color="#41b6c4",
    )
    assert section_wire.to_dict()["icon"] == "treasures"
    assert section_wire.to_dict()["color"] == "#41b6c4"
    with pytest.raises(TypeError):
        CustomScheduleSectionWireItem("sec-1", "Study", (), icon="book")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        CustomScheduleSectionWireItem("sec-1", "Study", (), color="bad")

    for color in ("#41b6c4", None):
        color_cmd = EditCustomScheduleCommand(
            cid,
            0,
            "schedule-1",
            1,
            "set_section_color",
            section_id="sec-1",
            color=color,
        )
        assert parse_timer_command(color_cmd.to_dict()) == color_cmd
        assert rejected(disabled.validate_command_preconditions(color_cmd)) is TimerCommandErrorCode.BLOCKED
        assert enabled.validate_command_preconditions(color_cmd) is None

    color_base = EditCustomScheduleCommand(
        cid,
        0,
        "schedule-1",
        1,
        "set_section_color",
        section_id="sec-1",
        color="#41b6c4",
    ).to_dict()
    parsed = parse_timer_command({**color_base, "values": {"section_id": "sec-1", "color": "default"}})
    assert isinstance(parsed, EditCustomScheduleCommand) and parsed.color is None
    for bad_values in (
        {"section_id": "sec-1"},
        {"section_id": "sec-1", "color": "red"},
        {"section_id": "sec-1", "color": 123},
    ):
        with pytest.raises((TypeError, ValueError)):
            parse_timer_command({**color_base, "values": bad_values})


def test_custom_command_gate_checks_revision_and_replays_results() -> None:
    caps = TimerControlCapabilities.from_feature_flags(TimerRemoteFeatureFlags(allow_custom_schedules=True))
    state = RemoteTimerStateStore(schedule=TimerScheduleWireSnapshot.empty(capabilities=caps))
    session = TimerCommandSession(state)
    command = CreateCustomScheduleCommand(str(uuid.uuid4()), 0, "Event")
    assert session.prepare(command).should_execute
    result = session.complete_success(command)
    state.update_schedule(replace(state.schedule, week_label="changed"))
    assert session.prepare(command).result == result
    conflict = session.prepare(replace(command, title="Different")).result
    assert conflict and rejected(conflict.error) is TimerCommandErrorCode.COMMAND_ID_CONFLICT
    stale = session.prepare(replace(command, command_id=str(uuid.uuid4())))
    assert stale.result and rejected(stale.result.error) is TimerCommandErrorCode.SCHEDULE_STALE


def test_atomic_snapshots_preserve_revisions_and_validate_before_publication() -> None:
    state = RemoteTimerStateStore()
    schedule = replace(state.schedule, week_label="context")
    live = replace(state.live, active_part_title="context")
    published = state.update_snapshots(schedule, live)
    assert (
        published.schedule_revision,
        published.live_revision,
        published.public_live_revision,
    ) == (1, 1, 1)
    assert state.update_snapshots(schedule, live) == published
    with pytest.raises(TypeError):
        state.update_snapshots(replace(schedule, week_label="mutated"), None)  # pyright: ignore[reportArgumentType] - invalid input
    assert state.snapshot() == published
    changed = state.update_snapshots(replace(schedule, week_label="other"), live)
    assert changed.schedule_revision == 2
    assert changed.live_revision == published.live_revision
    assert changed.public_live_revision == published.public_live_revision


def test_atomic_snapshots_never_expose_mixed_contexts() -> None:
    caps = TimerControlCapabilities(can_manage_custom_schedules=True)
    state = RemoteTimerStateStore(schedule=TimerScheduleWireSnapshot.empty(capabilities=caps))
    barrier = threading.Barrier(2)
    done = threading.Event()
    failures = []
    writer_errors: list[BaseException] = []

    def writer() -> None:
        try:
            barrier.wait(timeout=5)
            for index in range(500):
                label = str(index % 2)
                schedule = replace(state.schedule, week_label=label)
                live = replace(state.live, active_part_title=label)
                state.update_snapshots(schedule, live)
        except BaseException as error:  # noqa: BLE001 - surface thread errors to test thread
            writer_errors.append(error)
        finally:
            done.set()

    state.update_snapshots(
        replace(state.schedule, week_label="0"),
        replace(state.live, active_part_title="0"),
    )
    thread = threading.Thread(target=writer, daemon=True)
    thread.start()
    barrier.wait(timeout=5)
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        snapshot = state.snapshot()
        if snapshot.schedule.week_label != snapshot.live.active_part_title:
            failures.append(snapshot)
            break
        if done.is_set():
            break
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert not writer_errors
    assert not failures


def test_custom_section_identity_serializes_without_enum_coercion() -> None:
    for section in (None, "", "custom-section"):
        assert replace(_part(), section=section, section_key=section or "").to_dict()["section"] == section
        live = TimerLiveWireSnapshot.idle(server_epoch_ms=1)
        assert replace(live, active_section=section).to_dict()["activeSection"] == section


def _part(part_id: str = "part-1", *, display_number: int = 1) -> TimerPartWireItem:
    return TimerPartWireItem(
        id=part_id,
        display_number=display_number,
        section=Section.MINISTRY,
        section_key="ministry",
        section_header_title="Apply Yourself to the Field Ministry",
        title="Starting a Conversation",
        planned_seconds=180,
        planned_label="03:00",
        state=PartState.IDLE,
        first_of_section=True,
        show_section_header=True,
        configurable_count=True,
        section_count=3,
        section_total_label="12 min",
    )


def test_parse_timer_command_round_trips_all_supported_command_types() -> None:
    cid = str(uuid.uuid4())
    cases = [
        StartPartCommand(cid, schedule_revision=2, part_id="part-1"),
        StopPartCommand(cid, part_id="part-1"),
        StopPartCommand(cid, part_id=None),
        ResetPartCommand(cid, schedule_revision=2, part_id="part-1"),
        AdjustPartCommand(cid, schedule_revision=2, part_id="part-1", delta_seconds=-1),
        AdjustPartCommand(cid, schedule_revision=2, part_id="part-1", delta_seconds=60),
        SetPartSecondsCommand(
            cid,
            schedule_revision=2,
            part_id="part-1",
            planned_seconds=MIN_PLANNED_PART_SECONDS,
        ),
        SetPartSecondsCommand(
            cid,
            schedule_revision=2,
            part_id="part-1",
            planned_seconds=MAX_PLANNED_PART_SECONDS,
        ),
        SetSectionCountCommand(
            cid,
            schedule_revision=2,
            section=Section.MINISTRY,
            count=MIN_SECTION_PART_COUNT,
        ),
        SetSectionCountCommand(
            cid,
            schedule_revision=2,
            section=Section.LIVING,
            count=MAX_SECTION_PART_COUNT,
        ),
        SetMeetingTypeCommand(cid, meeting_type=MeetingType.WEEKEND),
        NavigateWeekCommand(cid, target=TimerWeekTarget.NEXT),
    ]

    for expected in cases:
        parsed = parse_timer_command(expected.to_dict())
        assert parsed == expected


@pytest.mark.parametrize(
    "payload",
    [
        {"commandId": "not-a-uuid", "type": "stop_part"},
        {"commandId": str(uuid.uuid4()), "type": "unknown"},
        {
            "commandId": str(uuid.uuid4()),
            "type": "start_part",
            "scheduleRevision": 0,
            "partId": "part-1",
            "unexpected": True,
        },
        {
            "commandId": str(uuid.uuid4()),
            "type": "adjust_part",
            "scheduleRevision": 0,
            "partId": "part-1",
            "deltaSeconds": 5,
        },
        {
            "commandId": str(uuid.uuid4()),
            "type": "set_part_seconds",
            "scheduleRevision": 0,
            "partId": "part-1",
            "plannedSeconds": 0,
        },
        {
            "commandId": str(uuid.uuid4()),
            "type": "set_part_seconds",
            "scheduleRevision": 0,
            "partId": "part-1",
            "plannedSeconds": MAX_PLANNED_PART_SECONDS + 1,
        },
        {
            "commandId": str(uuid.uuid4()),
            "type": "set_section_count",
            "scheduleRevision": 0,
            "section": "treasures",
            "count": 2,
        },
        {
            "commandId": str(uuid.uuid4()),
            "type": "set_section_count",
            "scheduleRevision": 0,
            "section": "ministry",
            "count": 0,
        },
        {
            "commandId": str(uuid.uuid4()),
            "type": "set_section_count",
            "scheduleRevision": 0,
            "section": "ministry",
            "count": MAX_SECTION_PART_COUNT + 1,
        },
        {
            "commandId": str(uuid.uuid4()),
            "type": "set_meeting_type",
            "meetingType": "convention",
        },
        {
            "commandId": str(uuid.uuid4()),
            "type": "navigate_week",
            "target": "tomorrow",
        },
        {
            "commandId": str(uuid.uuid4()),
            "type": "start_part",
            "scheduleRevision": True,
            "partId": "part-1",
        },
    ],
)
def test_parse_timer_command_rejects_malformed_or_out_of_bounds_envelopes(
    payload: dict[str, object],
) -> None:
    with pytest.raises((TypeError, ValueError)):
        parse_timer_command(payload)


def test_live_wire_snapshot_rebasing_and_comparable_key_ignore_pure_wall_clock_progression() -> None:
    running = TimerLiveWireSnapshot(
        live_revision=1,
        server_epoch_ms=1_721_130_000_000,
        utc_offset_minutes=-180,
        active=True,
        state=PartState.RUNNING,
        direction=Direction.DOWN,
        active_part_id="part-1",
        active_part_title="Opening Comments",
        active_section=Section.OPENING_COMMENTS,
        planned_seconds=60,
        elapsed_seconds=10.0,
    )

    rebased = running.rebased_at(1_721_130_005_250)
    assert rebased.live_revision == 1
    assert rebased.server_epoch_ms == 1_721_130_005_250
    assert rebased.elapsed_seconds == pytest.approx(15.25)
    assert rebased.comparable_key() == running.comparable_key()

    nudged = replace(rebased, elapsed_seconds=rebased.elapsed_seconds + 1.0)
    assert nudged.comparable_key() != running.comparable_key()


def test_state_store_deduplicates_pure_tick_updates_and_revises_on_anchor_shift() -> None:
    store = RemoteTimerStateStore(
        live=TimerLiveWireSnapshot.idle(server_epoch_ms=1_721_130_000_000),
    )
    assert store.live_revision == 0

    started = TimerLiveWireSnapshot(
        live_revision=0,
        server_epoch_ms=1_721_130_001_000,
        utc_offset_minutes=0,
        active=True,
        state=PartState.RUNNING,
        active_part_id="part-1",
        active_part_title="Opening Comments",
        planned_seconds=60,
        elapsed_seconds=0.0,
    )
    published = store.update_live(started)
    assert published.live_revision == 1

    tick_later = TimerLiveWireSnapshot(
        live_revision=0,
        server_epoch_ms=1_721_130_001_250,
        utc_offset_minutes=0,
        active=True,
        state=PartState.RUNNING,
        active_part_id="part-1",
        active_part_title="Opening Comments",
        planned_seconds=60,
        elapsed_seconds=0.25,
    )
    assert store.update_live(tick_later).live_revision == 1
    assert store.live_revision == 1

    nudged = replace(tick_later, elapsed_seconds=1.25)
    assert store.update_live(nudged).live_revision == 2


def test_schedule_snapshot_rejects_duplicate_part_ids_and_non_iso_week() -> None:
    with pytest.raises(ValueError, match="unique"):
        TimerScheduleWireSnapshot(
            schedule_revision=0,
            week_monday="2026-07-13",
            week_label="13-19 Jul",
            is_current_week=True,
            meeting_type=MeetingType.MIDWEEK,
            parts=(_part("dup", display_number=1), _part("dup", display_number=2)),
        )

    with pytest.raises(ValueError, match="ISO"):
        TimerScheduleWireSnapshot.empty(week_monday="13/07/2026")


def test_feature_flags_govern_capabilities_and_server_preconditions() -> None:
    restricted_caps = TimerControlCapabilities.from_feature_flags(
        TimerRemoteFeatureFlags(allow_schedule_structure_edits=False)
    )
    store = RemoteTimerStateStore(schedule=TimerScheduleWireSnapshot.empty(capabilities=restricted_caps))
    rev = store.schedule_revision

    assert (
        store.validate_command_preconditions(
            StartPartCommand(str(uuid.uuid4()), schedule_revision=rev, part_id="part-1")
        )
        is None
    )
    assert (
        store.validate_command_preconditions(
            AdjustPartCommand(
                str(uuid.uuid4()),
                schedule_revision=rev,
                part_id="part-1",
                delta_seconds=60,
            )
        )
        is None
    )
    assert (
        store.validate_command_preconditions(
            SetMeetingTypeCommand(str(uuid.uuid4()), meeting_type=MeetingType.WEEKEND)
        )
        is None
    )

    for blocked_cmd in (
        SetPartSecondsCommand(
            str(uuid.uuid4()),
            schedule_revision=rev,
            part_id="part-1",
            planned_seconds=120,
        ),
        SetSectionCountCommand(
            str(uuid.uuid4()),
            schedule_revision=rev,
            section=Section.MINISTRY,
            count=4,
        ),
        NavigateWeekCommand(str(uuid.uuid4()), target=TimerWeekTarget.PREVIOUS),
    ):
        err = store.validate_command_preconditions(blocked_cmd)
        assert err is not None
        assert err.code is TimerCommandErrorCode.BLOCKED


def test_timer_command_session_enforces_idempotency_conflict_in_progress_and_stale_schedule() -> None:
    store = RemoteTimerStateStore()
    session = TimerCommandSession(store, deduplication_limit=4)

    cmd_id = str(uuid.uuid4())
    cmd = StartPartCommand(cmd_id, schedule_revision=0, part_id="part-1")
    first = session.prepare(cmd)
    assert first.disposition is CommandDisposition.ACCEPTED
    assert first.should_execute is True

    in_flight = session.prepare(cmd)
    assert in_flight.disposition is CommandDisposition.IN_PROGRESS
    assert in_flight.result is not None
    assert in_flight.result.error is not None
    assert in_flight.result.error.code is TimerCommandErrorCode.COMMAND_IN_PROGRESS

    conflicting = StopPartCommand(cmd_id, part_id="part-1")
    conflict = session.prepare(conflicting)
    assert conflict.disposition is CommandDisposition.REJECTED
    assert conflict.result is not None
    assert conflict.result.error is not None
    assert conflict.result.error.code is TimerCommandErrorCode.COMMAND_ID_CONFLICT

    completed = session.complete_success(cmd)
    assert completed.ok is True

    replay = session.prepare(cmd)
    assert replay.disposition is CommandDisposition.REPLAYED
    assert replay.result == completed

    store.update_schedule(
        TimerScheduleWireSnapshot(
            schedule_revision=0,
            week_monday="2026-07-13",
            week_label="13-19 Jul",
            is_current_week=True,
            meeting_type=MeetingType.MIDWEEK,
            parts=(_part(),),
        )
    )
    assert store.schedule_revision == 1

    stale = session.prepare(ResetPartCommand(str(uuid.uuid4()), schedule_revision=0, part_id="part-1"))
    assert stale.should_execute is False
    assert stale.result is not None
    assert stale.result.error is not None
    assert stale.result and rejected(stale.result.error) is TimerCommandErrorCode.SCHEDULE_STALE
    assert stale.result.error.retryable is True

    failed_cmd = StopPartCommand(str(uuid.uuid4()), part_id="part-1")
    assert session.prepare(failed_cmd).should_execute is True
    failed_res = session.complete_failure(
        failed_cmd,
        TimerCommandError(TimerCommandErrorCode.BLOCKED, "Not running."),
    )
    assert failed_res.ok is False
    assert session.prepare(failed_cmd).result == failed_res


def test_part_wire_item_exposes_and_validates_duration_editable() -> None:
    editable = _part()
    assert editable.duration_editable is True
    assert editable.to_dict()["durationEditable"] is True

    locked = replace(editable, duration_editable=False)
    assert locked.to_dict()["durationEditable"] is False

    with pytest.raises(TypeError, match="duration_editable"):
        replace(editable, duration_editable="no")


def test_edit_part_presence_validation_and_capabilities() -> None:
    from uuid import uuid4

    from solin.core.remote_control.timer.contracts import TimerControlCapabilities, parse_timer_command

    base = {"commandId": str(uuid4()), "type": "edit_part", "scheduleRevision": 1, "partId": "part"}
    rename = parse_timer_command({**base, "title": None})
    duration = parse_timer_command({**base, "plannedSeconds": 60})
    both = parse_timer_command({**base, "title": "New", "plannedSeconds": 60})
    assert "title" not in duration.to_dict()
    assert rename.to_dict()["title"] is None
    for invalid in (
        {},
        {"plannedSeconds": None},
        {"plannedSeconds": True},
        {"plannedSeconds": 0},
        {"title": ""},
        {"title": 1},
        {"extra": 1},
    ):
        with pytest.raises((TypeError, ValueError)):
            parse_timer_command({**base, **invalid})
    caps = TimerControlCapabilities.from_feature_flags(
        TimerRemoteFeatureFlags(allow_custom_schedules=False, allow_schedule_structure_edits=True)
    )
    assert caps.allows_command(duration)
    assert not caps.allows_command(rename)
    assert not caps.allows_command(both)
    caps = TimerControlCapabilities.from_feature_flags(
        TimerRemoteFeatureFlags(allow_custom_schedules=True, allow_schedule_structure_edits=False)
    )
    assert caps.allows_command(rename)
    assert not caps.allows_command(duration)
    assert not caps.allows_command(both)


@pytest.mark.parametrize(
    ("policy", "public", "authenticated"),
    [
        (TimerRemoteHandAlertPolicy.DISABLED, None, None),
        (TimerRemoteHandAlertPolicy.AUTHENTICATED_ONLY, None, "names"),
        (TimerRemoteHandAlertPolicy.PUBLIC_COUNT, "count", "names"),
        (TimerRemoteHandAlertPolicy.PUBLIC_NAMES, "names", "names"),
    ],
)
def test_hand_policy_scopes_manual_and_zoom_events(policy, public, authenticated):
    state = RemoteTimerStateStore(hand_alert_policy=policy)
    manual = TimerHandAlert(manual=True)
    raised = TimerHandAlert(names=("Guest",))
    for alert in (manual, raised):
        previous = state.snapshot()
        changed = state.update_hand_alert(alert)
        snapshot = state.snapshot()
        assert changed == (authenticated is not None)
        assert (snapshot.public_live_revision > previous.public_live_revision) == (public is not None)
        assert snapshot.schedule_revision == previous.schedule_revision
        for signed_in, mode in ((False, public), (True, authenticated)):
            payload = hand_alert_payload(snapshot.hand_alert, policy, authenticated=signed_in)
            if mode is None:
                assert payload is None
            elif alert.manual:
                assert payload == {"kind": "manual"}
            else:
                assert payload and payload["count"] == len(raised.names)
                assert ("names" in payload) == (mode == "names")
