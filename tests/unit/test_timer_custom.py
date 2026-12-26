import pytest

from solin.features.timer.custom_schedule import (
    TimerOperationError,
    duplicate_custom_schedule,
    edit_custom_schedule,
    replace_custom_schedule_entries,
    replace_custom_timing_settings,
)
from solin.features.timer.models import CustomSectionIcon, CustomTimerSchedule, PartState, TimerSection
from solin.features.timer.pacing import adjustment_weights
from solin.features.timer.pacing_models import PacingTransitions


@pytest.mark.parametrize("action", ["move_part", "move_section", "replace"])
def test_invalid_destination_or_draft_leaves_original_order_and_fields(action):
    schedule = CustomTimerSchedule.new("Program")
    edit_custom_schedule(schedule, "add_part", title="Opening", planned_seconds=90)
    edit_custom_schedule(schedule, "add_section", title="Talks")
    part, section = schedule.entries
    original = schedule.to_dict()
    with pytest.raises(TimerOperationError):
        if action == "move_part":
            edit_custom_schedule(
                schedule, action, part_id=part.id, section_id=section.id, before_id="missing"
            )
        elif action == "move_section":
            edit_custom_schedule(schedule, action, section_id=section.id, before_id="missing")
        else:
            replace_custom_schedule_entries(
                schedule,
                [
                    {"type": "part", "id": part.id, "title": "Changed", "plannedSeconds": 91},
                    {"type": "section", "id": section.id, "title": "Talks", "parts": [None]},
                ],
            )
    assert schedule.to_dict() == original


def test_timing_settings_validate_before_mutating_and_honor_optional_updates():
    schedule = CustomTimerSchedule.new("Schedule")
    edit_custom_schedule(schedule, "add_part", title="Part", planned_seconds=300)
    part = schedule.parts[0]
    with pytest.raises(TimerOperationError):
        replace_custom_timing_settings(
            schedule,
            start_time="19:30",
            end_time=None,
            weights={part.id: 50},
        )
    assert part.adjustment_weight == 0
    assert schedule.to_dict()["pacing_window"] is None

    replace_custom_timing_settings(
        schedule,
        start_time="19:30",
        end_time="20:00",
        untracked_seconds=120,
        update_untracked=True,
    )
    replace_custom_timing_settings(
        schedule,
        start_time="19:30",
        end_time="20:05",
        untracked_seconds=999999,
        update_untracked=False,
    )
    assert schedule.pacing_window is not None
    assert schedule.pacing_window.untracked_seconds == 120
    replace_custom_timing_settings(
        schedule,
        start_time="19:30",
        end_time="20:05",
        update_untracked=True,
    )
    assert schedule.pacing_window is not None
    assert schedule.pacing_window.untracked_seconds is None


@pytest.mark.parametrize("edit_mode", ["part", "structure"])
def test_shortened_custom_part_keeps_weight_when_timing_settings_are_saved(edit_mode):
    schedule = CustomTimerSchedule.new("Schedule")
    edit_custom_schedule(schedule, "add_part", title="Part", planned_seconds=300)
    part_id = schedule.parts[0].id
    edit_custom_schedule(schedule, "set_adjustment_weight", part_id=part_id, adjustment_weight=50)

    def change_duration(seconds):
        if edit_mode == "part":
            edit_custom_schedule(schedule, "set_part_seconds", part_id=part_id, planned_seconds=seconds)
        else:
            replace_custom_schedule_entries(
                schedule,
                [
                    {
                        "type": "part",
                        "id": part_id,
                        "title": "Part",
                        "plannedSeconds": seconds,
                    }
                ],
            )

    change_duration(60)
    assert schedule.parts[0].adjustment_weight == 50
    change_duration(30)
    part = schedule.parts[0]
    assert part.planned_seconds == 30
    assert part.adjustment_weight == 50
    replace_custom_timing_settings(
        schedule,
        start_time=None,
        end_time=None,
        weights={part_id: part.adjustment_weight},
    )
    assert schedule.parts[0].adjustment_weight == 50


