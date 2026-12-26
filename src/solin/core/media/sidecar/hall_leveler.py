"""Speech gain, compression and peak limiting on the hall input alone."""

import math
from contextlib import ExitStack
from threading import Lock
from typing import Any

TARGET_DB = -18.0  # speech RMS on the leveled output, about where media sits
MIN_GAIN_DB = -6.0
MAX_GAIN_DB = 24.0
START_GAIN_DB = 6.0  # mixers usually send the computer a little low
RISE_DB_PER_S = 1.0  # slow up: a pause never brings a jump
FALL_DB_PER_S = 6.0  # faster down when someone is loud
SPEECH_ABOVE_NOISE_DB = 12.0
SPEECH_FLOOR_DB = -60.0  # below this (before the gain) nothing counts as speech
NOISE_RISE_DB_PER_S = 0.2  # the room gets noisier only slowly (air conditioning, people)
LEVEL_SMOOTHING_S = 2.0
TICK_S = 0.1

# Above the target, so it only touches loud passages and never fights the automatic gain.
COMPRESSOR = {"ratio": 3.0, "threshold": -14.0, "attack_time": 6, "release_time": 120, "output_gain": 0.0}
LIMITER = {"threshold": -2.0, "release_time": 60}


class LevelController:
    """Automatic gain: one :meth:`tick` per :data:`TICK_S` with the output's RMS level."""

    def __init__(self, gain_db: float = START_GAIN_DB) -> None:
        self.gain_db = gain_db
        self.noise_floor_db = SPEECH_FLOOR_DB
        self.speech_db: float | None = None

    def tick(self, output_db: float, dt: float = TICK_S) -> float:
        """Take the leveled output's level over the last ``dt`` seconds; return the gain."""

        if not math.isfinite(output_db):
            return self.gain_db  # silence (or nothing yet): hold
        source_db = output_db - self.gain_db  # the level before the gain stage
        if source_db < self.noise_floor_db:
            self.noise_floor_db = source_db
        else:
            self.noise_floor_db = min(source_db, self.noise_floor_db + NOISE_RISE_DB_PER_S * dt)
        speaking = source_db > max(SPEECH_FLOOR_DB, self.noise_floor_db + SPEECH_ABOVE_NOISE_DB)
        if not speaking:
            return self.gain_db  # pauses and room noise never move the gain
        alpha = min(1.0, dt / LEVEL_SMOOTHING_S)
        self.speech_db = (
            output_db if self.speech_db is None else self.speech_db + alpha * (output_db - self.speech_db)
        )
        error = TARGET_DB - self.speech_db
        step = min(error, RISE_DB_PER_S * dt) if error > 0 else max(error, -FALL_DB_PER_S * dt)
        new_gain = max(MIN_GAIN_DB, min(MAX_GAIN_DB, self.gain_db + step))
        # The output follows the gain at once; keep the smoothed level consistent with it.
        self.speech_db += new_gain - self.gain_db
        self.gain_db = new_gain
        return self.gain_db


def mean_db(levels: list[float]) -> float:
    """The power mean of RMS levels in dBFS (``-inf`` for none or all silent)."""

    powers = [10 ** (db / 10) for db in levels if math.isfinite(db)]
    if not powers:
        return float("-inf")
    return 10 * math.log10(sum(powers) / len(levels))


class HallLeveler:
    """The audio callback only collects samples. The publisher worker drives gain."""

    def __init__(self, ob: Any, source: Any, level: str, stack: ExitStack) -> None:
        self._lock = Lock()
        self._levels: list[float] = []
        self._auto: LevelController | None = None
        self.gain_db = 0.0
        self.level_db = float("-inf")
        self._effects = []
        for kind, settings in (
            ("gain", {"db": 0.0}),
            ("compressor", COMPRESSOR),
            ("limiter", LIMITER),
        ):
            effect = ob.Filter.create(kind + "_filter", "solin-hall-" + kind, settings)
            stack.callback(effect.release)
            source.add_filter(effect)
            stack.callback(source.remove_filter, effect)
            self._effects.append(effect)
        self._gain = self._effects[0]
        self.set_level(level)
        meter = ob.VolumeMeter.create()
        stack.callback(meter.release)
        meter.add_callback(self._observe)
        meter.attach(source)

    def set_level(self, level: str) -> None:
        self._auto = LevelController() if level == "auto" else None
        self.gain_db = START_GAIN_DB if self._auto else 0.0 if level == "off" else float(level)
        self._gain.update({"db": self.gain_db})
        for effect in self._effects:
            effect.enabled = level != "off"
        with self._lock:
            self._levels.clear()

    def _observe(self, magnitude: list[float], _peak: list[float], _input: list[float]) -> None:
        with self._lock:
            self._levels.append(max(magnitude[:2], default=float("-inf")))

    def tick(self, muted: bool) -> None:
        with self._lock:
            levels, self._levels = self._levels, []
        self.level_db = mean_db(levels)
        if not muted and self._auto:
            gain = self._auto.tick(self.level_db)
            if abs(gain - self.gain_db) >= 0.25:
                self._gain.update({"db": gain})
                self.gain_db = gain
