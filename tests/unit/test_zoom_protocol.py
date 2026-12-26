"""Validate worker replies before exposing participant targets or partial actions."""

import pytest

from solin.features.zoom.protocol import parse_participant_result, parse_snapshot
from solin.features.zoom.state import ParticipantAction, StepFailure

_REFERENCE = "a" * 32


@pytest.mark.parametrize(
    ("status", "references"),
    [
        ("ready", [_REFERENCE, _REFERENCE]),
        ("partial", [_REFERENCE]),
        ("panel_closed", [None]),
    ],
)
def test_invalid_roster_cannot_publish_targets(status, references):
    with pytest.raises(ValueError):
        parse_snapshot(
            {
                "status": status,
                "chronological": False,
                "error": None,
                "hands": [{"name": "Guest", "audio": "muted", "reference": ref} for ref in references],
            }
        )


def test_partial_action_requires_failure_at_first_unfinished_step():
    action = ParticipantAction.MUTE_AND_LOWER
    payload = {
        "action": action.value,
        "reference": _REFERENCE,
        "completed_steps": [{"step": "mute", "status": "changed"}],
        "failure": {"step": "lower_hand", "code": "participant_changed"},
        "cancelled": False,
    }
    result = parse_participant_result(payload, action, _REFERENCE)
    assert not result.ok and result.failure == StepFailure("lower_hand", "participant_changed")
    assert [step.step for step in result.completed_steps] == ["mute"]
    for invalid in ({"failure": None}, {"reference": "b" * 32}, {"completed_steps": []}, {"cancelled": True}):
        with pytest.raises(ValueError):
            parse_participant_result(payload | invalid, action, _REFERENCE)
