from solin.controllers.auto_key_projection_controller import AutoKeyProjectionController
from solin.core.media.playback_state import SolinPlaybackState
from solin.core.integrations.automation.auto_key_actions import (
    EVENT_MEDIA_ENDED,
    EVENT_MEDIA_PAUSED,
    EVENT_MEDIA_RESUMED,
    EVENT_MEDIA_STARTED,
    EVENT_VIDEO_ENDED,
    EVENT_VIDEO_STARTED,
)


class _DispatcherStub:
    def __init__(self):
        self.events = []

    def dispatch(self, event):
        self.events.append(event)


class _ProjectionBarStub:
    def __init__(self, video=True, audio=False):
        self.video = video
        self.audio = audio

    def is_video_mode(self):
        return self.video

    def is_audio_mode(self):
        return self.audio


def test_visual_active_dispatches_start_and_end_once_per_edge():
    dispatcher = _DispatcherStub()
    controller = AutoKeyProjectionController(dispatcher, _ProjectionBarStub())

    controller.set_visual_active(True)
    controller.set_visual_active(True)
    controller.set_visual_active(False)
    controller.set_visual_active(False)

    assert dispatcher.events == [EVENT_MEDIA_STARTED, EVENT_MEDIA_ENDED]


def test_media_state_dispatches_pause_and_resume_for_active_visual_video():
    dispatcher = _DispatcherStub()
    controller = AutoKeyProjectionController(dispatcher, _ProjectionBarStub())
    controller.set_visual_active(True)

    controller.on_media_state(SolinPlaybackState.PAUSED)
    controller.on_media_state(SolinPlaybackState.PAUSED)
    controller.on_media_state(SolinPlaybackState.PLAYING)
    controller.on_media_state(SolinPlaybackState.PLAYING)

    assert dispatcher.events == [
        EVENT_MEDIA_STARTED,
        EVENT_MEDIA_PAUSED,
        EVENT_MEDIA_RESUMED,
    ]


def test_media_state_ignores_audio_or_inactive_projection():
    dispatcher = _DispatcherStub()
    controller = AutoKeyProjectionController(dispatcher, _ProjectionBarStub(audio=True))
    controller.set_visual_active(True)

    controller.on_media_state(SolinPlaybackState.PAUSED)

    assert dispatcher.events == [EVENT_MEDIA_STARTED]


def test_video_events_follow_videos_but_not_pictures():
    dispatcher = _DispatcherStub()
    controller = AutoKeyProjectionController(dispatcher, _ProjectionBarStub())

    controller.set_visual_active(True)               # a picture
    controller.set_visual_active(True, video=True)   # straight to a video
    controller.set_visual_active(True, video=True)   # the next video
    controller.set_visual_active(True)               # back to a picture
    controller.set_visual_active(True, video=True)
    controller.set_visual_active(False)              # nothing shown

    assert dispatcher.events == [
        EVENT_MEDIA_STARTED,
        EVENT_VIDEO_STARTED,
        EVENT_VIDEO_ENDED,
        EVENT_VIDEO_STARTED,
        EVENT_VIDEO_ENDED,
        EVENT_MEDIA_ENDED,
    ]


def test_a_video_from_idle_starts_media_then_video():
    dispatcher = _DispatcherStub()
    controller = AutoKeyProjectionController(dispatcher, _ProjectionBarStub())

    controller.set_visual_active(True, video=True)
    controller.set_visual_active(False, video=True)  # inactive is never a video

    assert dispatcher.events == [
        EVENT_MEDIA_STARTED, EVENT_VIDEO_STARTED, EVENT_VIDEO_ENDED, EVENT_MEDIA_ENDED,
    ]
