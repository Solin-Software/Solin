"""Track sustained silence in a single libobs playback source."""

import logging
import os
import threading
import time
from collections.abc import Callable
from math import isnan
from pathlib import Path
from typing import Any

from ..extraction.protocol import SilenceWindow, TerminalSilence
from ..extraction.silence import ANALYSIS_BUDGET_S, SilenceAnalyzer, SilenceJob
from ..remote import is_remote
from .runtime import Runtime
from .source import Source

log = logging.getLogger(__name__)

_SILENCE_HOLD_FLAG = "SOLIN_PLAYBACK_SILENCE_HOLD_MS"
_DEFAULT_SILENCE_HOLD_MS = 700
QUIET_PEAK_DBFS = -60
_AUDIBLE_PEAK_DBFS = -54.0


def playback_silence_hold_ms() -> int:
    """Load the silence hold in milliseconds. Zero disables measurement."""
    value = os.environ.get(_SILENCE_HOLD_FLAG)
    if value is None:
        return _DEFAULT_SILENCE_HOLD_MS
    try:
        duration = int(value)
    except ValueError:
        duration = -1
    if duration >= 0:
        return duration
    log.warning("Invalid %s value %r; using %d ms", _SILENCE_HOLD_FLAG, value, _DEFAULT_SILENCE_HOLD_MS)
    return _DEFAULT_SILENCE_HOLD_MS


class MediaAudioActivity:
    """Combine source peaks with progress of the real playback timeline.

    Advancing video can confirm silence when the file has no audio track or
    the track ends early. A decoder waiting for data cannot confirm silence.
    """

    def __init__(
        self,
        hold_ms: int,
        *,
        monotonic_ns: Callable[[], int] = time.monotonic_ns,
    ) -> None:
        self._hold_ns = hold_ms * 1_000_000
        self._clock = monotonic_ns
        self._lock = threading.Lock()
        self._meter: Any | None = None
        self._audible = False
        self._previous_position_ms: int | None = None
        self._quiet_start_ms = 0
        self._quiet_started_ns = 0
        self._silent = False

    def attach(self, source: Any, create_meter: Callable[[], Any]) -> None:
        meter = self._meter = create_meter()
        meter.add_callback(self._observe_levels)
        meter.attach(source)

    def close(self) -> None:
        meter, self._meter = self._meter, None
        if meter is not None:
            try:
                meter.release()
            except Exception:  # noqa: BLE001 - continue releasing the decoder on native failure
                log.warning("Cannot release foreground audio meter", exc_info=True)

    def _observe_levels(
        self,
        _magnitude: list[float],
        _peak: list[float],
        input_peak: list[float],
    ) -> None:
        # Input peaks isolate the source from the program mix and output volume.
        if not input_peak or any(map(isnan, input_peak)):
            self.observe_peak(float("nan"))
        else:
            self.observe_peak(max(input_peak))

    def observe_peak(self, peak_dbfs: float) -> None:
        """Audio callback. Keep only the last audible peak, with hysteresis."""
        with self._lock:
            threshold = QUIET_PEAK_DBFS if self._audible else _AUDIBLE_PEAK_DBFS
            self._audible = peak_dbfs > threshold or isnan(peak_dbfs)
            if self._audible:
                self._quiet_started_ns = self._clock()
                self._quiet_start_ms = self._previous_position_ms or 0
                self._silent = False

    def reset(self) -> None:
        with self._lock:
            self._reset_locked()

    def _reset_locked(self) -> None:
        self._audible = False
        self._previous_position_ms = None
        self._silent = False

    def sample(self, position_ms: int, *, playing: bool, speed_percent: int) -> bool:
        """Return whether enough silence has passed while the transport advanced."""
        with self._lock:
            previous = self._previous_position_ms
            if not playing or (previous is not None and position_ms < previous):
                self._reset_locked()
                return False

            now = self._clock()
            if previous is None:
                self._quiet_start_ms = position_ms
                self._quiet_started_ns = now
            elif position_ms > previous:
                observed_ns = now - self._quiet_started_ns
                advanced_ms = position_ms - self._quiet_start_ms
                advanced_ns = advanced_ms * 1_000_000 * 100 // speed_percent
                if min(observed_ns, advanced_ns) >= self._hold_ns:
                    self._silent = True
                    self._audible = False
            self._previous_position_ms = position_ms
            return self._silent


class AudioMonitor:
    """Measure one decoder. Keep the live meter warm while local analysis is pending."""

    def __init__(
        self,
        runtime: Runtime,
        source: Source,
        path: str,
        hold_ms: int,
        analyzer: SilenceAnalyzer,
        *,
        live_meter: bool = True,
        monotonic_ns: Callable[[], int] = time.monotonic_ns,
    ):
        self._clock = monotonic_ns
        self._source = source
        self._path = path
        self._analyzer = analyzer
        self._use_terminal = not is_remote(path)
        self._deadline: float | None = None
        self._job: SilenceJob | None = None
        self._result: TerminalSilence | None = None
        self._activity: MediaAudioActivity | None = None
        self.terminal_silent = False
        if not live_meter:
            return
        activity = MediaAudioActivity(hold_ms, monotonic_ns=monotonic_ns)
        try:
            activity.attach(source.native, runtime.ob.VolumeMeter.create)
        except Exception:  # noqa: BLE001 - optional native meter must not prevent playback
            activity.close()
            log.warning("Foreground audio meter unavailable", exc_info=True)
        else:
            self._activity = activity

    @property
    def active(self) -> bool:
        return self._use_terminal or self._activity is not None

    def reset(self) -> None:
        self.terminal_silent = False
        if self._activity:
            self._activity.reset()

    def sample(
        self,
        position: int,
        end_ms: int,
        speed: int,
        *,
        playing: bool,
        start_ms: int = 0,
        to_eof: bool = True,
    ) -> bool:
        # The hall gate must never interpret a live-meter gap as the end of a track.
        self.terminal_silent = False
        live = self._activity is not None and self._activity.sample(
            max(0, position - start_ms), playing=playing, speed_percent=speed
        )
        if self._use_terminal:
            try:
                # The extractor and presentation clock both use source timestamps.
                terminal = self._terminal(position, start_ms, end_ms, to_eof, playing)
                if terminal is not None:
                    self.terminal_silent = terminal
                    return terminal
            except Exception:  # noqa: BLE001 - worker and native clock failures select live measurement
                log.debug("Terminal silence analysis unavailable", exc_info=True)
            self._fallback()
        return live

    def _terminal(self, position: int, start: int, end: int, to_eof: bool, playing: bool) -> bool | None:
        """False while pending. Only an inconclusive result selects the live meter."""
        if self._job and self._job.window.end_ms != end:
            return None
        if self._result is None:
            now = self._clock() / 1_000_000_000
            if self._deadline is None:
                self._deadline = now + ANALYSIS_BUDGET_S
            if self._job is None and end > start and now < self._deadline:
                window = SilenceWindow(start, end, to_eof, QUIET_PEAK_DBFS)
                self._job = self._analyzer.submit(Path(self._path), window, self._deadline)
            if self._job is None or not self._job.future.done():
                return False if now < self._deadline else None
            self._result = self._job.future.result()
            if self._result is None:
                return None
        boundary = self._result.start_us
        if not playing or boundary is None or position < boundary // 1000:
            return False
        return boundary <= self._source.procedures.presentation_us() < end * 1000

    def _fallback(self) -> None:
        self._use_terminal = False
        if self._job:
            self._job.cancel()
            self._job = None

    def close(self) -> None:
        self._fallback()
        if self._activity:
            self._activity.close()
            self._activity = None
