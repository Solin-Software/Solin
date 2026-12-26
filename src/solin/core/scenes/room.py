"""Private session identity and participant grid, independent of authored room scenes."""

from dataclasses import dataclass

from solin.core.hosted_meeting.participant_video import SLOT_COUNT, valid_slot

ROOM_PREFIX = "@room:"
ROOM_SCENE_PREFIX = "@room-scene:"
PROGRAM_FEED = "@program"


@dataclass(frozen=True, slots=True)
class RoomLayout:
    id: str
    slots: tuple[int, ...]

    def __post_init__(self) -> None:
        if (
            not isinstance(self.id, str)
            or not self.id.startswith(ROOM_PREFIX)
            or self.id == ROOM_PREFIX
            or not self.slots
            or len(self.slots) > SLOT_COUNT
            or not all(map(valid_slot, self.slots))
            or len(set(self.slots)) != len(self.slots)
        ):
            raise ValueError("Invalid room layout")

    def can_follow(self, previous: "RoomLayout") -> bool:
        """A running session can lose seats, never add, replace or reorder them."""
        return self.id == previous.id and self.slots == tuple(s for s in previous.slots if s in self.slots)

    def cameras(self, message: dict) -> dict[str, dict]:
        """Validate transient video grants separately from the stable seat order."""
        slots = message.get("roomVideoSlots", self.slots)
        generations = message.get("roomVideoGenerations", {})
        if (
            not isinstance(slots, (tuple, list))
            or not all(valid_slot(slot) and slot in self.slots for slot in slots)
            or len(set(slots)) != len(slots)
            or not isinstance(generations, dict)
            or not generations.keys() <= {str(slot) for slot in self.slots}
            or any(type(value) is not int or value < 0 for value in generations.values())
        ):
            raise ValueError("Invalid room video grants")
        return {
            self._camera_id(slot): dict(
                kind="participant",
                id=self._camera_id(slot),
                slot=slot,
                generation=generations.get(str(slot), 0),
                profileId=message["profileId"],
            )
            for slot in self.slots
            if slot in slots
        }

    def _camera_id(self, slot: int) -> str:
        return f"{self.id}:{slot}"

    def layers(self) -> tuple[dict, ...]:
        """Place a single source full screen or center each row of a two-column grid."""
        count = len(self.slots)
        size = 1 if count == 1 else 0.5
        layers = []
        for index, slot in enumerate(self.slots):
            row, column = divmod(index, 2)
            columns = min(2, count - row * 2)
            layers.append(
                dict(
                    id=f"{self.id}:layer:{index}",
                    kind="camera",
                    sourceId=self._camera_id(slot),
                    visible=True,
                    x=(1 - columns * size) / 2 + column * size,
                    y=0.25 if count == 2 else row * size,
                    width=size,
                    height=size,
                    rotation=0,
                    mirror=False,
                    fit="contain",
                    crop={},
                )
            )
        return tuple(layers)
