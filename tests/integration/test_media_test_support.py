"""Integration checks for media fixtures and diagnostic probes."""

from array import array
from pprint import pformat
import socket
import struct
from threading import Lock
from types import SimpleNamespace

import pytest

from solin.core.scenes.content_frame_channel import SharedFrameChannelWriter, _SEQ_OFFSET
from tests.fixtures import playback_measurement
from tests.fixtures.av_clip import write_monitoring_av_clip
from tests.fixtures.frame_probe import BgraEgress, PixelWaitProbe
from tests.fixtures.media_http import serve_media_payload


def test_monitoring_av_fixture_can_be_generated_without_an_audio_device(tmp_path):
    path = tmp_path / "tone.avi"
    write_monitoring_av_clip(path)
    with path.open("rb") as fixture:
        header = fixture.read(12)
    assert header[:4] == b"RIFF" and header[8:] == b"AVI "


@pytest.mark.parametrize("observer_delay", [0, 0.35])
@pytest.mark.parametrize("audio_pacing", [0.5, 1, 2])
def test_audio_measurement_uses_elapsed_capture_window(monkeypatch, observer_delay, audio_pacing):
    now = 10.0
    blocks = []
    sample_rate = 48000

    def measure(duration):
        nonlocal now
        elapsed = duration + observer_delay
        frames = round(sample_rate * elapsed * audio_pacing)
        blocks.append((now, 0, frames, False, array("f", [0.25] * frames).tobytes()))
        samples = [(now, 0), (now + duration, round(duration * 1000))]
        now += elapsed
        return samples

    monkeypatch.setattr(playback_measurement, "time", SimpleNamespace(monotonic=lambda: now))
    if audio_pacing == 1:
        playback_measurement.measure_audio_progress(measure, blocks, Lock(), sample_rate, 100, 0.7)
    else:
        with pytest.raises(AssertionError):
            playback_measurement.measure_audio_progress(measure, blocks, Lock(), sample_rate, 100, 0.7)


def test_pixel_wait_probe_distinguishes_idle_writer_odd_sequence_and_read_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    egress = BgraEgress(16, 16, channel_id="pixel-wait-probe")
    try:
        writer = SharedFrameChannelWriter(
            16, 16, name=egress.descriptor.handle_token, create=False,
        )
        try:
            probe = PixelWaitProbe()
            assert probe.read_latest(egress) is None
            payload = bytes((0xE0, 0x40, 0x20, 0xFF)) * (16 * 16)
            for _ in range(12):
                writer.write(payload)
                assert probe.read_latest(egress) is not None
                assert probe.read_latest(egress) is None
            assert writer._buf is not None
            struct.pack_into("<Q", writer._buf, _SEQ_OFFSET, 25)
            assert probe.read_latest(egress) is None

            def timed_out():
                raise TimeoutError("Injected IPC read timeout")

            with monkeypatch.context() as patch:
                patch.setattr(egress._reader, "read_latest", timed_out)
                assert probe.read_latest(egress) is None

            observation = probe.observation()
            assert probe.read_attempts == 27
            assert probe.read_timeouts == 1
            assert probe.frames == 12
            assert observation["empty_reads"] == {
                "not_published": 1, "already_delivered": 12, "observed_odd_sequence": 1,
            }
            assert len(probe.channel_samples) == 8
            assert probe.channel_samples[-1] == (25, 25, 24)
            assert probe.last_frame is not None
            assert probe.last_frame.sequence == 24
            assert probe.last_frame.pixels == payload
            message = pformat(observation, width=120)
            assert "(25, 25, 24)" in message
            assert "observed_odd_sequence" in message
            assert "..." not in message
        finally:
            writer.close()
    finally:
        egress.close()


def test_http_fixture_does_not_discover_network_hostnames(monkeypatch):
    def forbidden_discovery(*_args):
        raise AssertionError("Media HTTP fixtures must not discover local network hosts")

    monkeypatch.setattr(socket, "getfqdn", forbidden_discovery)
    monkeypatch.setattr(socket, "gethostname", forbidden_discovery)
    with serve_media_payload(b"test") as (url, _totals, _requested):
        assert url.startswith("http://127.0.0.1:")
