import json
import sys
import uuid

import pytest

from solin.core.foundation.constants import QSETTINGS_PREFS_APP
from solin.core.foundation.settings_keys import SettingsKey
from solin.core.foundation.settings_store import SettingsStore
from solin.core.integrations.automation import shortcuts
from solin.core.integrations.automation.control_shortcuts import (
    ACTION_MEDIA_TOGGLE,
    FIXED_CONTROL_ACTIONS,
    SCENE_NEXT,
    SCENE_TAKE,
    ControlActionRef,
    ControlShortcut,
    next_timer_part_id,
    parse_control_action,
    parse_control_shortcuts,
    scene_step_action,
    scene_take_action,
    serialize_control_shortcuts,
    stepped_scene_id,
)
from solin.core.integrations.automation.settings import ControlShortcutSettingsStore
from solin.core.profiles.settings import ProfileSettings
from solin.ui.control_shortcut_labels import control_action_label, control_action_options


def _store() -> tuple[ControlShortcutSettingsStore, SettingsStore]:
    profile_settings = ProfileSettings.for_profile_id(f"control_keys_{uuid.uuid4().hex}")
    settings = SettingsStore.for_namespace(profile_settings.organization, QSETTINGS_PREFS_APP)
    return ControlShortcutSettingsStore(settings), settings


def test_control_shortcut_settings_roundtrip_and_defaults():
    store, settings = _store()
    try:
        assert store.background_enabled() is True
        assert store.shortcuts() == []
        shortcut = ControlShortcut("a", scene_take_action("program", "collection", "scene-1"), "F13")
        store.set_background_enabled(False)
        store.save_shortcuts([shortcut])
        assert store.background_enabled() is False
        assert store.shortcuts() == [shortcut]
        assert json.loads(settings.string(SettingsKey.CONTROL_KEYS_SHORTCUTS))[0]["sequence"] == "F13"
    finally:
        settings.clear()


def test_parse_control_shortcuts_skips_malformed_entries():
    raw = json.dumps([
        {"id": "ok", "action": ACTION_MEDIA_TOGGLE, "sequence": " Ctrl+F1 ", "enabled": False},
        {"id": "blank", "action": ACTION_MEDIA_TOGGLE, "sequence": "  "},
        {"action": 5, "sequence": "F2"},
        "nope",
    ])
    parsed = parse_control_shortcuts(raw)
    assert parsed == [ControlShortcut("ok", ACTION_MEDIA_TOGGLE, "Ctrl+F1", False)]
    assert parse_control_shortcuts("not json") == []
    assert parse_control_shortcuts('{"a": 1}') == []
    assert parse_control_shortcuts(serialize_control_shortcuts(parsed)) == parsed


def test_parse_control_shortcuts_keeps_stable_distinct_ids_for_entries_without_ids():
    entry = {"action": ACTION_MEDIA_TOGGLE, "sequence": "F13"}
    fallback_id = parse_control_shortcuts(json.dumps([entry]))[0].id
    persisted = {**entry, "id": fallback_id}
    raw = json.dumps([entry, {**entry, "id": ""}, persisted])

    parsed = parse_control_shortcuts(raw)

    assert len({item.id for item in parsed}) == 3
    assert parsed[-1].id == fallback_id
    assert parse_control_shortcuts(raw) == parsed
    assert parse_control_shortcuts(serialize_control_shortcuts(parsed)) == parsed


def test_parse_control_action_validates_scene_targets():
    for action in FIXED_CONTROL_ACTIONS:
        assert parse_control_action(action) == ControlActionRef(action)
    assert parse_control_action(scene_step_action(SCENE_NEXT, "projection")) == (
        ControlActionRef(SCENE_NEXT, "projection")
    )
    assert parse_control_action(scene_take_action("program", "collection:one", "id:with:colons")) == (
        ControlActionRef(SCENE_TAKE, "program", "id:with:colons", "collection:one")
    )
    assert parse_control_action("scene.next:elsewhere") is None
    assert parse_control_action("scene.take:program:") is None
    assert parse_control_action("media.explode") is None
    assert parse_control_action(None) is None


def test_stepped_scene_id_wraps_and_handles_unknown_current():
    scenes = ["a", "b", "c"]
    assert stepped_scene_id(scenes, "a", 1) == "b"
    assert stepped_scene_id(scenes, "c", 1) == "a"
    assert stepped_scene_id(scenes, "a", -1) == "c"
    assert stepped_scene_id(scenes, None, 1) == "a"
    assert stepped_scene_id(scenes, "gone", -1) == "c"
    assert stepped_scene_id([], "a", 1) is None


