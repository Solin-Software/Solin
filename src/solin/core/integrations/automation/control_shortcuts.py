"""Pure model for shortcuts that control Solin (incoming keys -> app actions).

The automatic shortcuts in ``auto_key_actions`` send keys *out* to other apps.
Control shortcuts are the opposite direction: a key chord, typically produced
by a game-controller mapper, triggers an action inside Solin.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Collection
from dataclasses import dataclass
from itertools import count
from urllib.parse import quote, unquote

ACTION_MEDIA_TOGGLE = "media.toggle"
ACTION_MEDIA_NEXT = "media.next"
ACTION_MEDIA_PREVIOUS = "media.previous"
ACTION_MEDIA_STOP = "media.stop"
ACTION_PROJECTION_SCREENS_TOGGLE = "projection.screens_toggle"
ACTION_TIMER_START_NEXT = "timer.start_next"
ACTION_TIMER_STOP = "timer.stop"

SCENE_NEXT = "scene.next"
SCENE_PREVIOUS = "scene.previous"
SCENE_TAKE = "scene.take"
_SCOPED_SCENE_TAKE = "scene.take.v2"

SCENE_OUTPUT_PROGRAM = "program"
SCENE_OUTPUT_PROJECTION = "projection"
SCENE_OUTPUTS = (SCENE_OUTPUT_PROGRAM, SCENE_OUTPUT_PROJECTION)

FIXED_CONTROL_ACTIONS = (
    ACTION_MEDIA_TOGGLE,
    ACTION_MEDIA_NEXT,
    ACTION_MEDIA_PREVIOUS,
    ACTION_MEDIA_STOP,
    ACTION_PROJECTION_SCREENS_TOGGLE,
    ACTION_TIMER_START_NEXT,
    ACTION_TIMER_STOP,
)


@dataclass(frozen=True, slots=True)
class ControlActionRef:
    """A parsed action id. Scene actions carry their output and scene."""

    kind: str
    output: str = ""
    scene_id: str = ""
    collection_id: str = ""

    def available_in(self, collection_id: str, scene_ids: Collection[str]) -> bool:
        return self.kind != SCENE_TAKE or (
            bool(self.collection_id) and self.collection_id == collection_id
            and self.scene_id in scene_ids
        )


def scene_step_action(kind: str, output: str) -> str:
    return f"{kind}:{output}"


def scene_take_action(output: str, collection_id: str, scene_id: str) -> str:
    return f"{_SCOPED_SCENE_TAKE}:{output}:{quote(collection_id, safe='')}:{scene_id}"


def parse_control_action(text: object) -> ControlActionRef | None:
    if not isinstance(text, str):
        return None
    if text in FIXED_CONTROL_ACTIONS:
        return ControlActionRef(text)
    kind, _, rest = text.partition(":")
    if kind in (SCENE_NEXT, SCENE_PREVIOUS):
        return ControlActionRef(kind, rest) if rest in SCENE_OUTPUTS else None
    if kind == _SCOPED_SCENE_TAKE:
        output, _, target = rest.partition(":")
        collection_id, _, scene_id = target.partition(":")
        if output in SCENE_OUTPUTS and collection_id and scene_id:
            return ControlActionRef(SCENE_TAKE, output, scene_id, unquote(collection_id))
    # The old format cannot identify the chosen collection. Keep it editable.
    if kind == SCENE_TAKE:
        output, _, scene_id = rest.partition(":")
        if output in SCENE_OUTPUTS and scene_id:
            return ControlActionRef(kind, output, scene_id)
    return None


def stepped_scene_id(scene_ids: list[str], current: str | None, step: int) -> str | None:
    """Cycle through scenes in document order; an unknown current starts at the edge."""
    if not scene_ids:
        return None
    if current not in scene_ids:
        return scene_ids[0] if step > 0 else scene_ids[-1]
    return scene_ids[(scene_ids.index(current) + step) % len(scene_ids)]


def next_timer_part_id(parts: list[tuple[str, bool]]) -> str | None:
    """Pick the first never-started part after the furthest part already reached.

    ``parts`` is ``(part_id, is_idle)`` in schedule order.
    """
    reached = max((index for index, (_, idle) in enumerate(parts) if not idle), default=-1)
    return next((part_id for part_id, idle in parts[reached + 1:] if idle), None)


GAMEPAD_PREFIX = "gamepad:"
GAMEPAD_DIRECTIONS = ("up", "down", "left", "right")


def gamepad_button_trigger(button: int) -> str:
    """A controller button, 1-based as Windows numbers them; any controller matches."""
    return f"{GAMEPAD_PREFIX}button:{int(button)}"


def gamepad_direction_trigger(direction: str) -> str:
    if direction not in GAMEPAD_DIRECTIONS:
        raise ValueError(f"Unknown controller direction: {direction}")
    return f"{GAMEPAD_PREFIX}{direction}"


def parse_gamepad_trigger(text: object) -> tuple[str, int] | None:
    """Return ``("button", n)`` or ``(direction, 0)`` for a controller trigger."""
    if not isinstance(text, str) or not text.startswith(GAMEPAD_PREFIX):
        return None
    rest = text[len(GAMEPAD_PREFIX):]
    if rest in GAMEPAD_DIRECTIONS:
        return rest, 0
    kind, _, number = rest.partition(":")
    if kind == "button" and number.isascii() and number.isdecimal():
        number = number.lstrip("0")
        if 0 < len(number) <= 2 and int(number) <= 32:
            return "button", int(number)
    return None


def is_gamepad_trigger(text: object) -> bool:
    return parse_gamepad_trigger(text) is not None


@dataclass(frozen=True, slots=True)
class ControlShortcut:
    id: str
    action: str
    sequence: str
    enabled: bool = True

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "action": self.action,
            "sequence": self.sequence,
            "enabled": self.enabled,
        }


def parse_control_shortcuts(raw: object) -> list[ControlShortcut]:
    try:
        parsed = json.loads(str(raw or "[]"))
    except (TypeError, json.JSONDecodeError):
        return []
    if not isinstance(parsed, list):
        return []

    used_ids = {
        item["id"] for item in parsed
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    # Keep the identity of entries without IDs stable until a save persists them.
    fallback_ids = (
        uuid.uuid5(uuid.NAMESPACE_URL, f"solin:control-shortcut:{index}").hex
        for index in count()
    )
    shortcuts: list[ControlShortcut] = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        action = item.get("action")
        sequence = item.get("sequence")
        if not isinstance(action, str) or not isinstance(sequence, str) or not sequence.strip():
            continue
        identifier = item.get("id")
        if not isinstance(identifier, str) or not identifier:
            identifier = next(candidate for candidate in fallback_ids if candidate not in used_ids)
            used_ids.add(identifier)
        shortcuts.append(
            ControlShortcut(identifier, action, sequence.strip(), bool(item.get("enabled", True)))
        )
    return shortcuts


def serialize_control_shortcuts(shortcuts: list[ControlShortcut]) -> str:
    return json.dumps([shortcut.to_dict() for shortcut in shortcuts])


__all__ = [
    "GAMEPAD_DIRECTIONS",
    "GAMEPAD_PREFIX",
    "gamepad_button_trigger",
    "gamepad_direction_trigger",
    "is_gamepad_trigger",
    "parse_gamepad_trigger",
    "ACTION_MEDIA_NEXT",
    "ACTION_MEDIA_PREVIOUS",
    "ACTION_MEDIA_STOP",
    "ACTION_MEDIA_TOGGLE",
    "ACTION_PROJECTION_SCREENS_TOGGLE",
    "ACTION_TIMER_START_NEXT",
    "ACTION_TIMER_STOP",
    "FIXED_CONTROL_ACTIONS",
    "SCENE_NEXT",
    "SCENE_OUTPUTS",
    "SCENE_OUTPUT_PROGRAM",
    "SCENE_OUTPUT_PROJECTION",
    "SCENE_PREVIOUS",
    "SCENE_TAKE",
    "ControlActionRef",
    "ControlShortcut",
    "next_timer_part_id",
    "parse_control_action",
    "parse_control_shortcuts",
    "scene_step_action",
    "scene_take_action",
    "serialize_control_shortcuts",
    "stepped_scene_id",
]