def test_custom_schedule_load_preserves_ineligible_weight_without_adjusting_the_part():
    schedule = CustomTimerSchedule.new("Schedule")
    edit_custom_schedule(schedule, "add_part", title="Short", planned_seconds=30)
    edit_custom_schedule(schedule, "add_part", title="Eligible", planned_seconds=60)
    saved = schedule.to_dict()
    for entry in saved["entries"]:
        entry["adjustment_weight"] = 50

    loaded = CustomTimerSchedule.from_dict(saved)
    assert [part.adjustment_weight for part in loaded.parts] == [50, 50]
    assert adjustment_weights(loaded, loaded.parts) == {loaded.parts[1].id: 50}


def test_moves_and_duplication_preserve_group_style_and_remap_transition_ids():
    schedule = CustomTimerSchedule.new("Workshop")
    edit_custom_schedule(schedule, "add_section", title="Opening", icon="book", color="#41B6C4")
    edit_custom_schedule(schedule, "add_section", title="Practice", icon="none")
    opening, practice = schedule.entries
    edit_custom_schedule(schedule, "add_part", title="Intro", planned_seconds=120, section_id=opening.id)
    edit_custom_schedule(schedule, "add_part", title="Break", planned_seconds=20)
    intro, pause = schedule.parts
    with pytest.raises(TimerOperationError):
        edit_custom_schedule(schedule, "delete_section", section_id=opening.id)
    with pytest.raises(TimerOperationError):
        edit_custom_schedule(
            schedule, "set_section_appearance", section_id=opening.id, icon="clock", color="red"
        )
    replace_custom_timing_settings(
        schedule,
        start_time="23:55",
        end_time="00:05",
        before_parts={intro.id: 120},
        closing_seconds=60,
        update_closing=True,
    )
    edit_custom_schedule(schedule, "move_part", part_id=pause.id, section_id=opening.id, before_id=intro.id)
    edit_custom_schedule(schedule, "move_part", part_id=intro.id, section_id=practice.id)
    edit_custom_schedule(schedule, "move_section", section_id=opening.id)
    intro.state = PartState.STOPPED
    intro.accumulated_seconds = 45
    restored = CustomTimerSchedule.from_dict(schedule.to_dict())
    assert [(part.id, part.section_id) for part in restored.parts] == [
        (intro.id, practice.id),
        (pause.id, opening.id),
    ]
    assert restored.parts[0].accumulated_seconds == 45
    copy = duplicate_custom_schedule(restored, "Second workshop")
    assert copy.pacing_window and copy.pacing_window.duration_seconds == 600
    assert copy.pacing_window.transitions == PacingTransitions(((copy.parts[0].id, 120),), 60)
    assert copy.parts[0].id != intro.id and copy.parts[0].state is PartState.IDLE
    assert [(entry.icon, entry.color) for entry in copy.entries if isinstance(entry, TimerSection)] == [
        (CustomSectionIcon.NONE, None),
        (CustomSectionIcon.BOOK, "#41b6c4"),
    ]
    edit_custom_schedule(restored, "delete_part", part_id=intro.id)
    assert restored.pacing_window and not restored.pacing_window.transitions.before_part_seconds


def test_bulk_reorder_retains_stopped_history_and_prunes_removed_transitions():
    schedule = CustomTimerSchedule.new("Workshop")
    for title in ("First", "Second"):
        edit_custom_schedule(schedule, "add_part", title=title, planned_seconds=120)
    first, second = schedule.parts
    first.state = PartState.STOPPED
    first.accumulated_seconds = 30
    replace_custom_timing_settings(
        schedule, start_time="10:00", end_time="10:15", before_parts={first.id: 10, second.id: 30}
    )
    replace_custom_schedule_entries(
        schedule,
        [
            {
                "type": "section",
                "title": "New group",
                "parts": [{"id": first.id, "title": "Moved", "plannedSeconds": 120}],
            }
        ],
    )
    (moved,) = schedule.parts
    assert moved.section_id == schedule.entries[0].id
    assert moved.id == first.id and moved.accumulated_seconds == 30
    assert schedule.pacing_window and schedule.pacing_window.transitions.before_part_seconds == (
        (first.id, 10),
    )
