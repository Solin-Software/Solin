"""The hall-feed leveler with real libobs: a quiet tone is brought up to the target.

A child process boots libobs offscreen, plays a quiet 1 kHz tone (standing in for a
mixer that sends the computer talks too low) through a media source carrying the
leveler, and reports the filters, the gain and the level that came out. Run with
``python -m pytest tests/integration/test_native_hall_leveler.py -q``.
"""

from __future__ import annotations

import importlib.util
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import sys
import time
import wave

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(importlib.util.find_spec("pylibobs") is None, reason="Native libobs required"),
]

_TIMEOUT = 60
_TONE_DB = -40.0


def _tone(path: Path, seconds: int = 30, rate: int = 48000) -> None:
    amplitude = 10 ** (_TONE_DB / 20) * math.sqrt(2)  # RMS at _TONE_DB
    with wave.open(str(path), "wb") as out:
        out.setnchannels(2)
        out.setsampwidth(2)
        out.setframerate(rate)
        frames = bytearray()
        for i in range(rate * seconds):
            value = int(32767 * amplitude * math.sin(2 * math.pi * 1000 * i / rate))
            frames += struct.pack("<hh", value, value)
        out.writeframes(bytes(frames))


def _scenario(directory: Path) -> dict:
    from solin.core.media.obs_runtime import ObsRuntime
    from solin.core.scenes import hall_leveler
    from solin.core.scenes.hall_leveler import HallLeveler, LevelSettings

    hall_leveler.RISE_DB_PER_S = 8.0  # quicker than in a hall, so the test is short
    tone = directory / "tone.wav"
    _tone(tone)
    runtime = ObsRuntime()
    try:
        runtime.ensure_started(width=320, height=180, fps=30)
        source = runtime.ob.Source.create("ffmpeg_source", "hall-test-tone",
                                          {"local_file": str(tone), "looping": True, "is_local_file": True})
        channel = runtime.acquire_channel()
        runtime.set_channel_source(channel, source)
        leveler = HallLeveler(runtime.ob, source, LevelSettings("auto"))
        leveler.start()
        levels: list[float] = []
        meter = runtime.ob.VolumeMeter.create()
        meter.attach(source)
        meter.add_callback(lambda magnitude, _peak, _input: levels.append(magnitude[0]))
        time.sleep(1.0)
        early = hall_leveler.mean_db(levels[-20:])
        deadline = time.monotonic() + 20.0
        settled = 0
        while time.monotonic() < deadline and settled < 10:  # the gain holds steady for 2 s
            before = leveler.controller.gain_db
            time.sleep(0.2)
            settled = settled + 1 if abs(leveler.controller.gain_db - before) < 0.05 else 0
        late = hall_leveler.mean_db(levels[-20:])
        report = {
            "filters": [f.id for f in source.filters()],
            "gain": leveler.controller.gain_db,
            "early_db": early,
            "late_db": late,
        }
        meter.release()
        leveler.stop()
        report["filters_after_stop"] = source.filter_count()
        runtime.set_channel_source(channel, None)
        runtime.release_channel(channel)
        source.release()
        del source
    finally:
        runtime.shutdown()
    return report


def test_a_quiet_hall_feed_is_brought_up_to_the_target(tmp_path):
    from solin.core.scenes.hall_leveler import TARGET_DB

    environment = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[2] / "src"))
    result = subprocess.run([sys.executable, "-B", "-X", "faulthandler", str(Path(__file__).resolve()), str(tmp_path)],
                            capture_output=True, text=True, timeout=_TIMEOUT, check=False, env=environment)
    tail = "\n".join((result.stdout + result.stderr).splitlines()[-60:])
    assert result.returncode == 0, tail
    report = json.loads((tmp_path / "report.json").read_text())
    assert report["filters"] == ["gain_filter", "compressor_filter", "limiter_filter"], report
    assert 18.0 <= report["gain"] < 24.0, report         # -40 dBFS needs about +22 dB, below the cap
    assert report["late_db"] > _TONE_DB + 15, report
    assert abs(report["late_db"] - TARGET_DB) < 3.0, report
    assert report["filters_after_stop"] == 0, report


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
    out = Path(sys.argv[1])
    report = _scenario(out)
    (out / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
