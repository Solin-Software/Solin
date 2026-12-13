"""App-side Fork A cutover: MediaController routes local files through the engine."""
from __future__ import annotations

from concurrent.futures import Future
from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4

import pytest

from PySide6.QtCore import QCoreApplication, QObject, Signal
from PySide6.QtGui import QImage, QPixmap

from solin.controllers.auto_key_projection_controller import AutoKeyProjectionController
from solin.controllers.media_engine_route import SceneEngineMediaRoute
from solin.core.integrations.automation.auto_key_actions import (
    EVENT_MEDIA_PAUSED,
    EVENT_MEDIA_RESUMED,
    EVENT_MEDIA_STARTED,
)
from solin.core.media.cache import MediaCacheManager
from solin.core.media.playback import MediaController
from solin.core.media.playback_request import MediaPlaybackRequest, MediaTrim
from solin.core.media.qt_contracts import MediaCloseResult
from solin.core.scenes.engine import SceneEngineAck, SceneEngineStatus
from solin.core.scenes.media_control import (
    MediaControlAction,
    MediaPlaybackNativeState,
    MediaPlaybackState,
)
from solin.core.scenes.process_engine import SceneEngineCommandRejectedError, SceneEngineRequestTimeoutError


def _app():
    return QCoreApplication.instance() or QCoreApplication([])


class _MediaSettings:
    def auto_download_on_play(self) -> bool:
        return False


class _Downloader(QObject):
    progress = Signal(int, int)
    finished = Signal(str)
    error = Signal(str)

    def get_cached_path(self, _url):
        return None

    def start(self, url, persist=True):
        pass

    def cancel(self):
        pass

    def cleanup_temp(self):
        pass


class _FakeRoute:
    def __init__(self) -> None:
        self.calls: list = []

    def open(self, path, **kwargs):
        self.calls.append(("open", path, kwargs))
        return "", Future()

    def play(self):
        self.calls.append(("play",))

    def pause(self):
        self.calls.append(("pause",))

    def stop(self):
        self.calls.append(("stop",))

    def restart(self):
        self.calls.append(("restart",))

    def seek(self, ms):
        self.calls.append(("seek", ms))

    def close(self, _source_id):
        self.calls.append(("close",))
        completion = Future()
        completion.set_result(MediaCloseResult())
        return completion

    def set_properties(self, **kwargs):
        self.calls.append(("props", kwargs))


def _controller(tmp_path):
    _app()
    cache = MediaCacheManager(tmp_path, downloader_factory=lambda _p: _Downloader())
    controller = MediaController(
        _MediaSettings(), cache, downloader_factory=lambda _p: _Downloader()
    )
    played: list[str] = []
    controller._play_source = played.append  # intercept the Qt path
    return controller, played


def _tags(route: _FakeRoute) -> list[str]:
    return [call[0] for call in route.calls]


# ── routing decision ─────────────────────────────────────────────────────────


def test_local_file_routes_to_engine_and_not_qt(tmp_path):
    controller, played = _controller(tmp_path)
    route = _FakeRoute()
    controller.set_engine_media_route(route)

    controller.start_playback(MediaPlaybackRequest("/videos/clip.mp4"))

    assert _tags(route) == ["open"]
    assert route.calls[0][1] == "/videos/clip.mp4"
    assert route.calls[0][2]["is_local_file"] is True
    assert played == []  # the Qt player was not used
    assert controller._engine_route_active is True


def test_remote_url_routes_and_streams(tmp_path):
    controller, played = _controller(tmp_path)
    route = _FakeRoute()
    controller.set_engine_media_route(route)

    controller.start_playback(MediaPlaybackRequest("https://cdn.example/clip.mp4"))

    # Full libobs cutover: an uncached remote URL streams through the sidecar's
    # ffmpeg_source (is_local_file=False), not Qt.
    assert _tags(route) == ["open"]
    assert route.calls[0][1] == "https://cdn.example/clip.mp4"
    assert route.calls[0][2]["is_local_file"] is False
    assert played == []  # the Qt player was not used
    assert controller._engine_route_active is True


def test_without_a_route_emits_engine_unavailable(tmp_path):
    controller, played = _controller(tmp_path)
    errors: list[str] = []
    controller.error_occurred.connect(errors.append)

    controller.start_playback(MediaPlaybackRequest("/videos/clip.mp4"))

    # libobs is the only engine; with no route there is nothing to decode, so the
    # failure is surfaced rather than silently played via Qt.
    assert errors == ["engine_unavailable"]
    assert played == []
    assert controller._engine_route_active is False


