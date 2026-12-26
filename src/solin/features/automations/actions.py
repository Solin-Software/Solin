"""Stable incoming action IDs shared by bindings and command targets."""

from dataclasses import dataclass
from urllib.parse import quote, unquote

MEDIA_COMMANDS = ("toggle", "previous", "next", "stop", "mute", "up", "down")
PROJECTION_SCREENS_TOGGLE = "projection.screens_toggle"
TIMER_START_NEXT = "timer.start_next"
TIMER_STOP = "timer.stop"
FIXED_CONTROL_ACTIONS = (
    *(f"media.{key}" for key in MEDIA_COMMANDS),
    PROJECTION_SCREENS_TOGGLE,
    TIMER_START_NEXT,
    TIMER_STOP,
)

SCENE_NEXT = "scene.next"
SCENE_PREVIOUS = "scene.previous"
SCENE_TAKE = "scene.take"
_SCOPED_SCENE_TAKE = "scene.take.v2"
SCENE_OUTPUTS = ("program", "projection")


@dataclass(frozen=True, slots=True)
class ControlActionRef:
    kind: str
    output: str = ""
    scene_id: str = ""
    collection_id: str = ""


def scene_step_action(kind: str, output: str) -> str:
    return f"{kind}:{output}"


def scene_take_action(output: str, collection_id: str, scene_id: str) -> str:
    return f"{_SCOPED_SCENE_TAKE}:{output}:{quote(collection_id, safe='')}:{scene_id}"


def parse_control_action(text: object) -> ControlActionRef | None:
    if not isinstance(text, str) or not text.isprintable():
        return None
    if text in FIXED_CONTROL_ACTIONS:
        return ControlActionRef(text)
    kind, _, target = text.partition(":")
    if kind in (SCENE_NEXT, SCENE_PREVIOUS):
        return ControlActionRef(kind, target) if target in SCENE_OUTPUTS else None
    output, _, value = target.partition(":")
    if output not in SCENE_OUTPUTS:
        return None
    if kind == SCENE_TAKE and value.strip():
        # Old bindings can be edited, but only a scoped target can take a scene.
        return ControlActionRef(kind, output, value)
    if kind == _SCOPED_SCENE_TAKE:
        encoded, _, scene_id = value.partition(":")
        try:
            collection_id = unquote(encoded, errors="strict")
        except UnicodeDecodeError:
            return None
        if (
            scene_id.strip()
            and collection_id.strip()
            and collection_id.isprintable()
            and quote(collection_id, safe="") == encoded
        ):
            return ControlActionRef(SCENE_TAKE, output, scene_id, collection_id)
    return None


def valid_action(action: str) -> bool:
    return parse_control_action(action) is not None
