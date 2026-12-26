"""Ordered profile mappings. Inputs name a command, outputs name an event."""

from dataclasses import dataclass

from .actions import valid_action
from .shortcuts import canonical_control_trigger, parse_chord

MEDIA_EVENTS = (
    "media_started",
    "media_ended",
    "video_started",
    "video_ended",
    "media_paused",
    "media_resumed",
)
ZOOM_EVENTS = ("zoom_before_meeting", "zoom_meeting_started", "zoom_after_meeting")
EVENTS = MEDIA_EVENTS + ZOOM_EVENTS


def available_events(platform: str) -> tuple[str, ...]:
    return EVENTS if platform == "win32" else MEDIA_EVENTS


def _valid_id(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value.isprintable()


@dataclass(frozen=True, slots=True)
class Binding:
    id: str
    action: str
    sequence: str
    enabled: bool = True

    def __post_init__(self) -> None:
        if not _valid_id(self.id) or not valid_action(self.action) or type(self.enabled) is not bool:
            raise ValueError("Invalid control binding")
        if not self.sequence or canonical_control_trigger(self.sequence) != self.sequence:
            raise ValueError("Invalid control trigger")


@dataclass(frozen=True, slots=True)
class Rule:
    id: str
    event: str
    sequence: str
    enabled: bool
    kind: str = "shortcut"
    relay_on: bool = False
    relay_port: str = ""

    def __post_init__(self) -> None:
        if not _valid_id(self.id) or self.event not in EVENTS or type(self.enabled) is not bool:
            raise ValueError("Invalid rule identity or event")
        if type(self.relay_on) is not bool or not isinstance(self.relay_port, str):
            raise ValueError("Invalid relay settings")
        if self.kind == "shortcut":
            if parse_chord(self.sequence) is None or self.relay_on or self.relay_port:
                raise ValueError("Invalid shortcut")
        elif self.kind == "usb_relay":
            if (
                self.sequence != ""
                or self.relay_port.strip() != self.relay_port
                or not self.relay_port.isprintable()
            ):
                raise ValueError("Invalid relay port")
        else:
            raise ValueError("Invalid automatic action")

    @property
    def destination(self) -> tuple[str, str, str]:
        return self.event, self.kind, self.sequence or self.relay_port


def _validate_rows[T](rows: tuple[T, ...], expected: type[T]) -> None:
    if not isinstance(rows, tuple) or not all(isinstance(row, expected) for row in rows):
        raise ValueError("Invalid automation rows")


@dataclass(frozen=True, slots=True)
class Automation:
    bindings: tuple[Binding, ...] = ()
    rules: tuple[Rule, ...] = ()
    background: bool = True
    enabled: bool = False

    def __post_init__(self) -> None:
        if type(self.background) is not bool or type(self.enabled) is not bool:
            raise ValueError("Invalid automation switches")
        _validate_rows(self.bindings, Binding)
        _validate_rows(self.rules, Rule)
        if len({b.id for b in self.bindings}) != len(self.bindings) or len({r.id for r in self.rules}) != len(
            self.rules
        ):
            raise ValueError("Duplicate automation identity")
        triggers = [b.sequence for b in self.bindings if b.enabled]
        if len(set(triggers)) != len(triggers):
            raise ValueError("Duplicate input trigger")
        if len({r.destination for r in self.rules}) != len(self.rules):
            raise ValueError("Duplicate automatic action")

    @property
    def executable_rules(self) -> tuple[Rule, ...]:
        incoming = {b.sequence for b in self.bindings if b.enabled}
        return tuple(r for r in self.rules if r.sequence not in incoming)