class _NotReadyRoute(_FakeRoute):
    def is_ready(self):
        return False


class _ReadyRoute(_FakeRoute):
    def is_ready(self):
        return True


def test_engine_not_ready_emits_engine_unavailable(tmp_path):
    controller, played = _controller(tmp_path)
    route = _NotReadyRoute()
    controller.set_engine_media_route(route)
    errors: list[str] = []
    controller.error_occurred.connect(errors.append)

    controller.start_playback(MediaPlaybackRequest("/videos/clip.mp4"))

    # the sidecar is not ready → surface engine_unavailable, do not open the route
    assert errors == ["engine_unavailable"]
    assert route.calls == []
    assert played == []
    assert controller._engine_route_active is False


def test_engine_ready_routes(tmp_path):
    controller, played = _controller(tmp_path)
    route = _ReadyRoute()
    controller.set_engine_media_route(route)
    controller.start_playback(MediaPlaybackRequest("/videos/clip.mp4"))
    assert _tags(route) == ["open"] and played == []


def test_open_forwards_trim_offsets(tmp_path):
    controller, _played = _controller(tmp_path)
    route = _FakeRoute()
    controller.set_engine_media_route(route)
    # 5000 ms trimmed from the start, 3000 ms from the end (JW 100ns ticks)
    trim = MediaTrim(
        start_trim_ticks=50_000_000, end_trim_ticks=30_000_000,
        base_duration_ticks=600_000_000,
    )
    controller.start_playback(MediaPlaybackRequest("/clip.mp4", trim=trim))

    kwargs = route.calls[0][2]
    assert kwargs["trim_start_ms"] == 5000
    assert kwargs["trim_end_ms"] == 3000
    assert kwargs["volume_percent"] == 100 and kwargs["speed_percent"] == 100


# ── transport delegation ─────────────────────────────────────────────────────


def test_transport_calls_delegate_to_route(tmp_path):
    controller, _played = _controller(tmp_path)
    route = _FakeRoute()
    controller.set_engine_media_route(route)
    controller.start_playback(MediaPlaybackRequest("/clip.mp4"))
    route.calls.clear()

    controller.pause()
    controller.play()
    controller.seek(4200)
    controller.replay()
    controller.set_volume(0.5)
    controller.set_playback_rate(1.5)

    assert _tags(route) == ["pause", "play", "seek", "restart", "props", "props"]
    assert ("seek", 4200) in route.calls
    volume_props = [c for c in route.calls if c[0] == "props"][0][1]
    assert volume_props["volume_percent"] == 50
    speed_props = [c for c in route.calls if c[0] == "props"][1][1]
    assert speed_props["speed_percent"] == 150


def test_stop_closes_route_and_reverts_to_qt(tmp_path):
    controller, played = _controller(tmp_path)
    route = _FakeRoute()
    controller.set_engine_media_route(route)
    controller.start_playback(MediaPlaybackRequest("/clip.mp4"))

    controller.stop()
    assert ("close",) in route.calls
    assert controller._engine_route_active is False

    # a subsequent local file routes again
    route.calls.clear()
    controller.start_playback(MediaPlaybackRequest("/clip2.mp4"))
    assert _tags(route) == ["open"]


def test_toggle_play_pause_uses_engine_state(tmp_path):
    controller, _played = _controller(tmp_path)
    route = _FakeRoute()
    controller.set_engine_media_route(route)
    controller.start_playback(MediaPlaybackRequest("/clip.mp4"))
    route.calls.clear()

    controller.on_engine_media_state(MediaPlaybackNativeState(MediaPlaybackState.PLAYING, 0, 1000))
    controller.toggle_play_pause()
    assert _tags(route) == ["pause"]

    controller.on_engine_media_state(MediaPlaybackNativeState(MediaPlaybackState.PAUSED, 0, 1000))
    controller.toggle_play_pause()
    assert _tags(route) == ["pause", "play"]


# ── state feedback ───────────────────────────────────────────────────────────


