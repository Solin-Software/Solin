"""Serial owner of the current media input and deferred OBS actions."""

from collections.abc import Callable
from functools import partial
from time import monotonic
from typing import Any

from ..extraction.silence import SilenceAnalyzer
from ..framing import ImageTransform
from ..protocol import OPEN_COMMANDS, decode_framing, decode_trim_ms, fixed_end_ms
from .activity import AudioMonitor, playback_silence_hold_ms
from .content import ContentSource
from .graph import Graph
from .meeting_mix import MediaLane
from .runtime import Runtime
from .source import Source, State, playback_path

POSITION_INTERVAL = 0.1
_AUDIO_INTERVAL = 0.04


def _flag(value: object) -> bool:
    if type(value) is not bool:
        raise ValueError("Invalid media control flag")
    return value


def _number(value: object, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not low <= value <= high:
        raise ValueError("Invalid media control value")
    return float(value)


class Player:
    def __init__(
        self,
        runtime: Runtime,
        *,
        meeting: MediaLane | None = None,
        on_release: Callable[[int], None] | None = None,
    ):
        self._meeting = meeting
        self._on_release = on_release
        self._release: Callable[[], None] | None = None
        self.runtime = runtime
        self.graph = Graph(runtime)
        self._framing: ImageTransform | None = None
        self._source: Source | None = None
        self._hold_ms = playback_silence_hold_ms()
        self._analyzer: SilenceAnalyzer | None = None
        self._monitor: AudioMonitor | None = None
        self._monitor_audio = self._audio_silent = False
        self._content: ContentSource | None = None
        self._presentation = 0
        self._path = ""
        self._volume = 1.0
        self._speed = 100
        # Keep decoder positions and pending targets absolute, including after a seek reopen.
        self._start_ms = self._tail_ms = 0
        self._fixed_end_ms: int | None = None
        self._position = self._source_duration = 0
        self._state = State.STOPPED
        self._video_size: tuple[int, int] | None = None
        self._rendering = False
        self._ready = False
        self._paused = False
        self._target: int | None = None
        self._deadline = 0.0

    @property
    def _end_ms(self) -> int:
        if self._fixed_end_ms is not None:
            return self._fixed_end_ms
        # Without a saved base the tail is relative to the decoded file.
        end = self._source_duration - self._tail_ms
        return end if end > self._start_ms else self._source_duration

    @property
    def _to_eof(self) -> bool:
        return self._end_ms == self._source_duration

    @property
    def _playhead(self) -> int:
        return self._target if self._target is not None else self._position

    def _at_cutoff(self, position: int) -> bool:
        return not self._to_eof and position >= self._end_ms

    @property
    def interval(self) -> float | None:
        if self._source is None:
            return 1 / 60 if self.graph.animating else None
        if self._deadline:
            return 1 / 60
        if self._state == State.PAUSED:
            return None
        interval = _AUDIO_INTERVAL if self.monitoring else POSITION_INTERVAL
        if not self._to_eof and self._state == State.PLAYING:
            # Wake at the predicted cutoff, then trust only the decoder clock.
            remaining = (self._end_ms - self._position) / (10 * self._speed)
            return min(interval, max(1 / 120, remaining))
        return interval

    @property
    def monitoring(self) -> bool:
        return self._state == State.PLAYING and self._monitor is not None and self._monitor.active

    def set_rendering(self, enabled: bool) -> None:
        if self._rendering == enabled:
            return
        self._rendering = enabled
        self._sync_frames()

    def _sync_frames(self) -> None:
        if self._source and self._ready and self._video_size is not None:
            self._source.observe(not self._rendering and self._state != State.PAUSED and self._target is None)

    def _start(self, *, paused: bool = False) -> None:
        self._state = State.OPENING
        self._position = self._start_ms
        self._source_duration = 0
        self._paused = paused
        self._target = None
        self._path = playback_path(self._path)
        self._open_source(self._start_ms)

    def _open_source(self, offset: int) -> None:
        self._ready = False
        self._deadline = monotonic() + 15
        # Input assignment starts decoding before the native pause can take effect.
        volume = 0.0 if self._paused else self._volume
        self._source = Source(self.runtime, self._path, volume, self._speed, offset=offset)
        self._sync_monitor()

    def report_meeting(self) -> None:
        if self._meeting is None or self._source is None:
            return
        self._sync_monitor()
        audible = (
            self._volume > 0
            and not self._paused
            and self._target is None
            and self._state in (State.PLAYING, State.OPENING, State.BUFFERING)
            and not (self._monitor and self._monitor.terminal_silent)
        )
        self._meeting.report(self._source.native, audible)

    def _sync_monitor(self) -> None:
        requested = self._monitor_audio or (self._meeting and self._meeting.analyze)
        if not requested or not self._source:
            self._detach_monitor()
        elif self._hold_ms and not self._monitor:
            if self._analyzer is None:
                self._analyzer = SilenceAnalyzer()
            self._monitor = AudioMonitor(
                self.runtime, self._source, self._path, self._hold_ms, self._analyzer
            )

    def _detach_monitor(self) -> None:
        self._audio_silent = False
        if self._monitor:
            self._monitor.close()
            self._monitor = None

    def _reset_audio(self) -> None:
        self._audio_silent = False
        if self._monitor:
            self._monitor.reset()

    def command(self, message: dict[str, Any]) -> None:
        action = message["type"]
        source = self._source
        if action in OPEN_COMMANDS:
            self.close()
            self._presentation += 1
            self._source_duration = self._position = 0
            self._start_ms = self._tail_ms = 0
            self._fixed_end_ms = None
            self._path = ""
            self._monitor_audio = False
            if action == "open_content":
                self._state = State.OPENING
                framing = message["framing"]
                self._framing = decode_framing(framing) if framing is not None else None
                self._content = ContentSource(self.runtime)
                return
            if message.get("leased") is True and self._on_release:
                self._release = partial(self._on_release, message["epoch"])
            start_paused = _flag(message.get("startPaused", False))
            self._monitor_audio = _flag(message.get("monitorAudio", False))
            self._start_ms = decode_trim_ms(message.get("startTrimTicks", 0))
            tail = message.get("endTrimTicks", 0)
            self._fixed_end_ms = fixed_end_ms(message.get("baseDurationTicks", 0), tail)
            if self._fixed_end_ms is None:
                self._tail_ms = decode_trim_ms(tail)
            elif self._fixed_end_ms <= self._start_ms:
                raise ValueError("Empty media trim range")
            self._volume = _number(message["volume"], 0, 1)
            self._speed = round(_number(message["rate"], 0.01, 2) * 100)
            self._path = message["path"]
            self._start(paused=start_paused)
        elif action == "frame" and self._content:
            size = self._content.upload(message)
            if self._video_size is None:
                self.graph.attach(
                    self._content.native, framing=self._framing, presentation=self._presentation
                )
            self._video_size = size
            self._state = State.PLAYING
        elif action == "framing" and self._framing is not None and self._video_size:
            target = decode_framing(message)
            animate = message["animate"] is True
            self.graph.frame_still(target, animate=animate)
        elif action == "stop":
            self.close()
            self._state = State.STOPPED
            self._position = self._start_ms
        elif action == "play" and source is None and self._path:
            self._start()
        elif action == "monitor_audio":
            self._monitor_audio = _flag(message.get("enabled"))
            self._sync_monitor()
        elif action == "volume":
            self._volume = _number(message["volume"], 0, 1)
            self._apply_volume()
        elif action == "rate":
            speed = round(_number(message["rate"], 0.01, 2) * 100)
            if speed != self._speed:
                self._reset_audio()
            self._speed = speed
            if source:
                source.set_speed(self._speed)
        elif source and action in ("play", "pause"):
            pause = action == "pause"
            if pause != self._paused:
                if not pause and self._at_cutoff(self._playhead):
                    self._finish()
                    return
                self._reset_audio()
                self._paused = pause
                self._apply_volume()
                if self._ready:
                    source.native.media_play_pause(pause)
                    self._deadline = monotonic() + 5
        elif source and action == "seek":
            target = message["position"]
            if type(target) is not int or target < 0:
                raise ValueError("Invalid seek target")
            self._reset_audio()
            self._target = self._start_ms + target
            if self._ready:
                self._seek(source)
            self._apply_volume()

    def _seek(self, source: Source) -> None:
        assert self._target is not None
        target = self._target = min(self._target, self._end_ms or self._start_ms)
        if self._at_cutoff(target):
            if not self._paused:
                self._finish()
                return
            # Keep the logical endpoint, but never display the first frame of the removed tail.
            target -= 1
        # The decoder seeks to the previous keyframe unless it has a trim
        # boundary. Start a precise window on the first interior video seek and
        # reuse it until a backward seek crosses that boundary.
        if self._video_size is not None and (
            target < source.offset or (not source.offset and 0 < target < self._source_duration)
        ):
            self._retire()
            self._open_source(target)
            return
        self._sync_frames()
        source.seek(target)
        self._deadline = monotonic() + 5

    def _apply_volume(self) -> None:
        if self._source:
            seeking = self._target is not None and (self._ready or self._target != self._source.offset)
            silent = self._paused or seeking
            self._source.native.volume = 0.0 if silent else self._volume

    def _finish(self) -> None:
        self._position = self._end_ms or self._position
        self._state = State.ENDED
        self.close()

    def sample(self) -> None:
        if self.graph.animating and self._video_size:
            self.graph.advance()
            return
        source = self._source
        if source is None:
            return
        state = State(source.native.media_state)
        self._source_duration = max(self._source_duration, source.native.media_duration)
        if state == State.ERROR or (
            self._source_duration
            and (self._start_ms >= self._source_duration or self._end_ms > self._source_duration)
        ):
            self.fail()
            return
        # Patch 070 permits startup pause and seek even if a short input already reached EOF.
        pending_pause = self._paused and (not self._ready or self._target is not None)
        if state == State.ENDED and not pending_pause:
            self._finish()
            return
        if self._deadline and monotonic() >= self._deadline:
            raise TimeoutError("Native media action timed out")
        position = max(0, source.native.media_time)
        if not self._ready:
            if (
                state == State.PLAYING
                and not self._paused
                and self._target is None
                and self._at_cutoff(position)
            ):
                self._finish()
                return
            if not source.ready(position):
                return
            if source.has_video:
                width, height = source.native.width, source.native.height
                if width <= 0 or height <= 0:
                    return
                self._video_size = width, height
            self._ready = True
            if self._paused:
                source.native.media_play_pause(True)
                if self._target is None:
                    self._target = self._start_ms
            if self._target is not None:
                if self._paused or self._target != source.offset:
                    self._seek(source)
                    if self._source is not source:
                        return
                else:
                    self._target = None
                    self._apply_volume()
            if self._video_size is not None:
                self._sync_frames()
                self.graph.attach(source.native, presentation=self._presentation)

        if self._target is not None:
            if not source.procedures.presented():
                return
            position = max(0, source.native.media_time)
        if state == State.PLAYING and not self._paused and self._at_cutoff(position):
            self._finish()
            return
        if self._paused and self._at_cutoff(self._playhead):
            position = self._end_ms
        if self._target is not None:
            if self._paused and state != State.PAUSED:
                return
            self._target = None
            self._apply_volume()
        if state != State.PLAYING:
            self._reset_audio()
        if state in (State.NONE, State.OPENING, State.STOPPED):
            return
        if state == State.BUFFERING:
            self._state = state
            return
        if (state == State.PAUSED) != self._paused:
            return
        self._deadline = 0.0
        self._state = state
        self._sync_frames()
        self._position = min(position, self._end_ms) if self._end_ms else position

        if self._monitor:
            self._audio_silent = self._monitor.sample(
                self._position,
                self._end_ms,
                self._speed,
                playing=state == State.PLAYING,
                start_ms=self._start_ms,
                to_eof=self._to_eof,
            )

    def snapshot(self, epoch: int) -> dict:
        width, height = self._video_size or (0, 0)
        duration = max(0, self._end_ms - self._start_ms)
        position = max(0, self._playhead - self._start_ms)
        return dict(
            type="state",
            epoch=epoch,
            state=self._state.name.lower(),
            position=min(position, duration) if duration else position,
            duration=duration,
            error="media" if self._state == State.ERROR else "",
            audioSilent=self._monitor_audio and self._audio_silent,
            videoWidth=width,
            videoHeight=height,
        )

    def fail(self) -> None:
        self._state = State.ERROR
        self.close()

    def close(self) -> None:
        self._framing = None
        self._target = None
        self._video_size = None
        try:
            self._retire()
        finally:
            release, self._release = self._release, None
            if release:
                # OBS queues source destruction. Do not release the file lease while
                # the native decoder can still hold an open file handle.
                self.runtime.lib.obs_wait_for_destroy_queue()
                # A queued Play after EOF cannot reopen a file outside its lease.
                self._path = ""
            if self._analyzer:
                self._analyzer.retire(release)
            elif release:
                release()

    def shutdown(self) -> None:
        try:
            self.close()
        finally:
            if self._analyzer:
                self._analyzer.close()
                self._analyzer = None

    def _retire(self) -> None:
        if self._meeting:
            self._meeting.report(None, False)
        self._detach_monitor()
        source = self._source or self._content
        self._source = self._content = None
        try:
            self.graph.close()
        finally:
            if source:
                source.close()
