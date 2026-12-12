"""Exercise trimmed replay against the private decoder and its presentation."""

from __future__ import annotations

from queue import SimpleQueue
import subprocess
import sys
from time import monotonic
from uuid import uuid4

import pytest

from solin.core.media.obs_source_render import shutdown as shutdown_readback
from solin.core.scenes.ipc_protocol import SceneIpcEnvelope
from solin.core.scenes.libobs_sidecar import LibobsSidecarEngine
from solin.core.scenes.media_control import MEDIA_PLAYBACK_FAILED, MediaPlaybackState
from tests._paths import MEDIA_EXTRACT_FIXTURES, REPO_ROOT, checkout_python_env
from tests.integration.native.test_native_media_startup import (
    _BLUE_BGRA,
    _RED_BGRA,
    _TARGET_MS,
    _capture_prepared_source,
    _defer_video_preparation,
    _hold_tick,
    _native_media,
    _wait_for,
    _write_segmented_avi,
)


def _exercise_trim_replay(end_trim_ms: int) -> None:
    with _native_media() as (runtime, _unused, path):
        _write_segmented_avi(path, duration_seconds=4)
        engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
        events = SimpleQueue()
        engine.set_event_sink(events.put)

        def send(kind, **payload):
            ack = engine.handle(SceneIpcEnvelope(
                message_type=kind, request_id=uuid4().hex,
                session_id="trim-replay", process_generation="native",
                sequence=0, document_revision=0,
                deadline_monotonic_ms=int((monotonic() + 5) * 1000), payload=payload,
            ))
            assert ack is not None and ack.payload.get("applied", True), ack

        def watch_for(source_id, state):
            deadline = monotonic() + 7
            while monotonic() < deadline:
                event = events.get(timeout=max(0, deadline - monotonic()))
                if (event.message_type == "media_playback_state"
                        and event.payload["source_id"] == source_id
                        and event.payload["state"] == state):
                    return event.payload
            raise AssertionError(f"Playback did not reach {state.name}")

        try:
            send("hello")
            source_id = uuid4().hex
            send(
                "open_media", source_id=source_id, path=str(path), autoplay=False,
                trim_start_ms=_TARGET_MS, trim_end_ms=end_trim_ms,
            )
            media = engine._media_source
            assert _wait_for(lambda: media.source.media_state == MediaPlaybackState.PAUSED)
            assert _wait_for(lambda: media.position_ms == _TARGET_MS)
            initial = _capture_prepared_source(runtime, media)
            assert initial["center_bgra"] == _BLUE_BGRA.hex(), initial

            send("control_media", action="seek", position_ms=500)
            assert _wait_for(lambda: media.position_ms == _TARGET_MS + 500)
            send("control_media", action="play")
            expected_duration = 4000 - end_trim_ms - _TARGET_MS
            native_source = media.source
            for _ in range(2):
                end = watch_for(source_id, MediaPlaybackState.ENDED)
                assert end["duration_ms"] == expected_duration, end
                if end_trim_ms:
                    assert end["position_ms"] == expected_duration, end
                else:
                    assert abs(end["position_ms"] - expected_duration) <= 250, end

                # Both OBS control actions can arrive in the same tick. Observe
                # the native playhead directly, before relative reporting clips it.
                positions = SimpleQueue()
                with _hold_tick(runtime):
                    send("control_media", action="restart")
                    assert media.source is native_source
                    disconnect = runtime.observe_source_video(
                        media.source, lambda *_frame, queue=positions: queue.put(media.position_ms),
                    )
                try:
                    first_position = positions.get(timeout=5)
                    frame = _capture_prepared_source(runtime, media)
                    assert first_position >= _TARGET_MS, first_position
                    assert frame["center_bgra"] == _BLUE_BGRA.hex(), frame
                    assert _TARGET_MS <= frame["position_ms"] < _TARGET_MS + 800, frame
                finally:
                    disconnect()
            watch_for(source_id, MediaPlaybackState.ENDED)

            # Replacing the source drops the previous session's trim.
            next_id = uuid4().hex
            send("open_media", source_id=next_id, path=str(path))
            opening = watch_for(next_id, MediaPlaybackState.PLAYING)
            assert opening["position_ms"] < _TARGET_MS, opening
            assert _wait_for(lambda: engine._media_source.duration_ms == 4000)
            assert _wait_for(lambda: 700 <= engine._media_source.position_ms < 2000)
            send("control_media", action="restart")
            assert _wait_for(lambda: engine._media_source.position_ms < 500)

            bad_trim_id = uuid4().hex
            send("open_media", source_id=bad_trim_id, path=str(path), trim_start_ms=4000)
            assert watch_for(bad_trim_id, MediaPlaybackState.ERROR)["error_code"] == MEDIA_PLAYBACK_FAILED
        finally:
            shutdown_readback()
            engine.shutdown()