def test_engine_state_drives_signals_and_properties(tmp_path):
    controller, _played = _controller(tmp_path)
    route = _FakeRoute()
    controller.set_engine_media_route(route)
    controller.start_playback(MediaPlaybackRequest("/clip.mp4"))

    positions: list[int] = []
    durations: list[int] = []
    ended: list[bool] = []
    controller.position_changed.connect(positions.append)
    controller.duration_changed.connect(durations.append)
    controller.media_ended.connect(lambda: ended.append(True))

    controller.on_engine_media_state(MediaPlaybackNativeState(MediaPlaybackState.PLAYING, 1000, 5000))
    assert controller.is_playing is True and controller.is_paused is False
    assert controller.position == 1000 and controller.duration == 5000
    assert positions[-1] == 1000 and durations == [5000]

    controller.on_engine_media_state(MediaPlaybackNativeState(MediaPlaybackState.PAUSED, 1200, 5000))
    assert controller.is_paused is True
    assert durations == [5000]  # unchanged duration not re-emitted

    controller.on_engine_media_state(MediaPlaybackNativeState(MediaPlaybackState.ENDED, 5000, 5000))
    assert ended == [True]
    controller.on_engine_media_state(MediaPlaybackNativeState(MediaPlaybackState.ENDED, 5000, 5000))
    assert ended == [True]  # media_ended fires once


def test_replay_ignores_queued_end_until_the_decoder_restarts(tmp_path):
    controller, _played = _controller(tmp_path)
    route = _FakeRoute()
    controller.set_engine_media_route(route)
    controller.start_playback(MediaPlaybackRequest("/clip.mp4"))
    controller.media_ended.connect(controller.replay)
    events = []
    automation = AutoKeyProjectionController(
        SimpleNamespace(dispatch=events.append),
        SimpleNamespace(is_video_mode=lambda: True, is_audio_mode=lambda: False),
    )
    automation.set_visual_active(True)
    controller.state_changed.connect(automation.on_media_state)
    playing = MediaPlaybackNativeState(MediaPlaybackState.PLAYING, 0, 2000)
    eof = MediaPlaybackNativeState(MediaPlaybackState.ENDED, 0, 2000)

    for expected_restarts in (1, 2):
        controller.on_engine_media_state(playing)
        controller.on_engine_media_state(eof)
        controller.on_engine_media_state(eof)
        assert _tags(route).count("restart") == expected_restarts
    assert events == [EVENT_MEDIA_STARTED]

    controller.pause()
    controller.on_engine_media_state(MediaPlaybackNativeState(MediaPlaybackState.PAUSED, 0, 2000))
    controller.play()
    controller.on_engine_media_state(playing)
    assert events == [EVENT_MEDIA_STARTED, EVENT_MEDIA_PAUSED, EVENT_MEDIA_RESUMED]


def test_first_duration_observer_sees_the_same_decoders_end_state(tmp_path):
    controller, _played = _controller(tmp_path)
    controller.set_engine_media_route(_FakeRoute())
    controller.start_playback(MediaPlaybackRequest("/clip.mp4"))
    observed = []
    controller.duration_changed.connect(
        lambda duration: observed.append((duration, controller.is_ended))
    )

    controller.on_engine_media_state(MediaPlaybackNativeState(MediaPlaybackState.ENDED, 0, 2000))
    assert observed == [(2000, True)]


def test_engine_state_ignored_when_not_routed(tmp_path):
    controller, _played = _controller(tmp_path)
    ended: list[bool] = []
    controller.media_ended.connect(lambda: ended.append(True))
    # not routed → engine events are ignored
    controller.on_engine_media_state(MediaPlaybackNativeState(MediaPlaybackState.ENDED, 0, 0))
    assert ended == []


def test_engine_failure_does_not_emit_media_ended(tmp_path):
    controller, _played = _controller(tmp_path)
    controller.set_engine_media_route(_FakeRoute())
    controller.start_playback(MediaPlaybackRequest("https://cdn.example/clip.mp4"))
    ended: list[bool] = []
    controller.media_ended.connect(lambda: ended.append(True))

    for state in (MediaPlaybackState.PLAYING, MediaPlaybackState.BUFFERING, MediaPlaybackState.ERROR):
        controller.on_engine_media_state(MediaPlaybackNativeState(state, 1200, 5000))

    assert ended == []
    assert not controller.is_playing


# ── SceneEngineMediaRoute adapter ────────────────────────────────────────────


