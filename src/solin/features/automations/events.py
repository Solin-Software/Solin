"""Profile-scoped projection transitions and confirmed meeting events."""

from PySide6.QtCore import QObject, Signal, Slot

from ..playback.preparation import RenderedStill
from ..playback.service import PlaybackService
from ..zoom.meeting import MeetingPhase
from ..zoom.presenter import ZoomAutomation
from .model import Rule


class AutomationEvents(QObject):
    # PySide keeps QObject.event(QEvent) callable on the bound signal. Stubs lack this overload.
    event: Signal = Signal(str)  # pyright: ignore[reportIncompatibleMethodOverride]
    obsActiveChanged = Signal(bool)

    def __init__(self, parent: QObject, *, player: PlaybackService, zoom: ZoomAutomation | None = None):
        super().__init__(parent)
        self._player = player
        self._zoom = zoom
        self._started = self._closed = self._frozen = False
        self._obs_active = False
        self._media = self._video = False
        self._epoch = -1
        self._paused = False

    def configure(self, rules: tuple[Rule, ...], enabled: bool) -> None:
        if self._zoom is not None and not self._closed:
            split = enabled and any(
                rule.enabled and rule.event in (MeetingPhase.BEFORE, MeetingPhase.AFTER) for rule in rules
            )
            self._zoom.set_split_meeting_actions(split)

    def start(self) -> None:
        if self._closed or self._started:
            return
        self._started = True
        self._player.trackChanged.connect(self._sync)
        self._player.stateChanged.connect(self._sync)
        self._player.outputsChanged.connect(self._sync)
        if self._zoom is not None:
            self._zoom.meetingCompleted.connect(self._publish)
        self._sync()

    def freeze(self, frozen: bool) -> None:
        if self._closed or frozen == self._frozen:
            return
        self._frozen = frozen
        if self._started and not frozen:
            self._sync()

    def shutdown(self) -> None:
        self._closed = True

    @Slot(str)
    def _publish(self, name: str) -> None:
        if not self._closed and not self._frozen:
            self.event.emit(name)

    @Slot()
    def _sync(self) -> None:
        # Commit one edge at a time. A synchronous receiver can replace or stop the source.
        player = self._player
        while not self._closed:
            track = player.current
            active = player.state not in ("stopped", "error", "ended")
            # Use the selected source during opening and buffering, as for screen sharing.
            visual = active and (
                player.presentation is not None
                or (track is not None and track.media_type in ("image", "video"))
            )
            # Live frames and generated compositions drive OBS but have no media shortcuts.
            media = visual and track is not None and not isinstance(track, RenderedStill)
            event = self._transition(media, media and player.timed)
            if event:
                self._publish(event)
                continue
            obs_active = visual and player.projecting
            if obs_active != self._obs_active and not self._frozen:
                self._obs_active = obs_active
                self.obsActiveChanged.emit(obs_active)
            return

    def _transition(self, media: bool, video: bool) -> str | None:
        player = self._player
        if self._epoch != player.epoch or not video:
            self._epoch = player.epoch
            self._paused = False

        if self._video and not video:
            self._video = False
            return "video_ended"
        if self._media != media:
            self._media = media
            return "media_started" if media else "media_ended"
        if video and not self._video:
            self._video = True
            return "video_started"
        if video and player.state in ("paused", "playing"):
            paused = player.state == "paused"
            if paused != self._paused:
                self._paused = paused
                return "media_paused" if paused else "media_resumed"
        return None
