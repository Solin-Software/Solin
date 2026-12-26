"""Translation of installed shortcut documents and OBS configuration."""

import json

import pytest

from solin.features.profiles.legacy import read_automation, read_obs


@pytest.mark.parametrize(
    ("sequence", "expected"), [("Ctrl+,, Ctrl+S", "Ctrl+,"), (", ", ","), ("Ctrl+S,Ctrl+T", "Ctrl+S")]
)
def test_shortcuts_preserve_comma_and_only_use_first_outgoing_chord(sequence, expected):
    values = {
        "auto_keys/actions": json.dumps(
            [
                {"event": "media_started", "sequence": sequence},
                None,
                {"event": "unknown", "sequence": "F3"},
            ]
        ),
        "control_keys/shortcuts": json.dumps(
            [
                {"action": "media.down", "sequence": "gamepad:button:003"},
                {"action": "media.mute", "sequence": "F3", "enabled": False},
                {"action": "unknown", "sequence": "F4"},
            ]
        ),
    }
    controls = read_automation(values, {})
    assert controls.background and not controls.enabled
    assert [(b.sequence, b.enabled) for b in controls.bindings] == [("gamepad:button:3", True), ("F3", False)]
    assert [r.sequence for r in controls.rules] == [expected]


@pytest.mark.parametrize("invalid", [{"relay_port": 3}, {"relay_on": "unexpected"}])
def test_damaged_relay_settings_cannot_select_a_device_or_state(invalid):
    action = {"event": "video_started", "kind": "usb_relay", **invalid}
    with pytest.raises(ValueError):
        read_automation({"auto_keys/actions": json.dumps([action])}, {})


def test_conflicting_relay_states_do_not_silently_pick_an_output():
    action = {"event": "video_ended", "kind": "usb_relay"}
    with pytest.raises(ValueError):
        read_automation({"auto_keys/actions": json.dumps([action, dict(action, relay_on=True)])}, {})


@pytest.mark.parametrize("port", [None, "invalid", 0, 65536, True])
def test_missing_or_damaged_obs_port_never_enables_fallback_endpoint(port):
    settings = read_obs({"obs/enabled": True, "obs/port": port, "obs/media_window_scene": "Media"})
    assert not settings.enabled and settings.media_scene == "Media"