class _FakeEngine:
    def __init__(self) -> None:
        self.calls: list = []
        self.opens: list[Future] = []
        self.controls: list[Future] = []
        self.audio_activity_updates: list[Future] = []

    def open_media(self, path, **kwargs):
        source_id = uuid4().hex
        self.calls.append(("open_media", path, {**kwargs, "source_id": source_id}))
        pending = Future()
        self.opens.append(pending)
        return source_id, pending

    def control_media(self, action, **kwargs):
        self.calls.append(("control_media", action, kwargs))
        pending = Future()
        self.controls.append(pending)
        return pending

    def set_media_properties(self, **kwargs):
        self.calls.append(("set_media_properties", kwargs))
        return Future()

    def set_media_audio_activity(self, enabled, **kwargs):
        self.calls.append(("set_media_audio_activity", enabled, kwargs))
        pending = Future()
        self.audio_activity_updates.append(pending)
        return pending


@pytest.mark.parametrize(
    ("autoplay", "expected"),
    [
        (True, [MediaControlAction.PAUSE, MediaControlAction.PLAY]),
        (False, [MediaControlAction.PLAY, MediaControlAction.PAUSE]),
    ],
)
def test_toggle_during_buffering_uses_latest_requested_intent_through_engine_route(
    tmp_path, autoplay, expected,
):
    controller, _extractor = _controller_with_extractor(tmp_path)
    engine = _FakeEngine()
    engine.health = SimpleNamespace(status=SceneEngineStatus.READY)
    controller.set_engine_media_route(SceneEngineMediaRoute(engine))
    controller.start_playback(MediaPlaybackRequest("https://cdn.example/clip.mp4", autoplay=autoplay))
    assert engine.calls[0][0] == "open_media"
    source_id = engine.calls[0][2]["source_id"]
    engine.calls.clear()

    controller.on_engine_media_state(
        MediaPlaybackNativeState(
            MediaPlaybackState.BUFFERING, 1200, 5000, source_id=source_id,
        )
    )
    controller.toggle_play_pause()
    # The next toggle can precede a native state acknowledgement.
    controller.toggle_play_pause()

    assert [call[1] for call in engine.calls] == expected


def test_scene_engine_route_translates_to_engine_calls():
    engine = _FakeEngine()
    route = SceneEngineMediaRoute(engine)

    source_id, _ = route.open(
        "/c.mp4", is_local_file=True, autoplay=True, volume_percent=80,
        speed_percent=100, trim_start_ms=0, trim_end_ms=0,
    )
    route.play()
    route.seek(1500)
    route.close(source_id)
    route.set_properties(volume_percent=50, speed_percent=150)

    kinds = [c[0] for c in engine.calls]
    assert kinds == ["open_media", "control_media", "control_media",
                     "control_media", "set_media_properties"]
    assert engine.calls[0][2]["is_local_file"] is True and engine.calls[0][2]["autoplay"] is True
    assert engine.calls[1][1] is MediaControlAction.PLAY
    assert engine.calls[2][1] is MediaControlAction.SEEK
    assert engine.calls[2][2]["position_ms"] == 1500
    assert engine.calls[3][1] is MediaControlAction.CLOSE
    assert engine.calls[3][2]["source_id"] == source_id == engine.calls[0][2]["source_id"]
    assert source_id != engine.calls[0][2]["request_id"]
    assert engine.calls[4][1]["volume_percent"] == 50


def test_audio_activity_demand_survives_engine_start_and_updates_an_open_source():
    engine = _FakeEngine()
    route = SceneEngineMediaRoute(engine)

    route.set_audio_activity_enabled(True)
    assert not engine.calls

    engine.health = SimpleNamespace(status=SceneEngineStatus.READY)
    route.open(
        "/c.mp4", is_local_file=True, autoplay=True, volume_percent=100,
        speed_percent=100, trim_start_ms=0, trim_end_ms=0,
    )
    assert engine.calls[-1][2]["monitor_audio_activity"] is True
    route.set_audio_activity_enabled(False)
    assert engine.calls[-1][:2] == ("set_media_audio_activity", False)


