"""Exercise foreground audio activity using the real libobs media source."""

from __future__ import annotations

from contextlib import ExitStack
from queue import SimpleQueue
import struct
import subprocess
import sys
import time
from uuid import uuid4

import pytest

from solin.core.media.media_extract import MediaExtractResult, MediaExtractService
from solin.core.media.terminal_silence import TerminalSilenceAnalyzer
from solin.core.scenes.ipc_protocol import SceneIpcEnvelope
from solin.core.scenes.libobs_sidecar import LibobsSidecarEngine
from solin.core.scenes.media_control import MediaPlaybackState
from tests._paths import MEDIA_EXTRACT_FIXTURES, REPO_ROOT, checkout_python_env
from tests.fixtures.av_clip import write_av_clip
from tests.fixtures.media_http import serve_clip
from tests.integration.native.test_native_media_startup import _native_media, _wait_for


def _write_activity_clip(path):
    """Keep video advancing through a short pause, a long pause and a quiet tail."""
    write_av_clip(path, duration=9, constant_frequency=400)
    data = bytearray(path.read_bytes())
    offset = data.index(b"movi") + 4
    for frame in range(90):
        for expected in (b"00db", b"01wb"):
            kind = data[offset:offset + 4]
            size = struct.unpack_from("<I", data, offset + 4)[0]
            assert kind == expected
            start = offset + 8
            if kind == b"01wb" and (15 <= frame < 19 or 30 <= frame < 50 or frame >= 65):
                data[start:start + size] = bytes(size)
            offset = start + size + size % 2
    path.write_bytes(data)


def _observe_activity(origin):
    from solin.core.scenes.libobs_media_source import (
        LibobsMediaSource, STATE_ENDED, STATE_PAUSED, STATE_PLAYING,
    )

    with _native_media() as (runtime, _unused, path), ExitStack() as resources:
        _write_activity_clip(path)
        class InconclusiveExtractor(MediaExtractService):
            def extract(self, _request, *, cancel):
                return MediaExtractResult()

        class LocalAnalyzer(TerminalSilenceAnalyzer):
            def submit(self, source, window):
                assert origin != "http", "Remote playback submitted local analysis"
                return super().submit(source, window)

        analyzer = LocalAnalyzer(
            service=InconclusiveExtractor() if origin == "fallback" else None,
        )
        resources.callback(analyzer.close)
        media = LibobsMediaSource(runtime, silence_hold_ms=700, terminal_silence=analyzer)
        resources.callback(media.close)
        requests = []
        location = (
            resources.enter_context(serve_clip(path, accept_ranges=False, requests=requests))
            if origin == "http" else str(path)
        )
        assert media.open(location, monitor_audio_activity=True)
        observations = []
        deadline = time.monotonic() + 18
        while time.monotonic() < deadline:
            media.apply_startup_transport()
            state, position = media.state, media.position_ms
            silent = media.audio_is_silent(state, position)
            observations.append((state, position, silent))
            if state == STATE_ENDED:
                break
            time.sleep(0.025)
        else:
            raise AssertionError(f"Playback did not finish: {observations[-20:]}")

        if origin == "http":
            assert requests, "The player did not request the HTTP fixture"

        def observed(start, end, expected):
            window = [silent for state, position, silent in observations
                      if state == STATE_PLAYING and start <= position < end]
            assert window, (start, end, observations)
            assert all(value is expected for value in window), (start, end, window)

        observed(500, 1400, False)       # initial tone
        observed(1550, 1850, False)      # 400 ms pause does not reach the hold
        observed(4300, 4800, origin != "local")  # sustained quiet in the middle
        observed(5500, 6300, False)      # tone returned
        observed(8000, 8700, True)       # quiet while video still advances
        if origin == "local":
            observed(6800, 7100, True)  # open before a live detector could qualify it
        assert observations[-1][0] == STATE_ENDED
        assert observations[-1][2] is False
        if origin == "local":
            assert media.open(location, monitor_audio_activity=True)
            media.seek(7000)

            def is_silent():
                media.apply_startup_transport()
                return media.audio_is_silent(media.state, media.position_ms)

            assert _wait_for(is_silent)
            media.seek(5500)
            assert not is_silent()
            assert _wait_for(lambda: 5400 <= media.position_ms < 6400)
            media.seek(7000)
            assert _wait_for(is_silent)
            media.pause()
            assert _wait_for(lambda: media.state == STATE_PAUSED)
            assert not is_silent()


def _observe_offset_activity(*, trim):
    path = MEDIA_EXTRACT_FIXTURES / "audio-offset-silence.m4a"
    with _native_media() as (runtime, _unused, _fixture_path):
        runtime.set_source_monitoring = lambda *_: None
        engine = LibobsSidecarEngine(runtime_factory=lambda: runtime)
        events = SimpleQueue()
        engine.set_event_sink(events.put)
        source_id = uuid4().hex
        trim_start = 500 if trim else 0

        def send(kind, **payload):
            response = engine.handle(SceneIpcEnvelope(
                message_type=kind, request_id=uuid4().hex,
                session_id="offset-silence", process_generation="native",
                sequence=0, document_revision=0,
                deadline_monotonic_ms=int(time.monotonic() * 1000) + 4000,
                payload=payload,
            ))
            assert response is not None and response.payload.get("applied", True), response

        try:
            send("hello")
            send(
                "open_media", source_id=source_id, path=str(path), monitor_audio_activity=True,
                trim_start_ms=trim_start, trim_end_ms=521 if trim else 0,
            )
            observations = []
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                event = events.get(timeout=max(0, deadline - time.monotonic()))
                if event.message_type != "media_playback_state" or event.payload["source_id"] != source_id:
                    continue
                state = event.payload
                observations.append((state["state"], state["position_ms"], state["audio_silent"]))
                if state["state"] == MediaPlaybackState.ENDED:
                    break
            else:
                raise AssertionError(observations)
            playing = [(position, silent) for state, position, silent in observations
                       if state == MediaPlaybackState.PLAYING]
            assert any(500 <= position + trim_start < 1600 and not silent
                       for position, silent in playing), observations
            first_silence = next((position for position, silent in playing if silent), None)
            assert first_silence is not None, observations
            assert 1950 <= first_silence + trim_start <= 2550, observations
            end_min, end_max = (2950, 3200) if trim else (3950, 4300)
            assert end_min <= observations[-1][1] <= end_max, observations
        finally:
            engine.shutdown()


@pytest.mark.parametrize("origin", ["local", "http", "fallback", "offset-eof", "offset-trim"])
def test_foreground_audio_activity_during_playback(origin, monkeypatch):
    monkeypatch.setenv("SOLIN_PLAYBACK_SILENCE_HOLD_MS", "700")
    result = subprocess.run(
        [sys.executable, "-B", "-X", "faulthandler", "-m",
         __name__, origin],
        env=checkout_python_env(),
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=30, check=False,
    )
    diagnostics = "\n".join((result.stdout + result.stderr).splitlines()[-80:])
    assert result.returncode == 0, f"{origin} playback exited {result.returncode}:\n{diagnostics}"


if __name__ == "__main__":
    scenario = sys.argv[1]
    if scenario.startswith("offset-"):
        _observe_offset_activity(trim=scenario == "offset-trim")
    else:
        _observe_activity(scenario)
