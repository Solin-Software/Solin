"""Capture and check audio pacing against elapsed playback time."""

from array import array
import time


def assert_playback_rate(samples, rate):
    elapsed = samples[-1][0] - samples[0][0]
    progress = samples[-1][1] - samples[0][1]
    slope = progress / (elapsed * 1000)
    print(
        "rate observation",
        {"requested": rate, "slope": slope, "positions": [p for _, p in samples]},
        flush=True,
    )
    assert rate / 100 * 0.65 <= slope <= rate / 100 * 1.35, slope
    assert all(b >= a - 100 for (_, a), (_, b) in zip(samples, samples[1:], strict=False)), samples


def measure_audio_progress(measure_progress, blocks, lock, sample_rate, speed, duration):
    with lock:
        blocks.clear()
        started = time.monotonic()
    samples = measure_progress(duration)
    with lock:
        elapsed = time.monotonic() - started
        recorded = list(blocks)
    assert_playback_rate(samples, speed)
    pcm = array("f", b"".join(block[4] for block in recorded))
    # The native producer keeps running while the observer is descheduled.
    # Bound pacing against the same wall-clock window as the captured PCM.
    assert sample_rate * elapsed * 0.7 <= len(pcm) <= sample_rate * elapsed * 1.3, (
        speed, len(pcm), elapsed, duration,
    )
    return recorded, pcm
