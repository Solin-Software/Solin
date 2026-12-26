"""Dedicated audio track for the two public transports and the hall input."""

from contextlib import ExitStack
from threading import Event, Lock
from time import monotonic
from typing import Any

from .runtime import Runtime

MIX_INDEX = 5
_STALE_S = 1.5
_RETURN_MARGIN_S = 0.5


class HallFeedGate:
    """Mute immediately. Let the delayed mixer return drain before reopening."""

    def __init__(self, delay_ms: int) -> None:
        self._release = delay_ms / 1000 + _RETURN_MARGIN_S
        self._draining_since: float | None = None
        self._drain_duration = 0.0
        self.muted = False

    def set_delay(self, delay_ms: int) -> None:
        self._release = delay_ms / 1000 + _RETURN_MARGIN_S
        # All outstanding tails started draining at the same instant.
        if self._draining_since is not None:
            self._drain_duration = max(self._drain_duration, self._release)

    def update(self, playing: bool, now: float) -> bool:
        if playing:
            self.muted = True
            self._draining_since = None
        elif self.muted:
            if self._draining_since is None:
                self._draining_since = now
                self._drain_duration = self._release
            if now >= self._draining_since + self._drain_duration:
                self._draining_since = None
                self.muted = False
        return self.muted


class MediaLane:
    """Serialize a decoder owner's last report and retirement with mix attachment."""

    def __init__(self, changed: Event) -> None:
        self._changed = changed
        self._lock = Lock()
        self._source: Any = None
        self._scene: Any = None
        self._route = ExitStack()
        self._until = 0.0
        self.analyze = False
        self.failed = False

    def _attach(self) -> None:
        self._route.close()
        if self._scene is not None and self._source is not None:
            item = self._scene.add(self._source)
            self._route.callback(item.release)
            self._route.callback(item.remove)
            self._source.audio_mixers = 1 << MIX_INDEX
            self._route.callback(setattr, self._source, "audio_mixers", 0)

    def connect(self, scene: Any, analyze: bool) -> None:
        with self._lock:
            self.failed = False
            self._scene = scene
            self.analyze = analyze
            self._attach()

    def report(self, source: Any, audible: bool) -> None:
        with self._lock:
            if source is not self._source:
                self._source = source
                try:
                    self._attach()
                except Exception:  # noqa: BLE001 - isolate mix attachment failures from playback
                    self.failed = True
                    self._changed.set()
            now = monotonic()
            changed = (now < self._until) != audible
            self._until = now + _STALE_S if audible else 0.0
            if changed and self.analyze:
                self._changed.set()

    def playing(self, now: float) -> bool:
        with self._lock:
            return now < self._until


def connect_media(runtime: Runtime, stack: ExitStack, lanes: tuple[MediaLane, ...], analyze: bool) -> None:
    """Mix even off-scene music without compositing any decoder onto Program.

    OBS only mixes roots of active canvases. Nest both sources in a scene so
    OBS deduplicates a decoder also visible in Program. No video consumer is
    attached to this private canvas.
    """
    lib, ffi = runtime.lib, runtime.ffi
    info = ffi.new("struct obs_video_info *")
    if not lib.obs_get_video_info(info):
        raise RuntimeError("Missing OBS video context")
    info.base_width = info.output_width = 16
    info.base_height = info.output_height = 16
    # The binding generates a placeholder signature for this OBS 33 accessor.
    create = ffi.cast(
        "obs_canvas_t *(*)(const char *, struct obs_video_info *, uint32_t)",
        ffi.addressof(lib, "obs_canvas_create_private"),
    )
    canvas = create(b"solin-meeting-audio", info, 2 | 4 | 16)  # ACTIVATE | MIX_AUDIO | EPHEMERAL
    if canvas == ffi.NULL:
        raise RuntimeError("Cannot create meeting audio canvas")
    stack.callback(lib.obs_canvas_release, canvas)
    if not lib.obs_canvas_has_video(canvas):
        raise RuntimeError("Cannot initialize meeting audio mix")
    scene = runtime.ob.Scene.create_private("solin-meeting-media")
    stack.callback(scene.release)
    lib.obs_canvas_set_channel(canvas, 0, scene.as_source()._ptr)
    stack.callback(lib.obs_canvas_set_channel, canvas, 0, ffi.NULL)
    for lane in lanes:
        stack.callback(lane.connect, None, False)
        lane.connect(scene, analyze)