def _exercise_last_frame() -> None:
    with _native_media() as (runtime, media, path):
        _write_segmented_avi(path, duration_seconds=4, fps=2)
        # The final frame covers 3.5–4.0 s. Its last 250 ms are playable.
        start_ms = 3750
        assert media.open(str(path), autoplay=False, start_offset_ms=start_ms)
        assert media.wait_for_video_frame(deadline=monotonic() + 5), media.state
        assert _wait_for(lambda: media.source.media_state == MediaPlaybackState.PAUSED)
        assert _wait_for(lambda: media.position_ms == start_ms)
        frame = _capture_prepared_source(runtime, media)
        assert frame["center_bgra"] == _BLUE_BGRA.hex(), frame

        media.play()
        assert _wait_for(lambda: media.state == MediaPlaybackState.ENDED)
        frames = SimpleQueue()
        disconnect = runtime.observe_source_video(media.source, lambda *_: frames.put(media.position_ms))
        try:
            media.restart()
            assert frames.get(timeout=5) >= start_ms
            assert _wait_for(lambda: media.state == MediaPlaybackState.ENDED)
        finally:
            disconnect()


def _exercise_interframe_seek() -> None:
    with _native_media() as (runtime, media, _unused):
        # The fixture has keyframes at 0 and 1.2 s. A seek to 650 ms needs preroll.
        start_ms = 650
        assert media.open(str(MEDIA_EXTRACT_FIXTURES / "video.mp4"), start_offset_ms=start_ms)
        assert media.wait_for_video_frame(deadline=monotonic() + 5), media.state
        clock = runtime.media_presentation_clock(media.source)
        assert clock is not None
        assert _wait_for(lambda: media.position_ms >= 1000)
        clock.begin_time_change()
        media.seek(start_ms)
        presented_us = None

        def has_presentation():
            nonlocal presented_us
            presented_us = clock.read()
            return presented_us is not None

        assert _wait_for(has_presentation)
        assert start_ms * 1000 <= presented_us < 900_000, presented_us


def _exercise_coarse_seek() -> None:
    with _native_media() as (runtime, media, path):
        _write_segmented_avi(path, duration_seconds=6, fps=2)
        # At 1.8 s the red frame that started at 1.5 s still covers the playhead.
        start_ms = 1800
        assert media.open(str(path), autoplay=False, start_offset_ms=start_ms)
        assert _wait_for(lambda: media._video_readiness.ready), media.state
        # Let decoded blue frames queue while the OBS video thread is held.
        # Startup then pauses and seeks back before those frames can be rendered.
        with _hold_tick(runtime):
            assert _wait_for(lambda: media.position_ms >= 3700, timeout=3), media.position_ms
            media.apply_startup_transport()
        assert media.wait_for_video_frame(deadline=monotonic() + 5), media.state
        assert _wait_for(lambda: media.state == MediaPlaybackState.PAUSED)
        assert _wait_for(lambda: media.position_ms == start_ms), media.position_ms
        frame = _capture_prepared_source(runtime, media)
        assert frame["center_bgra"] == _RED_BGRA.hex(), frame

        for position_ms, color in [(2500, _BLUE_BGRA), (start_ms, _RED_BGRA)]:
            expected_color = color.hex()
            media.seek(position_ms)
            assert _wait_for(lambda target=position_ms: media.position_ms == target), media.position_ms
            assert _wait_for(
                lambda expected=expected_color: _capture_prepared_source(runtime, media)["center_bgra"] == expected
            )


def _exercise_seek_after_restart() -> None:
    with _native_media() as (runtime, media, path):
        assert media.open(str(path), start_offset_ms=_TARGET_MS)
        assert media.wait_for_video_frame(deadline=monotonic() + 5), media.state
        assert _wait_for(lambda: media.state == MediaPlaybackState.PLAYING)
        # Vary the requested position across ticks so an earlier seek cannot
        # satisfy the assertion when the decoder coalesces these commands.
        for position_ms in (3000, 4000) * 6:
            with _hold_tick(runtime):
                media.restart(wait_for_presentation=True)
                media.pause()
                media.seek(position_ms)
            assert _wait_for(lambda: media.state == MediaPlaybackState.PAUSED)
            assert _wait_for(lambda target=position_ms: media.position_ms == target), media.position_ms


def _exercise_pause_after_restart() -> None:
    with _native_media() as (runtime, media, path):
        start_ms = 1500
        assert media.open(str(path), start_offset_ms=start_ms)
        assert media.wait_for_video_frame(deadline=monotonic() + 5), media.state
        clock = runtime.media_presentation_clock(media.source)
        assert clock is not None
        assert _wait_for(lambda: media.position_ms >= _TARGET_MS + 200), media.position_ms
        assert _wait_for(lambda: _capture_prepared_source(runtime, media)["center_bgra"] == _BLUE_BGRA.hex())

        with _hold_tick(runtime):
            media.restart(wait_for_presentation=True)
            media.pause()
            assert clock.read() is None

        assert _wait_for(lambda: media.state == MediaPlaybackState.PAUSED)
        assert _wait_for(lambda: clock.read() == start_ms * 1000), (clock.read(), media.position_ms)
        assert media.position_ms == start_ms
        assert _wait_for(lambda: media.video_frame_ready)
        frame = _capture_prepared_source(runtime, media)
        assert frame["center_bgra"] == _RED_BGRA.hex(), frame


