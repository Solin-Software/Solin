"""Presentation labels for control shortcut actions."""

from __future__ import annotations

from collections.abc import Iterable

from PySide6.QtCore import QCoreApplication, QT_TRANSLATE_NOOP

from solin.core.integrations.automation.control_shortcuts import (
    ACTION_MEDIA_NEXT,
    ACTION_MEDIA_PREVIOUS,
    ACTION_MEDIA_STOP,
    ACTION_MEDIA_TOGGLE,
    ACTION_PROJECTION_SCREENS_TOGGLE,
    ACTION_TIMER_START_NEXT,
    ACTION_TIMER_STOP,
    FIXED_CONTROL_ACTIONS,
    SCENE_NEXT,
    SCENE_OUTPUT_PROGRAM,
    SCENE_OUTPUTS,
    SCENE_PREVIOUS,
    parse_control_action,
    parse_gamepad_trigger,
    scene_step_action,
    scene_take_action,
)

_TR_CONTEXT = "ControlShortcutActions"
_FIXED_LABEL_SOURCES = {
    ACTION_MEDIA_TOGGLE: QT_TRANSLATE_NOOP("ControlShortcutActions", "Media: play / pause"),
    ACTION_MEDIA_NEXT: QT_TRANSLATE_NOOP("ControlShortcutActions", "Media: next item"),
    ACTION_MEDIA_PREVIOUS: QT_TRANSLATE_NOOP("ControlShortcutActions", "Media: previous item"),
    ACTION_MEDIA_STOP: QT_TRANSLATE_NOOP("ControlShortcutActions", "Media: stop projection"),
    ACTION_PROJECTION_SCREENS_TOGGLE: QT_TRANSLATE_NOOP(
        "ControlShortcutActions", "Projection: screens on / off"
    ),
    ACTION_TIMER_START_NEXT: QT_TRANSLATE_NOOP("ControlShortcutActions", "Timer: start next part"),
    ACTION_TIMER_STOP: QT_TRANSLATE_NOOP("ControlShortcutActions", "Timer: stop running part"),
}
_OUTPUT_SOURCES = {
    SCENE_OUTPUT_PROGRAM: QT_TRANSLATE_NOOP("ControlShortcutActions", "Program"),
    "projection": QT_TRANSLATE_NOOP("ControlShortcutActions", "Projection"),
}
_NEXT_SCENE = QT_TRANSLATE_NOOP("ControlShortcutActions", "{output}: next scene")
_PREVIOUS_SCENE = QT_TRANSLATE_NOOP("ControlShortcutActions", "{output}: previous scene")
_TAKE_SCENE = QT_TRANSLATE_NOOP("ControlShortcutActions", "{output}: scene “{scene}”")
_MISSING_SCENE = QT_TRANSLATE_NOOP("ControlShortcutActions", "deleted scene")
_CONTROLLER_BUTTON = QT_TRANSLATE_NOOP("ControlShortcutActions", "Controller button {number}")
_CONTROLLER_DIRECTIONS = {
    "up": QT_TRANSLATE_NOOP("ControlShortcutActions", "Controller D-pad up"),
    "down": QT_TRANSLATE_NOOP("ControlShortcutActions", "Controller D-pad down"),
    "left": QT_TRANSLATE_NOOP("ControlShortcutActions", "Controller D-pad left"),
    "right": QT_TRANSLATE_NOOP("ControlShortcutActions", "Controller D-pad right"),
}


def _tr(source: str) -> str:
    return QCoreApplication.translate(_TR_CONTEXT, source)


def control_action_label(
    action: str, collection_id: str = "", scene_names: dict[str, str] | None = None,
) -> str:
    ref = parse_control_action(action)
    if ref is None:
        return action
    if ref.kind in _FIXED_LABEL_SOURCES:
        return _tr(_FIXED_LABEL_SOURCES[ref.kind])
    output = _tr(_OUTPUT_SOURCES[ref.output])
    if ref.kind == SCENE_NEXT:
        return _tr(_NEXT_SCENE).format(output=output)
    if ref.kind == SCENE_PREVIOUS:
        return _tr(_PREVIOUS_SCENE).format(output=output)
    if ref.collection_id and ref.collection_id == collection_id:
        scene = (scene_names or {}).get(ref.scene_id) or _tr(_MISSING_SCENE)
    else:
        scene = QCoreApplication.translate("ScenesEditorView", "Unavailable")
    return _tr(_TAKE_SCENE).format(output=output, scene=scene)


def control_trigger_label(sequence: str) -> str:
    """Readable name for a key sequence or controller trigger."""
    trigger = parse_gamepad_trigger(sequence)
    if trigger is None:
        return sequence
    kind, number = trigger
    if kind == "button":
        return _tr(_CONTROLLER_BUTTON).format(number=number)
    return _tr(_CONTROLLER_DIRECTIONS[kind])


def control_action_options(collection_id: str, scenes: Iterable[tuple[str, str]]) -> list[dict[str, str]]:
    """Every action offered for new bindings, scenes in document order."""
    scene_list = list(scenes)
    names = dict(scene_list)
    actions = list(FIXED_CONTROL_ACTIONS)
    for output in SCENE_OUTPUTS:
        actions.append(scene_step_action(SCENE_NEXT, output))
        actions.append(scene_step_action(SCENE_PREVIOUS, output))
        if collection_id:
            actions.extend(
                scene_take_action(output, collection_id, scene_id) for scene_id, _ in scene_list
            )
    return [{"value": action, "label": control_action_label(action, collection_id, names)}
            for action in actions]


assert set(_FIXED_LABEL_SOURCES) == set(FIXED_CONTROL_ACTIONS)
assert set(_OUTPUT_SOURCES) == set(SCENE_OUTPUTS)
