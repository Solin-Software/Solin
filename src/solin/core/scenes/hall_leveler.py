"""Hall-feed leveler for hosted meetings: brings the hall microphones up to the media.

The hall feed (the mixer's USB input) arrives at whatever level the mixer's controls
give the computer, which is set for the room, not for a broadcast; attendees heard
talks far quieter than songs and videos. Media is left as it is (it is the reference),
and only the hall feed goes through, in order:

1. a **gain** stage, which ``automatic`` mode moves slowly so speech reaches
   :data:`TARGET_DB` (``fixed`` mode holds a chosen boost);
2. a **compressor**, which evens out soft and loud speakers within a talk;
3. a **limiter**, so no boost ever clips.

Automatic gain is a closed loop on the leveled output, measured by a libobs volume
meter: it adapts only while someone speaks (the level stands clear of the room's
noise floor), rises slowly and falls faster, and is capped so that a muted mixer is
never turned up into hiss. :class:`LevelController` is that loop, free of libobs.
"""

from __future__ import annotations

import logging
import math
import threading
from dataclasses import dataclass
from typing import Any, cast

log = logging.getLogger(__name__)

TARGET_DB = -18.0          # speech RMS on the leveled output, about where media sits
MIN_GAIN_DB = -6.0
MAX_GAIN_DB = 24.0
START_GAIN_DB = 6.0        # mixers usually send the computer a little low
RISE_DB_PER_S = 1.0        # slow up: a pause never brings a jump
FALL_DB_PER_S = 6.0        # faster down when someone is loud
SPEECH_ABOVE_NOISE_DB = 12.0
SPEECH_FLOOR_DB = -60.0    # below this (before the gain) nothing counts as speech
NOISE_RISE_DB_PER_S = 0.2   # the room gets noisier only slowly (air conditioning, people)
LEVEL_SMOOTHING_S = 2.0
TICK_S = 0.1

# Above the target, so it only touches loud passages and never fights the automatic gain.
COMPRESSOR = {"ratio": 3.0, "threshold": -14.0, "attack_time": 6, "release_time": 120, "output_gain": 0.0}
LIMITER = {"threshold": -2.0, "release_time": 60}

MODES = ("auto", "fixed", "off")


@dataclass(frozen=True, slots=True)
class LevelSettings:
    """``mode``: auto | fixed | off; ``boost_db`` is the fixed gain."""

    mode: str = "auto"
    boost_db: float = 0.0

    @classmethod
    def parse(cls, mode: object, boost_db: object = 0) -> LevelSettings:
        text = str(mode or "auto")
        try:
            boost = float(cast(Any, boost_db) or 0)
        except (TypeError, ValueError):
            boost = 0.0
        return cls(text if text in MODES else "auto", max(MIN_GAIN_DB, min(MAX_GAIN_DB, boost)))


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
        self.speech_db = output_db if self.speech_db is None else self.speech_db + alpha * (output_db - self.speech_db)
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
    """The filters on the hall-feed source, and the automatic-gain loop driving them."""

    def __init__(self, ob: Any, source: Any, settings: LevelSettings) -> None:
        self._ob = ob
        self._source = source
        self.settings = settings
        self._filters: list[Any] = []
        self._gain: Any = None
        self._meter: Any = None
        self._levels: list[float] = []
        self._levels_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.controller = LevelController()
        self.level_db = float("-inf")  # the leveled hall feed, for the console's meter

    @property
    def gain_db(self) -> float:
        if self.settings.mode == "auto":
            return self.controller.gain_db
        return self.settings.boost_db if self.settings.mode == "fixed" else 0.0

    def start(self) -> None:
        if self.settings.mode != "off":
            start_gain = self.settings.boost_db if self.settings.mode == "fixed" else self.controller.gain_db
            self._gain = self._add("gain_filter", "solin-hall-gain", {"db": float(start_gain)})
            self._add("compressor_filter", "solin-hall-compressor", dict(COMPRESSOR))
            self._add("limiter_filter", "solin-hall-limiter", dict(LIMITER))
        self._start_meter()  # in every mode: the console shows the hall's level

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None
        meter, self._meter = self._meter, None
        if meter is not None:
            try:
                meter.release()
            except Exception:  # noqa: BLE001 - libobs boundary during teardown
                log.debug("hall level meter release failed", exc_info=True)
        for flt in reversed(self._filters):
            try:
                self._source.remove_filter(flt)
                flt.release()
            except Exception:  # noqa: BLE001 - libobs boundary during teardown
                log.debug("hall filter release failed", exc_info=True)
        self._filters.clear()
        self._gain = None

    def _add(self, kind: str, name: str, settings: dict[str, Any]) -> Any:
        try:
            flt = self._ob.Filter.create(kind, name, settings)
            self._source.add_filter(flt)
        except Exception:  # noqa: BLE001 - plugin boundary (obs-filters missing)
            log.warning("could not add the %s to the hall feed", kind, exc_info=True)
            return None
        self._filters.append(flt)
        return flt

    def _start_meter(self) -> None:
        try:
            meter = self._ob.VolumeMeter.create()
            meter.attach(self._source)
        except Exception:  # noqa: BLE001 - libobs boundary
            log.warning("no level meter for the hall feed; no automatic gain", exc_info=True)
            return

        def on_level(magnitude: list[float], _peak: list[float], _input_peak: list[float]) -> None:
            # libobs's audio thread: only record the level (the loop updates the filter).
            with self._levels_lock:
                self._levels.append(max(magnitude[0], magnitude[1]))

        meter.add_callback(on_level)
        self._meter = meter
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="solin-hall-leveler", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        applied = self.controller.gain_db
        while not self._stop.wait(TICK_S):
            with self._levels_lock:
                levels, self._levels = self._levels, []
            if not levels:
                continue
            self.level_db = mean_db(levels)
            if self.settings.mode != "auto":
                continue
            gain = self.controller.tick(self.level_db)
            if abs(gain - applied) >= 0.25 and self._gain is not None:
                try:
                    self._gain.update({"db": float(gain)})
                    applied = gain
                except Exception:  # noqa: BLE001 - libobs boundary
                    log.debug("hall gain update failed", exc_info=True)