@pytest.mark.parametrize("failure", ["timeout", "expired", "unavailable"])
def test_audio_activity_retries_a_transient_failure_without_reopening(failure):
    app = _app()
    engine = _FakeEngine()
    engine.health = SimpleNamespace(status=SceneEngineStatus.READY)
    route = SceneEngineMediaRoute(engine)
    route.open(
        "/c.mp4", is_local_file=True, autoplay=True, volume_percent=100,
        speed_percent=100, trim_start_ms=0, trim_end_ms=0,
    )

    route.set_audio_activity_enabled(True)
    first = engine.audio_activity_updates[0]
    if failure == "timeout":
        first.set_exception(SceneEngineRequestTimeoutError("timed out"))
    elif failure == "expired":
        first.set_exception(SceneEngineCommandRejectedError("deadline_exceeded"))
    else:
        first.set_result(SceneEngineAck("first", "session", "generation", 0, 0, False, "runtime_unavailable"))
    app.processEvents()

    assert [call[1] for call in engine.calls if call[0] == "set_media_audio_activity"] == [True, True]
    assert len(engine.opens) == 1

    engine.audio_activity_updates[1].set_exception(SceneEngineRequestTimeoutError("timed out again"))
    app.processEvents()
    assert len(engine.audio_activity_updates) == 2

    route.set_audio_activity_enabled(True)
    engine.audio_activity_updates[2].set_result(SceneEngineAck("third", "session", "generation", 0, 0, True))
    app.processEvents()
    route.set_audio_activity_enabled(True)
    assert len(engine.audio_activity_updates) == 3


def test_audio_activity_late_failures_do_not_override_the_latest_confirmation():
    app = _app()
    engine = _FakeEngine()
    engine.health = SimpleNamespace(status=SceneEngineStatus.READY)
    route = SceneEngineMediaRoute(engine)

    route.set_audio_activity_enabled(True)
    route.set_audio_activity_enabled(False)
    route.set_audio_activity_enabled(True)
    engine.audio_activity_updates[2].set_result(SceneEngineAck("third", "session", "generation", 0, 0, True))
    engine.audio_activity_updates[1].set_exception(SceneEngineRequestTimeoutError("timed out"))
    engine.audio_activity_updates[0].set_exception(SceneEngineRequestTimeoutError("timed out"))
    app.processEvents()
    route.set_audio_activity_enabled(True)

    assert [call[1] for call in engine.calls] == [True, False, True]


@pytest.mark.parametrize("stop_before_open", [False, True])
def test_playback_audio_tracks_silence_end_and_replacement_of_the_same_url(
    tmp_path, stop_before_open,
):
    controller, _extractor = _controller_with_extractor(tmp_path)
    engine = _FakeEngine()
    engine.health = SimpleNamespace(status=SceneEngineStatus.READY)
    controller.set_engine_media_route(SceneEngineMediaRoute(engine))
    changes = []
    controller.playback_audio_expected_changed.connect(changes.append)
    request = MediaPlaybackRequest("https://cdn.example/clip.mp4")

    def report(state, *, source_id, audio_silent=False):
        controller.on_engine_media_state(MediaPlaybackNativeState(
            state, 1500, 5000, path=request.source, audio_silent=audio_silent,
            source_id=source_id,
        ))

    controller.start_playback(request)
    first_source_id = engine.calls[-1][2]["source_id"]
    report(MediaPlaybackState.PLAYING, source_id=first_source_id)
    report(MediaPlaybackState.PLAYING, source_id=first_source_id, audio_silent=True)
    assert controller.is_playing
    assert changes == [True, False]

    report(MediaPlaybackState.PLAYING, source_id=first_source_id)
    report(MediaPlaybackState.BUFFERING, source_id=first_source_id)
    assert changes == [True, False, True]

    with controller.replace_playback() if stop_before_open else nullcontext():
        controller.start_playback(request)
    second_source_id = engine.calls[-1][2]["source_id"]
    assert changes == [True, False, True]
    report(MediaPlaybackState.OPENING, source_id=second_source_id)
    assert changes == [True, False, True]
    report(MediaPlaybackState.PLAYING, source_id=second_source_id)
    report(MediaPlaybackState.PLAYING, source_id=first_source_id, audio_silent=True)
    report(MediaPlaybackState.ENDED, source_id=first_source_id)
    assert changes == [True, False, True]
    assert controller.is_playing
    report(MediaPlaybackState.PLAYING, source_id=second_source_id, audio_silent=True)
    report(MediaPlaybackState.PLAYING, source_id=second_source_id)
    report(MediaPlaybackState.ENDED, source_id=second_source_id)
    assert changes == [True, False, True, False, True, False]


