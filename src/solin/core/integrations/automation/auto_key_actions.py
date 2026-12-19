"""Pure automatic action model and serialization.

An automatic action runs when an app event occurs. It either sends a keyboard
shortcut or switches a USB relay. Older versions read only shortcut actions and
skip relay actions, because those have no key sequence.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass

EVENT_MEDIA_STARTED = "media_started"
EVENT_MEDIA_ENDED = "media_ended"
EVENT_MEDIA_PAUSED = "media_paused"
EVENT_MEDIA_RESUMED = "media_resumed"
# A video with picture (not an audio-only song) appears on or leaves the screen.
EVENT_VIDEO_STARTED = "video_started"
EVENT_VIDEO_ENDED = "video_ended"
EVENT_ZOOM_BEFORE_MEETING = "zoom_before_meeting"
EVENT_ZOOM_MEETING_STARTED = "zoom_meeting_started"
EVENT_ZOOM_AFTER_MEETING = "zoom_after_meeting"

_MEDIA_EVENTS = (
    EVENT_MEDIA_STARTED,
    EVENT_MEDIA_ENDED,
    EVENT_VIDEO_STARTED,
    EVENT_VIDEO_ENDED,
    EVENT_MEDIA_PAUSED,
    EVENT_MEDIA_RESUMED,
)
_WINDOWS_EVENTS = (
    EVENT_ZOOM_BEFORE_MEETING,
    EVENT_ZOOM_MEETING_STARTED,
    EVENT_ZOOM_AFTER_MEETING,
)
AUTO_KEY_EVENTS = _MEDIA_EVENTS + _WINDOWS_EVENTS

KIND_SHORTCUT = "shortcut"
KIND_USB_RELAY = "usb_relay"
AUTO_ACTION_KINDS = (KIND_SHORTCUT, KIND_USB_RELAY)

# The events whose relay actions describe the "nothing shown" state, which is
# restored when Solin starts and before it quits.
IDLE_EVENTS = (EVENT_MEDIA_ENDED, EVENT_VIDEO_ENDED)


def available_auto_key_events(platform: str) -> tuple[str, ...]:
    """Filter runtime capabilities without discarding saved actions."""
    return AUTO_KEY_EVENTS if platform == "win32" else _MEDIA_EVENTS


def first_shortcut_chord(sequence: str) -> str:
    """Take one portable Qt chord, preserving comma when it is the key.

    Qt represents a comma key as ``,`` or ``Ctrl+,`` and separates subsequent
    chords with another comma. Splitting on every comma loses that key.
    """
    text = sequence.strip()
    separator = text.find(",")
    if separator < 0:
        return text
    comma_is_key = separator == 0 or text[:separator].rstrip().endswith("+")
    return text[:separator + int(comma_is_key)].strip()


@dataclass(frozen=True)
class AutoKeyAction:
    id: str
    event: str
    sequence: str = ""
    enabled: bool = True
    kind: str = KIND_SHORTCUT
    # USB relay actions: the state to set, and the serial port; empty selects
    # the only connected LCUS-1 board automatically.
    relay_on: bool = False
    relay_port: str = ""

    @property
    def is_relay(self) -> bool:
        return self.kind == KIND_USB_RELAY

    @classmethod
    def from_dict(cls, data: dict) -> AutoKeyAction | None:
        if not isinstance(data, dict):
            return None
        event = str(data.get("event") or "")
        kind = str(data.get("kind") or KIND_SHORTCUT)
        if event not in AUTO_KEY_EVENTS or kind not in AUTO_ACTION_KINDS:
            return None
        action_id = str(data.get("id") or uuid.uuid4().hex)
        enabled = bool(data.get("enabled", True))
        if kind == KIND_USB_RELAY:
            return cls(
                id=action_id,
                event=event,
                enabled=enabled,
                kind=kind,
                relay_on=bool(data.get("relay_on", False)),
                relay_port=str(data.get("relay_port") or ""),
            )
        sequence = first_shortcut_chord(str(data.get("sequence") or ""))
        if not sequence:
            return None
        return cls(id=action_id, event=event, sequence=sequence, enabled=enabled)

    def to_dict(self) -> dict:
        data: dict = {
            "id": self.id,
            "event": self.event,
            "sequence": self.sequence,
            "enabled": self.enabled,
        }
        if self.is_relay:
            data.update(kind=self.kind, relay_on=self.relay_on, relay_port=self.relay_port)
        return data


def parse_actions(raw: object) -> list[AutoKeyAction]:
    try:
        parsed = json.loads(str(raw or "[]"))
    except (TypeError, json.JSONDecodeError):
        return []
    if not isinstance(parsed, list):
        return []
    actions: list[AutoKeyAction] = []
    for item in parsed:
        action = AutoKeyAction.from_dict(item)
        if action is not None:
            actions.append(action)
    return actions


def serialize_actions(actions: list[AutoKeyAction]) -> str:
    return json.dumps([action.to_dict() for action in actions])


__all__ = [
    "AUTO_ACTION_KINDS",
    "AUTO_KEY_EVENTS",
    "IDLE_EVENTS",
    "KIND_SHORTCUT",
    "KIND_USB_RELAY",
    "EVENT_MEDIA_ENDED",
    "EVENT_MEDIA_PAUSED",
    "EVENT_MEDIA_RESUMED",
    "EVENT_MEDIA_STARTED",
    "EVENT_VIDEO_ENDED",
    "EVENT_VIDEO_STARTED",
    "EVENT_ZOOM_BEFORE_MEETING",
    "EVENT_ZOOM_MEETING_STARTED",
    "EVENT_ZOOM_AFTER_MEETING",
    "AutoKeyAction",
    "available_auto_key_events",
    "first_shortcut_chord",
    "parse_actions",
    "serialize_actions",
]
