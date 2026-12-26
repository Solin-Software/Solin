import pytest

from solin.features.automations.actions import (
    FIXED_CONTROL_ACTIONS,
    SCENE_NEXT,
    SCENE_OUTPUTS,
    parse_control_action,
    scene_step_action,
    scene_take_action,
    valid_action,
)


@pytest.mark.parametrize("action", FIXED_CONTROL_ACTIONS)
def test_fixed_actions_are_valid_binding_targets(action):
    assert valid_action(action)
    ref = parse_control_action(action)
    assert ref and ref.kind == action


@pytest.mark.parametrize("output", SCENE_OUTPUTS)
def test_scene_actions_round_trip_with_opaque_ids(output):
    collection = "Sunday:ação/100%"
    scene_id = "camera:wide"
    step = parse_control_action(scene_step_action(SCENE_NEXT, output))
    assert step and step.kind == SCENE_NEXT and step.output == output
    take = parse_control_action(scene_take_action(output, collection, scene_id))
    assert take and (take.output, take.collection_id, take.scene_id) == (output, collection, scene_id)


def test_unscoped_binding_can_be_edited_without_assigning_it_a_collection():
    action = "scene.take:program:camera:wide"
    assert valid_action(action)
    ref = parse_control_action(action)
    assert ref and ref.scene_id == "camera:wide" and not ref.collection_id


@pytest.mark.parametrize(
    "action",
    (
        None,
        "",
        "toggle",
        "media.unknown",
        "scene.previous:other",
        "scene.next:projection:extra",
        "scene.take:program:",
        "scene.take.v2:program::id",
        "scene.take.v2:program:collection:",
        "scene.take.v2:program:%FF:id",
        "scene.take.v2:program:%00:id",
        "scene.take.v2:program:%zzz:id",
        "scene.take.v2:program:collection:bad\nvalue",
    ),
)
def test_malformed_action_ids_are_rejected(action):
    assert parse_control_action(action) is None
