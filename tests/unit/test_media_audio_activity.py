from concurrent.futures import Future
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest

from solin.core.media.extraction.protocol import SilenceWindow, TerminalSilence
from solin.core.media.extraction.silence import SilenceJob
from solin.core.media.sidecar.activity import AudioMonitor, MediaAudioActivity, playback_silence_hold_ms


def test_sustained_silence_and_return_of_audio():
    now_ms = 0
    activity = MediaAudioActivity(800, monotonic_ns=lambda: now_ms * 1_000_000)

    def sample(ms: int) -> bool:
        nonlocal now_ms
        now_ms = ms
        return activity.sample(ms, playing=True, speed_percent=100)

    assert not sample(0)
    activity.observe_peak(-20.0)
    activity.observe_peak(float("-inf"))
    assert not sample(799)
    assert sample(800)

    activity.observe_peak(-57.0)  # within the hysteresis band
    assert sample(801)
    activity.observe_peak(-20.0)
    assert not sample(801)  # audio can return between transport position updates
    activity.observe_peak(-57.0)
    assert not sample(1500)  # absorbed as audio on the way down


def test_advancing_video_confirms_silence_but_network_stalls_and_seeks_reset_it():
    now_ms = 0
    activity = MediaAudioActivity(800, monotonic_ns=lambda: now_ms * 1_000_000)

    def sample(wall_ms: int, media_ms: int, *, playing: bool = True) -> bool:
        nonlocal now_ms
        now_ms = wall_ms
        return activity.sample(media_ms, playing=playing, speed_percent=200)

    assert not sample(0, 0)
    assert not sample(900, 300)  # decoder starved, only 150 ms advanced at 2x
    assert not sample(1800, 300, playing=False)
    assert not sample(2000, 300)
    assert not sample(2799, 1898)
    assert sample(2800, 1900)  # advancing video, no audio packets
    activity.reset()  # explicit seek discards the previous quiet interval
    assert not sample(2900, 6000)
    assert sample(3700, 7600)
    assert not sample(3750, 100)  # unexpected rewind also resets the interval


@pytest.mark.parametrize(("value", "hold_ms"), [(None, 700), ("0", 0), ("1200", 1200), ("bad", 700)])
def test_silence_hold_override(monkeypatch, value, hold_ms):
    flag = "SOLIN_PLAYBACK_SILENCE_HOLD_MS"
    if value is None:
        monkeypatch.delenv(flag, raising=False)
    else:
        monkeypatch.setenv(flag, value)
    assert playback_silence_hold_ms() == hold_ms


@pytest.fixture
def monitor():
    now = [1.0]
    source = Mock()
    analyzer = Mock()
    job = SilenceJob(SilenceWindow(0, 5000, True, -60), Future(), Event())
    analyzer.submit.return_value = job
    detector = AudioMonitor(Mock(), source, "test.wav", 700, analyzer, monotonic_ns=lambda: int(now[0] * 1e9))
    try:
        yield detector, source.procedures.presentation_us, job, now, analyzer
    finally:
        detector.close()


def test_terminal_analysis_and_presentation_share_the_absolute_trim_window(monitor):
    detector, clock, _, _, analyzer = monitor
    window = SilenceWindow(1000, 4000, False, -60)
    job = SilenceJob(window, Future(), Event())
    analyzer.submit.return_value = job
    job.future.set_result(TerminalSilence(2_000_000))
    clock.return_value = 2_000_000
    assert detector.sample(2000, 4000, 100, playing=True, start_ms=1000, to_eof=False)
    analyzer.submit.assert_called_once_with(Path("test.wav"), window, 3.0)
    clock.return_value = 4_000_000
    assert not detector.sample(3999, 4000, 100, playing=True, start_ms=1000, to_eof=False)


def test_only_presented_terminal_silence_counts_even_after_a_long_pause(monitor):
    detector, clock, job, now, analyzer = monitor
    assert not detector.sample(0, 5000, 100, playing=True)
    analyzer.submit.assert_called_once_with(Path("test.wav"), job.window, 3.0)
    now[0] += 1
    assert not detector.sample(1000, 5000, 100, playing=True)
    job.future.set_result(TerminalSilence(3_000_500))
    assert not detector.sample(2900, 5000, 100, playing=True)
    clock.return_value = 3_000_499
    assert not detector.sample(3000, 5000, 100, playing=True)
    clock.return_value = 3_000_500
    assert detector.sample(3000, 5000, 100, playing=True)
    assert not detector.sample(3000, 5000, 100, playing=False)
    assert not detector.sample(500, 5000, 100, playing=True)
    clock.return_value = 5_000_000
    assert not detector.sample(5000, 5000, 100, playing=True)


@pytest.mark.parametrize("failure", ["timeout", "missing", "worker", "clock", "duration", "audible_end"])
def test_local_failure_selects_live_meter_but_sound_through_eof_suppresses_it(monitor, failure):
    detector, clock, job, now, analyzer = monitor
    assert not detector.sample(0, 5000, 100, playing=True)
    now[0] += 1
    duration = 5000
    if failure == "timeout":
        now[0] += 1
    elif failure == "worker":
        job.future.set_exception(RuntimeError())
    elif failure == "missing":
        job.future.set_result(None)
    elif failure == "clock":
        job.future.set_result(TerminalSilence(0))
        clock.side_effect = RuntimeError
    elif failure == "duration":
        duration = 5500
    else:
        job.future.set_result(TerminalSilence(None))
    assert detector.sample(1000, duration, 100, playing=True) is (failure != "audible_end")
    if failure == "timeout":
        assert job.cancelled.is_set()
    detector.sample(1500, duration, 100, playing=True)
    analyzer.submit.assert_called_once()


def test_remote_never_submits_analysis_and_failed_meter_cannot_claim_silence():
    runtime, analyzer = Mock(), Mock()
    meter = runtime.ob.VolumeMeter.create.return_value
    meter.attach.side_effect = RuntimeError
    monitor = AudioMonitor(runtime, Mock(), "https://example.invalid/song", 700, analyzer)
    assert not monitor.active
    assert not monitor.sample(900, 1000, 100, playing=True)
    monitor.close()
    analyzer.submit.assert_not_called()
    meter.release.assert_called_once()
