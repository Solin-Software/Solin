"""Application defaults. Per-profile automatic preparation is a separate preference."""

from dataclasses import dataclass
from enum import StrEnum

KEEP_MEETING_IMAGES_FOR_MANUAL_CLEANUP = False
AUTO_RECOVER_PREPARED_MEETING_IMAGES = True
AUTO_UPDATE_PREPARED_MEETINGS = True


@dataclass(frozen=True, slots=True)
class MeetingContentPolicy:
    keep_images_for_manual_cleanup: bool = KEEP_MEETING_IMAGES_FOR_MANUAL_CLEANUP
    auto_recover_images: bool = AUTO_RECOVER_PREPARED_MEETING_IMAGES
    auto_update: bool = AUTO_UPDATE_PREPARED_MEETINGS


DEFAULT_POLICY = MeetingContentPolicy()


class Operation(StrEnum):
    MAINTAIN = "maintain"
    REPAIR = "repair"
    UPDATE = "update"
