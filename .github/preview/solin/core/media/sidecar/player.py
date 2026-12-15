"""Serial owner of a local transport, including deferred OBS actions."""

from pathlib import Path
from time import monotonic

from .graph import Graph
from .runtime import Runtime
from .source import Source, State


def _number(value: object, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not low <= value <= high:
        raise ValueError("Invalid media control value")
    return float(value)


class Player:
    def __init__(self, runtime: Runtime):
        self.runtime = runtime
        self.graph = Graph(runtime)
        self._source: Source | None = None
        self._path = ""
        self._volume = 1.0
        self._speed = 100
        self._position = self._duration = 0
        self._state = State.STOPPED
        self._video = False
        self._preview = False
        self._ready = False
        self._paused = False
        self._target: int | None = None
        self._deadline = 0.0

    @property
    def interval(self) -> float | None:
        if self._source is None:
            return None
        if self._deadline:
            return 1 / 60
        return None if self._state == State.PAUSED else 0.1

    def set_preview(self, enabled: bool) -> None:
        self._preview = enabled
        self._sync_frames()

    def _sync_frames(self) -> None:
        if self._source and self._ready and self._video:
            self._source.observe(not self._preview and self._state != State.PAUSED and self._target is None)

    def _start(self) -> None:
        self._state = State.OPENING
        self._position = 0
        self._paused = self._ready = False
        self._target = None
        self._deadline = monotonic() + 15
        if not self._path or not Path(self._path).is_file():
            raise ValueError("Local file unavailable")
        self._path = str(Path(self._path).absolute())
        self._source = Source(self.runtime, self._path, self._volume, self._speed)

    def command(self, message: dict) -> None:
        action = message["type"]
        source = self._source
        if action == "open":
            self.close()
            self._duration = self._position = 0
            self._path = message["path"]
            self._volume = _number(message["volume"], 0, 1)
            self._speed = round(_number(message["rate"], 0.01, 2) * 100)
            self._start()
        elif action == "stop":
            self.close()
            self._state = State.STOPPED
            self._position = 0
        elif action == "play" and source is None and self._path:
            self._start()
        elif action == "volume":
            self._volume = _number(message["volume"], 0, 1)
            self._apply_volume()
        elif action == "rate":
            self._speed = round(_number(message["rate"], 0.01, 2) * 100)
            if source:
                source.set_speed(self._speed)
        elif source and action in ("play", "pause"):
            pause = action == "pause"
            if pause != self._paused:
                self._paused = pause
                self._apply_volume()
                if self._ready:
                    source.native.media_play_pause(pause)
                    self._deadline = monotonic() + 5
        elif source and action == "seek":
            target = message["position"]
            if type(target) is not int or target < 0:
                raise ValueError("Invalid seek target")
            self._target = target
            if self._ready:
                self._seek(source)
            self._apply_volume()

    def _seek(self, source: Source) -> None:
        assert self._target is not None
        self._target = min(self._target, self._duration)
        target = self._target
        # The local decoder seeks to the previous keyframe unless it has a trim
        # boundary. Start a precise window on the first interior video seek and
        # reuse it until a backward seek crosses that boundary.
        if self._video and (target < source.offset or (not source.offset and 0 < target < self._duration)):
            self._retire()
            self._ready = False
            self._deadline = monotonic() + 15
            self._source = Source(
                self.runtime, self._path, 0.0 if self._paused else self._volume, self._speed, offset=target
            )
            return
        self._sync_frames()
        source.seek(target)
        self._deadline = monotonic() + 5

    def _apply_volume(self) -> None:
        if self._source:
            seeking = self._target is not None and (self._ready or self._target != self._source.offset)
            silent = self._paused or seeking
            self._source.native.volume = 0.0 if silent else self._volume

    def sample(self) -> None:
        source = self._source
        if source is None:
            return
        state = State(source.native.media_state)
        self._duration = max(self._duration, source.native.media_duration)
        if state == State.ERROR:
            self.fail()
            return
        if state == State.ENDED:
            self._position = self._duration or self._position
            self._state = state
            self.close()
            return
        if self._deadline and monotonic() >= self._deadline:
            raise TimeoutError("Native media action timed out")
        position = max(0, source.native.media_time)
        if not self._ready:
            if not source.ready(position):
                return
            self._ready = True
            self._video = source.has_video
            if self._paused:
                source.native.media_play_pause(True)
                if self._target is None:
                    self._target = 0
            if self._target is not None:
                if self._paused or self._target != source.offset:
                    self._seek(source)
                    if not self._ready:
                        return
                else:
                    self._target = None
                    self._apply_volume()
            if self._video:
                self._sync_frames()
                self.graph.attach(source.native)

        if self._target is not None:
            if not source.procedures.presented():
                return
            self._target = None
            self._apply_volume()
            position = max(0, source.native.media_time)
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
        self._position = min(position, self._duration) if self._duration else position

    def snapshot(self, epoch: int) -> dict:
        return dict(
            type="state",
            epoch=epoch,
            state=self._state.name.lower(),
            position=self._target if self._target is not None else self._position,
            duration=self._duration,
            error="media" if self._state == State.ERROR else "",
            hasVideo=self._video,
        )

    def fail(self) -> None:
        self._state = State.ERROR
        self.close()

    def close(self) -> None:
        self._target = None
        self._video = False
        self._retire()

    def _retire(self) -> None:
        source, self._source = self._source, None
        try:
            self.graph.close()
        finally:
            if source:
                source.close()