@pytest.mark.parametrize("rejected", [False, True])
def test_failed_open_releases_audio_expectation_only_for_the_current_replacement(tmp_path, rejected):
    controller, _extractor = _controller_with_extractor(tmp_path)
    engine = _FakeEngine()
    engine.health = SimpleNamespace(status=SceneEngineStatus.READY)
    controller.set_engine_media_route(SceneEngineMediaRoute(engine))
    request = MediaPlaybackRequest("/videos/clip.mp4")
    changes = []
    controller.playback_audio_expected_changed.connect(changes.append)

    controller.start_playback(request)
    first_source_id = engine.calls[-1][2]["source_id"]
    controller.on_engine_media_state(MediaPlaybackNativeState(
        MediaPlaybackState.PLAYING, 1000, 5000, source_id=first_source_id,
    ))
    with controller.replace_playback():
        controller.start_playback(request)
    controller.start_playback(request)

    engine.opens[1].set_exception(TimeoutError())
    QCoreApplication.processEvents()
    assert changes == [True]
    if rejected:
        request_id = engine.calls[-1][2]["request_id"]
        engine.opens[2].set_result(SceneEngineAck(
            request_id, "session", "process", 0, 0, False, "runtime_unavailable",
        ))
    else:
        engine.opens[2].set_exception(TimeoutError())
    QCoreApplication.processEvents()
    assert changes == [True, False]


def test_foreground_open_binds_the_current_visual_presentation():
    engine = _FakeEngine()
    epoch = 4
    route = SceneEngineMediaRoute(engine, presentation_id=lambda: epoch)
    for expected in (4, 5):
        epoch = expected
        route.open("/c.mp4", is_local_file=True, autoplay=False, volume_percent=80,
                   speed_percent=100, trim_start_ms=0, trim_end_ms=0)
        assert engine.calls[-1][2]["content_media_epoch"] == expected


# ── routed metadata / cover-art ───────────────────────────────────────────────


class _FakeExtractor(QObject):
    metadata_ready = Signal(int, str, object)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.requests: list = []
        self.cancels = 0

    def request(self, session_id: int, path: str, *, source_released=None) -> None:
        self.requests.append((session_id, path))
        if source_released is not None:
            source_released()

    def cancel(self) -> None:
        self.cancels += 1


def _controller_with_extractor(tmp_path):
    _app()
    cache = MediaCacheManager(tmp_path, downloader_factory=lambda _p: _Downloader())
    holder: dict = {}

    def factory(parent):
        holder["ex"] = _FakeExtractor(parent)
        return holder["ex"]

    controller = MediaController(
        _MediaSettings(), cache, downloader_factory=lambda _p: _Downloader(),
        metadata_extractor_factory=factory,
    )
    controller._play_source = lambda *_a, **_k: None  # intercept the Qt path
    return controller, holder["ex"]


def _pixmap() -> QPixmap:
    img = QImage(4, 4, QImage.Format.Format_RGB32)
    img.fill(0xFF3366CC)
    return QPixmap.fromImage(img)


def test_routed_playback_requests_metadata(tmp_path):
    controller, extractor = _controller_with_extractor(tmp_path)
    controller.set_engine_media_route(_FakeRoute())
    controller.start_playback(MediaPlaybackRequest("/videos/clip.mp4"))
    assert extractor.requests == [(controller.session_id, "/videos/clip.mp4")]


def test_metadata_ready_emits_title_and_cover(tmp_path):
    controller, extractor = _controller_with_extractor(tmp_path)
    controller.set_engine_media_route(_FakeRoute())
    controller.start_playback(MediaPlaybackRequest("/a.mp3"))

    titles: list[str] = []
    covers: list = []
    controller.title_from_metadata.connect(titles.append)
    controller.cover_art_changed.connect(covers.append)

    px = _pixmap()
    extractor.metadata_ready.emit(controller.session_id, "My Song", px)

    assert titles == ["My Song"]
    assert covers == [px]
    assert controller._session.cover_emitted is True


def test_metadata_ready_without_cover_emits_none(tmp_path):
    controller, extractor = _controller_with_extractor(tmp_path)
    controller.set_engine_media_route(_FakeRoute())
    controller.start_playback(MediaPlaybackRequest("/a.mp4"))

    titles: list[str] = []
    covers: list = []
    controller.title_from_metadata.connect(titles.append)
    controller.cover_art_changed.connect(covers.append)

    extractor.metadata_ready.emit(controller.session_id, "", None)

    assert titles == []          # empty title is not emitted
    assert covers == [None]
    assert controller._session.cover_emitted is False