def test_next_timer_part_id_continues_after_furthest_reached_part():
    assert next_timer_part_id([("p1", True), ("p2", True)]) == "p1"
    assert next_timer_part_id([("p1", False), ("p2", True), ("p3", True)]) == "p2"
    # A part skipped earlier is not revisited once a later part has run.
    assert next_timer_part_id([("p1", True), ("p2", False), ("p3", True)]) == "p3"
    assert next_timer_part_id([("p1", False), ("p2", False)]) is None
    assert next_timer_part_id([]) is None


def test_windows_hotkey_translation_maps_modifiers_and_keys():
    assert shortcuts.windows_hotkey_for_sequence("F13") == (0, 0x7C)
    assert shortcuts.windows_hotkey_for_sequence("Ctrl+Alt+F13") == (0x0002 | 0x0001, 0x7C)
    assert shortcuts.windows_hotkey_for_sequence("Shift+Meta+PgDown") == (0x0004 | 0x0008, 0x22)
    assert shortcuts.windows_hotkey_for_sequence("") is None


def test_windows_hotkey_translation_preserves_layout_shift_state(monkeypatch):
    monkeypatch.setattr(shortcuts, "_scan_hotkey_character", lambda key: {
        "+": 0x1BB, "=": 0x0BB, "@": 0x632, "1": 0x131, "&": 0x031, "a": 0x041, "/": -1,
    }[key])
    assert shortcuts.windows_hotkey_for_sequence("Ctrl++") == (0x0006, 0xBB)
    assert shortcuts.windows_hotkey_for_sequence("Ctrl+=") == (0x0002, 0xBB)
    assert shortcuts.windows_hotkey_for_sequence("Alt+@") == (0x0003, 0x32)
    assert shortcuts.windows_hotkey_for_sequence("Ctrl+1") == (0x0006, 0x31)
    assert shortcuts.windows_hotkey_for_sequence("Ctrl+&") == (0x0002, 0x31)
    assert shortcuts.windows_hotkey_for_sequence("Ctrl+A") == (0x0002, 0x41)
    assert shortcuts.windows_hotkey_for_sequence("Ctrl+/") is None


@pytest.mark.skipif(sys.platform != "win32", reason="uses the Windows keyboard layout")
def test_registering_a_punctuation_key_preserves_outbound_key_mapping():
    expected = shortcuts._vk_for_key("=")
    shortcuts.windows_hotkey_for_sequence("Ctrl+=")
    assert shortcuts._vk_for_key("=") == expected


def test_control_action_labels_and_options_include_scenes():
    names = {"s1": "Stage"}
    action = scene_take_action("program", "collection", "s1")
    assert "Stage" in control_action_label(action, "collection", names)
    assert "Stage" not in control_action_label(action, "different-collection", names)
    options = control_action_options("collection", [("s1", "Stage"), ("s2", "Wide")])
    values = [item["value"] for item in options]
    assert values[: len(FIXED_CONTROL_ACTIONS)] == list(FIXED_CONTROL_ACTIONS)
    assert scene_take_action("projection", "collection", "s2") in values
    assert scene_step_action(SCENE_NEXT, "program") in values
    assert len(values) == len(set(values))


def test_gamepad_triggers_roundtrip_and_reject_garbage():
    from solin.core.integrations.automation.control_shortcuts import (
        gamepad_button_trigger,
        gamepad_direction_trigger,
        is_gamepad_trigger,
        parse_gamepad_trigger,
    )

    assert parse_gamepad_trigger(gamepad_button_trigger(3)) == ("button", 3)
    assert parse_gamepad_trigger(gamepad_direction_trigger("left")) == ("left", 0)
    assert not is_gamepad_trigger("gamepad:button:0")
    assert not is_gamepad_trigger("gamepad:button:x")
    assert not is_gamepad_trigger("gamepad:button:²")
    assert not is_gamepad_trigger("gamepad:button:" + "9" * 5000)
    assert not is_gamepad_trigger("Ctrl+F1")


def test_gamepad_reading_maps_buttons_axes_and_hat():
    from solin.controllers.gamepad_input import pressed_triggers

    assert pressed_triggers(0, 32767, 32767, 0, has_pov=False) == frozenset()
    assert pressed_triggers(0b101, 0, 65535, 0xFFFF) == frozenset({
        "gamepad:button:1", "gamepad:button:3", "gamepad:left", "gamepad:down",
    })
    assert pressed_triggers(0, 32767, 32767, 9000) == frozenset({"gamepad:right"})
    assert pressed_triggers(0, 32767, 32767, 4500) == frozenset({"gamepad:up", "gamepad:right"})
