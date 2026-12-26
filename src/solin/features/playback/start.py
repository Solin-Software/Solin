"""Per-open playback decisions. A hold and a song lead-in can overlap."""

from dataclasses import dataclass
from enum import Enum, auto

from ..profiles.model import Options
from .queue import Track

LEAD_IN_MS = 3500
MIN_DURATION_MS = 5000


class OpenReason(Enum):
    SELECTION = auto()
    NAVIGATION = auto()
    REPLAY = auto()


class Announcement(Enum):
    OFF = auto()
    WAITING_FOR_PLAY = auto()
    LEAD_IN = auto()
    READY = auto()
    ENDED = auto()


class Hold(Enum):
    OFF = auto()
    WAITING = auto()
    RESOLVED = auto()


@dataclass(slots=True)
class PlaybackStart:
    announcement: Announcement = Announcement.OFF
    hold: Hold = Hold.OFF
    pause_regular: bool = False

    @classmethod
    def for_track(
        cls, track: Track, options: Options, reason: OpenReason, *, start_paused: bool, hold: bool
    ) -> "PlaybackStart":
        video = track.media_type == "video"
        announce = (
            video
            and reason is OpenReason.SELECTION
            and track.song
            and options.announce_songs
            and track.start_trim_ticks <= 0
            and track.end_trim_ticks <= 0
            and (track.duration == 0 or track.duration > MIN_DURATION_MS)
        )
        policy = cls(
            hold=Hold.WAITING if hold else Hold.OFF,
            pause_regular=start_paused
            or (video and reason is not OpenReason.REPLAY and options.start_videos_paused),
        )
        if announce:
            policy.announcement = Announcement.WAITING_FOR_PLAY if start_paused else Announcement.LEAD_IN
        return policy

    @property
    def suppressed(self) -> bool:
        return self.announcement is not Announcement.OFF

    @property
    def paused(self) -> bool:
        if self.hold is not Hold.OFF:
            return True
        if self.suppressed:
            return self.announcement is not Announcement.LEAD_IN
        return self.pause_regular

    @property
    def transport_blocked(self) -> bool:
        return self.hold is not Hold.OFF or self.announcement is Announcement.LEAD_IN

    @property
    def seek_blocked(self) -> bool:
        return self.hold is not Hold.OFF or self.suppressed