def test_stale_session_metadata_is_dropped(tmp_path):
    controller, extractor = _controller_with_extractor(tmp_path)
    controller.set_engine_media_route(_FakeRoute())
    controller.start_playback(MediaPlaybackRequest("/a.mp3"))

    titles: list[str] = []
    covers: list = []
    controller.title_from_metadata.connect(titles.append)
    controller.cover_art_changed.connect(covers.append)

    # a result tagged with a superseded session id must not fire
    extractor.metadata_ready.emit(controller.session_id - 1, "Old", _pixmap())
    assert titles == [] and covers == []


def test_non_routed_playback_does_not_request_metadata(tmp_path):
    # With no engine route configured, playback falls back to Qt, which reads its
    # own tags — so the routed-metadata extractor is not invoked.
    controller, extractor = _controller_with_extractor(tmp_path)
    controller.start_playback(MediaPlaybackRequest("https://cdn.example/clip.mp4"))
    assert extractor.requests == []


def test_stop_cancels_metadata_extraction(tmp_path):
    controller, extractor = _controller_with_extractor(tmp_path)
    controller.set_engine_media_route(_FakeRoute())
    controller.start_playback(MediaPlaybackRequest("/a.mp3"))
    controller.stop()
    assert extractor.cancels >= 1
    # a late result after stop is dropped (route no longer active)
    titles: list[str] = []
    controller.title_from_metadata.connect(titles.append)
    extractor.metadata_ready.emit(controller.session_id, "Late", None)
    assert titles == []


@pytest.mark.parametrize("fail_open", [False, True])
def test_playback_keeps_old_source_leased_until_native_retirement(tmp_path, fail_open):
    controller, _extractor = _controller_with_extractor(tmp_path)
    engine = _FakeEngine()
    engine.health = SimpleNamespace(status=SceneEngineStatus.READY)
    controller.set_engine_media_route(SceneEngineMediaRoute(engine))
    active = set()

    def take_lease():
        token = object()
        active.add(token)
        return lambda: active.remove(token)

    controller.start_playback(MediaPlaybackRequest("first.mp4"), source_lease=take_lease)
    _, _, options = engine.calls[0]
    release_first = options["source_released"]
    assert len(active) == 1  # the metadata reader finished independently

    if fail_open:
        engine.opens[0].set_exception(OSError("native open failed"))
        QCoreApplication.processEvents()
        assert engine.calls[-1][:2] == ("control_media", MediaControlAction.CLOSE)
        assert len(active) == 1  # a failed acknowledgement alone proves nothing

    with controller.replace_playback():
        controller.start_playback(MediaPlaybackRequest("second.mp4"), source_lease=take_lease)
    _, _, options = next(call for call in engine.calls if call[:2] == ("open_media", "second.mp4"))
    assert len(active) == 2
    release_first()
    assert len(active) == 1
    controller.stop()
    assert len(active) == 1
    options["source_released"]()
    assert not active


@pytest.mark.parametrize("leased", [False, True])
@pytest.mark.parametrize("error_code, stop_on_error", [
    ("", False),
    ("media_open_failed", False),
    ("media_playback_failed", False),
    ("media_playback_failed", True),
])
def test_terminal_error_closes_the_route_once(tmp_path, leased, error_code, stop_on_error):
    controller, _extractor = _controller_with_extractor(tmp_path)
    route = _FakeRoute()
    controller.set_engine_media_route(route)
    errors = []

    def on_error(code):
        errors.append(code)
        if stop_on_error:
            controller.stop()  # The foreground projection stops in its error listener.

    controller.error_occurred.connect(on_error)
    controller.start_playback(
        MediaPlaybackRequest("clip.mp4"),
        source_lease=(lambda: lambda: None) if leased else None,
    )
    controller.on_engine_media_state(MediaPlaybackNativeState(
        MediaPlaybackState.ERROR, 0, 0, "clip.mp4",
        error_code=error_code,
    ))
    controller.on_engine_media_state(MediaPlaybackNativeState(
        MediaPlaybackState.ERROR, 0, 0, "clip.mp4",
        error_code=error_code,
    ))
    assert errors == ([error_code] if error_code else [])
    assert _tags(route).count("close") == int(leased or stop_on_error)

    controller.stop()
    assert _tags(route).count("close") == 1

    controller.start_playback(MediaPlaybackRequest("next.mp4"))
    controller.stop()
    assert _tags(route).count("close") == 2


