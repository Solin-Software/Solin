from __future__ import annotations

from ..core.media.playback_state import SolinPlaybackState
from ..core.integrations.automation.auto_key_actions import (
    EVENT_MEDIA_ENDED,
    EVENT_MEDIA_PAUSED,
    EVENT_MEDIA_RESUMED,
    EVENT_MEDIA_STARTED,
    EVENT_VIDEO_ENDED,
    EVENT_VIDEO_STARTED,
)


class AutoKeyProjectionController:
    """Dispatches auto-key events from projection media state transitions."""

    def __init__(self, dispatcher, projection_bar) -> None:
        self._dispatcher = dispatcher
        self._projection_bar = projection_bar
        self._visual_active = False
        self._video_active = False
        self._video_paused = False

    def set_visual_active(self, active: bool, *, video: bool = False) -> None:
        """Track what is on screen; ``video`` marks a video with picture."""
        video = active and video
        was_active, was_video = self._visual_active, self._video_active
        self._visual_active, self._video_active = active, video
        if was_video and not video:
            self._dispatcher.dispatch(EVENT_VIDEO_ENDED)
        if active != was_active:
            self._video_paused = False
            self._dispatcher.dispatch(EVENT_MEDIA_STARTED if active else EVENT_MEDIA_ENDED)
        if video and not was_video:
            self._video_paused = False
            self._dispatcher.dispatch(EVENT_VIDEO_STARTED)

    def prepare_video_session(self) -> None:
        self._video_paused = False

    def on_media_state(self, state) -> None:
        if (
            not self._visual_active
            or not self._projection_bar.is_video_mode()
            or self._projection_bar.is_audio_mode()
        ):
            return
        if state == SolinPlaybackState.PAUSED:
            if not self._video_paused:
                self._video_paused = True
                self._dispatcher.dispatch(EVENT_MEDIA_PAUSED)
        elif state == SolinPlaybackState.PLAYING:
            if self._video_paused:
                self._video_paused = False
                self._dispatcher.dispatch(EVENT_MEDIA_RESUMED)