def _exercise_startup_pause_after_eof(*, pause_queued: bool) -> None:
    with (
        _native_media() as (runtime, media, path),
        _defer_video_preparation(runtime, media) as allow_video,
    ):
        _write_segmented_avi(path, duration_seconds=4, fps=2)
        if pause_queued:
            allow_video.set()
        assert media.open(str(path), autoplay=False, start_offset_ms=_TARGET_MS)
        assert _wait_for(lambda: media.position_ms >= _TARGET_MS), media.position_ms
        if pause_queued:
            assert _wait_for(lambda: media._video_readiness.ready), media.state
        with _hold_tick(runtime):
            assert media.source.media_state == MediaPlaybackState.PLAYING
            if pause_queued:
                media.apply_startup_transport()
            # Complete playback before the owner thread can deliver Pause and Seek.
            assert _wait_for(lambda: media.source.media_state == MediaPlaybackState.ENDED, timeout=3)
            assert media.state == MediaPlaybackState.PAUSED

        allow_video.set()
        assert media.wait_for_video_frame(deadline=monotonic() + 5), media.state
        assert media.state == MediaPlaybackState.PAUSED
        assert _wait_for(lambda: media.position_ms == _TARGET_MS), media.position_ms
        frame = _capture_prepared_source(runtime, media)
        assert frame["center_bgra"] == _BLUE_BGRA.hex(), frame


def _exercise_seek_to_eof(*, paused: bool, trimmed: bool) -> None:
    with _native_media() as (runtime, media, path):
        _write_segmented_avi(path, duration_seconds=4)
        start_ms = _TARGET_MS if trimmed else 0
        expected_frame = _BLUE_BGRA if trimmed else _RED_BGRA
        assert media.open(str(path), autoplay=not paused, start_offset_ms=start_ms)
        assert media.wait_for_video_frame(deadline=monotonic() + 5), media.state
        if paused:
            assert _wait_for(lambda: media.source.media_state == MediaPlaybackState.PAUSED)
        frame = _capture_prepared_source(runtime, media)
        assert frame["center_bgra"] == expected_frame.hex(), frame
        media.seek(4000)
        assert _wait_for(lambda: media.position_ms == 4000), media.position_ms
        if paused:
            frame = _capture_prepared_source(runtime, media)
            assert frame["center_bgra"] == "00000000", frame
            assert media.state == MediaPlaybackState.PAUSED
            media.seek(start_ms)
            assert _wait_for(lambda: media.position_ms == start_ms), media.position_ms
            assert _wait_for(
                lambda: _capture_prepared_source(runtime, media)["center_bgra"] == expected_frame.hex()
            )
        else:
            assert _wait_for(lambda: media.state == MediaPlaybackState.ENDED), media.state
            assert media.position_ms == 4000
            media.restart()
            assert _wait_for(lambda: media.state == MediaPlaybackState.PLAYING
                             and _TARGET_MS <= media.position_ms < 3000)


@pytest.mark.parametrize("scenario", [
    "file-end", "trim-end", "last-frame", "interframe-seek", "coarse-seek",
    "seek-after-restart", "pause-after-restart", "startup-pause-after-eof", "startup-pause-queued-at-eof",
    "seek-eof-paused", "seek-eof-playing", "seek-eof-untrimmed",
])
def test_native_trim_replays_from_its_start(scenario):
    result = subprocess.run(
        [sys.executable, "-B", "-X", "faulthandler", "-m", __name__, scenario],
        env=checkout_python_env(), cwd=REPO_ROOT,
        capture_output=True, text=True, timeout=35, check=False,
    )
    diagnostics = "\n".join((result.stdout + result.stderr).splitlines()[-80:])
    assert result.returncode == 0, diagnostics


if __name__ == "__main__":
    scenario = sys.argv[1]
    if scenario == "last-frame":
        _exercise_last_frame()
    elif scenario == "interframe-seek":
        _exercise_interframe_seek()
    elif scenario == "coarse-seek":
        _exercise_coarse_seek()
    elif scenario == "seek-after-restart":
        _exercise_seek_after_restart()
    elif scenario == "pause-after-restart":
        _exercise_pause_after_restart()
    elif scenario in ("startup-pause-after-eof", "startup-pause-queued-at-eof"):
        _exercise_startup_pause_after_eof(pause_queued=scenario == "startup-pause-queued-at-eof")
    elif scenario.startswith("seek-eof-"):
        _exercise_seek_to_eof(
            paused=scenario != "seek-eof-playing", trimmed=scenario != "seek-eof-untrimmed",
        )
    else:
        _exercise_trim_replay(1000 if scenario == "trim-end" else 0)