@pytest.mark.parametrize("failure", ["rejected", "timeout", "dispatch"])
@pytest.mark.parametrize("replace", [False, True])
def test_close_retry_keeps_the_original_source_target(tmp_path, failure, replace):
    controller, _extractor = _controller_with_extractor(tmp_path)

    class Engine(_FakeEngine):
        health = SimpleNamespace(status=SceneEngineStatus.READY)

        def control_media(self, action, **kwargs):
            pending = super().control_media(action, **kwargs)
            if len(self.controls) == 1 and failure == "dispatch":
                raise OSError("dispatch failed")
            return pending

    engine = Engine()
    controller.set_engine_media_route(SceneEngineMediaRoute(engine))
    controller.error_occurred.connect(lambda _code: controller.stop())
    controller.start_playback(MediaPlaybackRequest("first.mp4"), source_lease=lambda: lambda: None)
    first = engine.calls[0][2]["source_id"]
    controller.on_engine_media_state(MediaPlaybackNativeState(
        MediaPlaybackState.ERROR, 0, 0, "first.mp4", error_code="decode_failed",
        source_id=first,
    ))
    controller.stop()
    assert len(engine.controls) == 1
    if replace:
        controller.start_playback(MediaPlaybackRequest("replacement.mp4"))
    if failure == "timeout":
        engine.controls[0].set_exception(SceneEngineRequestTimeoutError("native CLOSE timed out"))
    elif failure == "rejected":
        request_id = engine.calls[1][2]["request_id"]
        engine.controls[0].set_result(SceneEngineAck(
            request_id, "session", "process", 0, 0, False, "media_close_failed",
        ))
    QCoreApplication.processEvents()

    closes = [call[2] for call in engine.calls if call[:2] == ("control_media", MediaControlAction.CLOSE)]
    assert len(closes) == 2
    assert [close["source_id"] for close in closes] == [first, first]
    assert closes[0]["request_id"] != closes[1]["request_id"]
    engine.controls[1].set_result(SceneEngineAck(
        closes[1]["request_id"], "session", "process", 0, 0, True,
    ))
    QCoreApplication.processEvents()
    if replace:
        assert controller.current_url == "replacement.mp4"
    else:
        controller.stop()
        assert len(engine.controls) == 2


@pytest.mark.parametrize("error_code, attempts", [("media_close_failed", 2), ("runtime_unavailable", 1)])
def test_close_failure_is_bounded_and_another_stop_can_retry(tmp_path, caplog, error_code, attempts):
    controller, _extractor = _controller_with_extractor(tmp_path)
    engine = _FakeEngine()
    engine.health = SimpleNamespace(status=SceneEngineStatus.READY)
    controller.set_engine_media_route(SceneEngineMediaRoute(engine))
    controller.start_playback(MediaPlaybackRequest("clip.mp4"))
    source_id = engine.calls[0][2]["source_id"]

    controller.stop()
    for index in range(attempts):
        request_id = engine.calls[-1][2]["request_id"]
        engine.controls[index].set_result(SceneEngineAck(
            request_id, "session", "process", 0, 0, False, error_code,
        ))
        QCoreApplication.processEvents()

    assert len(engine.controls) == attempts
    assert error_code in caplog.text
    controller.stop()
    assert len(engine.controls) == attempts + 1
    assert engine.calls[-1][2]["source_id"] == source_id


@pytest.mark.parametrize("opened", [False, True])
def test_replacement_clears_old_close_ownership_only_after_applied_open(tmp_path, opened):
    controller, _extractor = _controller_with_extractor(tmp_path)
    engine = _FakeEngine()
    engine.health = SimpleNamespace(status=SceneEngineStatus.READY)
    controller.set_engine_media_route(SceneEngineMediaRoute(engine))
    controller.start_playback(MediaPlaybackRequest("first.mp4"))
    first = engine.calls[-1][2]["source_id"]
    controller.stop()
    for index in range(2):
        engine.controls[index].set_result(SceneEngineAck(
            engine.calls[-1][2]["request_id"], "session", "process", 0, 0, False, "media_close_failed",
        ))
        QCoreApplication.processEvents()
    controller.start_playback(MediaPlaybackRequest("next.mp4"))
    replacement = engine.calls[-1][2]["source_id"]
    engine.opens[-1].set_result(SceneEngineAck(
        engine.calls[-1][2]["request_id"], "session", "process", 0, 0, opened,
        "" if opened else "media_open_failed",
    ))
    QCoreApplication.processEvents()
    before_stop = len(engine.calls)

    controller.stop()

    targets = [kwargs["source_id"] for _, _, kwargs in engine.calls[before_stop:]]
    assert targets == ([replacement] if opened else [first, replacement])
