"""One serial, audio-only monitor lane. No scene, presentation epoch or graphics callbacks."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from math import isfinite
from threading import Condition, Thread
from time import monotonic

from ..extraction.silence import SilenceAnalyzer
from .activity import AudioMonitor, playback_silence_hold_ms
from .meeting_mix import MediaLane
from .runtime import Runtime
from .source import Source, State, playback_path

_DUCK_SECONDS = 0.2
_FADE_STEP = 0.02
_SAMPLE_INTERVAL = 0.1
_STALL_SECONDS = 15


@dataclass(frozen=True, slots=True)
class BackgroundReply:
    serial: int
    state: str


@dataclass(frozen=True, slots=True)
class _Ramp:
    start: float
    end: float
    initial: float
    target: float

    def value(self, now: float) -> float:
        if now >= self.end:
            return self.target
        progress = max(0.0, (now - self.start) / (self.end - self.start))
        return self.initial + (self.target - self.initial) * progress


class _Gain:
    """Keep ducking independent of operator volume. A stop can only reduce gain."""

    def __init__(self, volume: float, muted: bool):
        if type(muted) is not bool:
            raise ValueError("Invalid background mute")
        self.duck = _Ramp(0, 0, 0, float(not muted))
        self.stop: _Ramp | None = None
        self.set_volume(volume)

    def set_volume(self, value: float) -> None:
        if type(value) not in (float, int) or not 0 <= value <= 1:
            raise ValueError("Invalid background volume")
        if not self.stop:
            self.volume = value

    def mute(self, muted: bool, now: float) -> None:
        if type(muted) is not bool:
            raise ValueError("Invalid background mute")
        if self.duck.target == float(not muted) or (self.stop and not muted):
            return
        self.duck = _Ramp(now, now + _DUCK_SECONDS, self.duck.value(now), float(not muted))

    def fade(self, start: float, duration_ms: int) -> None:
        if type(start) not in (float, int) or not isfinite(start):
            raise ValueError("Invalid fade start")
        if type(duration_ms) is not int or not 0 <= duration_ms <= 30000:
            raise ValueError("Invalid fade duration")
        end = start + duration_ms / 1000
        if self.stop and self.stop.end <= end:
            return
        if self.duck.target == 1:
            # Freeze an unfinished restoration, even if the foreground has just closed.
            self.duck = _Ramp(0, 0, 0, self.duck.value(start))
        self.stop = _Ramp(start, end, self.stop.value(start) if self.stop else 1, 0)

    def value(self, now: float) -> float:
        return self.volume * self.duck.value(now) * (self.stop.value(now) if self.stop else 1)

    def expired(self, now: float) -> bool:
        return self.stop is not None and now >= self.stop.end

    def interval(self, now: float) -> float:
        if self.stop:
            return min(_FADE_STEP, max(0, self.stop.end - now))
        if now < self.duck.end:
            return min(_FADE_STEP, self.duck.end - now)
        return _SAMPLE_INTERVAL


class _Decoder:
    """All native access, including disposal and sampling, belongs to the audio worker."""

    def __init__(
        self, runtime: Runtime, deliver: Callable[[BackgroundReply], None], meeting: MediaLane | None = None
    ):
        self._meeting = meeting
        self._hold_ms = playback_silence_hold_ms()
        self._monitor: AudioMonitor | None = None
        self._analyzer: SilenceAnalyzer | None = None
        self._path = ""
        self._runtime = runtime
        self._deliver = deliver
        self._serial = -1
        self._source: Source | None = None
        self._gain = _Gain(0, False)
        self._playing = False
        self._position = 0
        self._deadline = 0.0
        self._applied = 0.0

    def finish(self, state: str) -> None:
        serial, self._serial = self._serial, -1
        source, self._source = self._source, None
        if self._meeting:
            self._meeting.report(None, False)
        if self._monitor:
            self._monitor.close()
            self._monitor = None
        if source:
            try:
                source.close()
            except Exception:
                logging.exception("Cannot retire background audio")
                state = "error"
        if serial >= 0:
            reply = BackgroundReply(serial, state)
            if self._analyzer:
                # A cancelled helper may still hold the cache lease.
                self._analyzer.retire(lambda: self._deliver(reply))
            else:
                self._deliver(reply)

    def close(self) -> None:
        self.finish("stopped")
        if self._analyzer:
            self._analyzer.close()

    def step(self, message: dict | None) -> float | None:
        try:
            if message:
                self._apply(message)
            if self._source:
                if message and message["type"] == "background_open":
                    return 0.0
                return self._sample()
        except Exception:
            logging.exception("Background audio failed")
            self.finish("error")
        return None

    def _apply(self, message: dict) -> None:
        opening = message["type"] == "background_open"
        if opening:
            self.finish("stopped")
            self._serial = message["serial"]
            self._gain = _Gain(message["volume"], message["muted"])
        elif self._serial != message["serial"]:
            return
        else:
            if "volume" in message:
                self._gain.set_volume(message["volume"])
            if "muted" in message:
                self._gain.mute(message["muted"], monotonic())
        if "fadeMs" in message:
            self._gain.fade(message["fadeStart"], message["fadeMs"])
        if self._gain.expired(monotonic()):
            self.finish("stopped")
        elif opening:
            self._path = path = playback_path(message["path"])
            self._position = 0
            self._playing = False
            self._deadline = monotonic() + _STALL_SECONDS
            # Do not enable monitoring gain until we have checked late commands and deadlines.
            self._applied = 0.0
            self._source = Source(self._runtime, path, 0.0, 100, audio_only=True)

    def _sample(self) -> float | None:
        assert self._source
        now = monotonic()
        if self._gain.expired(now):
            self.finish("stopped")
            return None
        native = self._source.native
        volume = self._gain.value(now)
        if volume != self._applied:
            native.volume = volume
            self._applied = volume
        state = State(native.media_state)
        if state in (State.ERROR, State.ENDED):
            self.finish("ended" if state == State.ENDED else "error")
            return None
        position = native.media_time
        if state == State.PLAYING and position > self._position:
            self._position = position
            self._deadline = now + _STALL_SECONDS
            if not self._playing:
                self._playing = True
                self._deliver(BackgroundReply(self._serial, "playing"))
        elif now >= self._deadline:
            self.finish("error")
            return None
        if self._meeting:
            if self._meeting.analyze and self._hold_ms:
                if not self._monitor:
                    if not self._analyzer:
                        self._analyzer = SilenceAnalyzer()
                    self._monitor = AudioMonitor(
                        self._runtime,
                        self._source,
                        self._path,
                        self._hold_ms,
                        self._analyzer,
                        live_meter=False,
                    )
                self._monitor.sample(position, native.media_duration, 100, playing=state == State.PLAYING)
            elif self._monitor:
                self._monitor.close()
                self._monitor = None
            audible = (
                volume > 0
                and state in (State.PLAYING, State.OPENING, State.BUFFERING)
                and not (self._monitor and self._monitor.terminal_silent)
            )
            self._meeting.report(native, audible)
        return self._gain.interval(now)


class BackgroundAudio:
    """Bound pending controls to the latest request while a native operation is in flight."""

    def __init__(
        self, runtime: Runtime, deliver: Callable[[BackgroundReply], None], meeting: MediaLane | None = None
    ):
        self._decoder = _Decoder(runtime, deliver, meeting)
        self._deliver = deliver
        self._condition = Condition()
        self._pending: dict | None = None
        self._latest = -1
        self._worker: Thread | None = None
        self._closed = False

    def submit(self, message: dict) -> None:
        serial = message.get("serial")
        if type(serial) is not int or not 0 <= serial < 2**31:
            return
        with self._condition:
            if self._closed:
                return
            if message["type"] == "background_open":
                if serial <= self._latest:
                    return
                if self._pending and self._pending["type"] == "background_open":
                    self._deliver(BackgroundReply(self._latest, "stopped"))
                self._latest = serial
                self._pending = message
                if not self._worker:
                    self._worker = Thread(target=self._run, name="background-audio")
                    self._worker.start()
            elif serial == self._latest:
                if self._pending is not None:
                    message = self._pending | message | {"type": self._pending["type"]}
                self._pending = message
            self._condition.notify()

    def _run(self) -> None:
        interval = None
        try:
            while True:
                with self._condition:
                    self._condition.wait_for(lambda: self._closed or self._pending is not None, interval)
                    if self._closed:
                        break
                    message, self._pending = self._pending, None
                interval = self._decoder.step(message)
        finally:
            self._decoder.close()

    def close(self) -> None:
        with self._condition:
            self._closed = True
            self._condition.notify()
        if self._worker:
            self._worker.join()
