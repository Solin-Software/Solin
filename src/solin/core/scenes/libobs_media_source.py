"""Qt-free native media transport for files, progressive HTTP and live inputs."""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from enum import Enum, auto
from typing import TYPE_CHECKING, Any

from solin.core.media.media_extract import TerminalSilence, TerminalSilenceRequest
from solin.core.media.obs_runtime import MediaTrackSelection
from solin.core.media.terminal_silence import (
    ANALYSIS_BUDGET_S,
    TerminalSilenceAnalyzer,
    TerminalSilenceJob,
)
from solin.core.scenes.media_audio_activity import QUIET_PEAK_DBFS, MediaAudioActivity

if TYPE_CHECKING:
    from solin.core.media.obs_runtime import MediaPresentationClock

log = logging.getLogger(__name__)

MEDIA_SOURCE_ID = "solin_media_source"


def _hw_decode_enabled() -> bool:
    """Whether to request libobs' hardware video decode for media playback.

    On by default. ``ffmpeg_source`` degrades to software **per stream** when the
    codec has no hardware support or no HW device can be created (OBS'
    media-playback ``init_hw_decoder`` only enables HW after a successful
    ``av_hwdevice_ctx_create``), so leaving this on is safe — it uses the GPU
    decoder when the box has one and silently falls back otherwise. Set
    ``SOLIN_MEDIA_HW_DECODE=0`` to force software decode globally (e.g. a
    GPU/driver that produces corrupt hardware-decoded output).
    """
    flag = os.environ.get("SOLIN_MEDIA_HW_DECODE", "1").strip().lower()
    return flag not in ("0", "false", "off", "no")

# obs_media_state enum values (see obs/media-io).
STATE_NONE = 0
STATE_PLAYING = 1
STATE_OPENING = 2
STATE_BUFFERING = 3
STATE_PAUSED = 4
STATE_STOPPED = 5
STATE_ENDED = 6
STATE_ERROR = 7

_REMOTE_SCHEMES = ("http://", "https://", "rtsp://", "rtmp://", "srt://")
# Progressive downloads can be seeked with byte ranges; live transports cannot.
_SEEKABLE_REMOTE_SCHEMES = ("http://", "https://")
# Recover HTTP reads within the same input, preserving byte position. Finite
# inputs use OBS's file lifecycle even when the bytes arrive over HTTP: its live
# lifecycle reconnects from zero after every EOF, independently of looping.
# Keep EOF terminal and bound individual reads; native cancellation interrupts
# pending reads and retries when the source stops or closes.
_PROGRESSIVE_FFMPEG_OPTIONS = (
    "reconnect=1 "
    "reconnect_streamed=1 "
    "reconnect_on_network_error=1 "
    "reconnect_delay_max=4 "
    "rw_timeout=10000000"
)

def _is_remote(path: str) -> bool:
    return path.startswith(_REMOTE_SCHEMES)


def _is_seekable_remote(path: str) -> bool:
    return path.startswith(_SEEKABLE_REMOTE_SCHEMES)


class _StartupPhase(Enum):
    DECODING = auto()
    ACKNOWLEDGING = auto()


@dataclass
class _StartupTransport:
    state: int
    phase: _StartupPhase = _StartupPhase.DECODING
    require_video: bool = False


class LibobsMediaSource:
    """A native media source with Qt-free transport and state."""

    def __init__(
        self, runtime: Any, *, silence_hold_ms: int = 0,
        terminal_silence: TerminalSilenceAnalyzer | None = None,
    ) -> None:
        self._runtime = runtime
        self._silence_hold_ms = silence_hold_ms
        self._audio_activity_enabled = False
        self._audio_activity: MediaAudioActivity | None = None
        self._terminal_analyzer = terminal_silence
        self._on_terminal_analysis: Callable[[Future[TerminalSilence | None]], None] | None = None
        self._terminal_job: TerminalSilenceJob | None = None
        self._terminal_result: tuple[TerminalSilenceRequest, TerminalSilence] | None = None
        self._terminal_deadline: float | None = None
        self._terminal_failed = False
        self._presentation_clock: MediaPresentationClock | None = None
        self._source: Any = None
        self._closing_source: Any = None
        self._failed_open = False
        self._video_readiness: Any = None
        self._read_track_selection: Callable[[], MediaTrackSelection] | None = None
        self._startup: _StartupTransport | None = None
        self._start_offset_ms = 0
        self._restart_clock: MediaPresentationClock | None = None
        # The last explicit transport target survives startup acknowledgement.
        self._requested_seek_ms: int | None = None
        self._transport_lock = threading.RLock()
        self._path = ""
        self._local = True
        # True while this source holds an activate ref (see _set_active).
        self._active = False
        # Avoid redundant native updates when volume and speed arrive together.
        self._speed_percent = 100
        self._volume_percent = 100

    @property
    def source(self) -> Any:
        return None if self._failed_open else self._source

    @property
    def owns_source(self) -> bool:
        """Whether this owner still holds a native source, including during cleanup."""
        return self._source is not None or self._closing_source is not None

    @property
    def path(self) -> str:
        return "" if self._failed_open else self._path

    @property
    def monitors_audio_activity(self) -> bool:
        return self._audio_activity_enabled and self.source is not None and (
            self._audio_activity is not None or self._uses_terminal_silence
        )

    @property
    def _uses_terminal_silence(self) -> bool:
        return self._audio_activity_enabled and self._local and self._terminal_analyzer is not None

    def set_audio_activity_enabled(self, enabled: bool) -> None:
        enabled = enabled and bool(self._silence_hold_ms) and self.source is not None
        if not enabled:
            self._audio_activity_enabled = False
            self._stop_audio_activity()
            return
        if self._audio_activity_enabled:
            return
        self._audio_activity_enabled = True
        activity = MediaAudioActivity(self._silence_hold_ms)
        try:
            activity.attach(self.source, self._runtime.ob.VolumeMeter.create)
        except Exception:  # noqa: BLE001 - an unavailable meter must not prevent playback
            activity.close()
            log.warning("Could not monitor foreground media audio", exc_info=True)
        else:
            self._audio_activity = activity

    def audio_is_silent(
        self, state: int, position_ms: int, *, window_start_ms: int = 0,
        window_end_ms: int | None = None, to_eof: bool = True,
    ) -> bool:
        if not self._audio_activity_enabled:
            return False
        playing = state == STATE_PLAYING and self._startup is None
        activity = self._audio_activity
        live_silence = activity is not None and activity.sample(
            position_ms,
            playing=playing,
            speed_percent=self._speed_percent,
        )
        if not self._uses_terminal_silence or self._terminal_failed:
            return live_silence
        if self._startup is not None or state not in (STATE_PLAYING, STATE_PAUSED):
            return False
        end = self.duration_ms if window_end_ms is None else window_end_ms
        terminal = self._terminal_sample(end, window_start_ms, to_eof, playing, position_ms)
        return live_silence if terminal is None else terminal

    def _terminal_sample(
        self, end: int, start: int, to_eof: bool, playing: bool, position_ms: int,
    ) -> bool | None:
        """None selects the live detector, while a pending analysis keeps the mute."""
        now = time.monotonic()
        if self._terminal_deadline is None:
            self._terminal_deadline = now + ANALYSIS_BUDGET_S
            self._bind_presentation_clock()
        analyzer, clock = self._terminal_analyzer, self._presentation_clock
        if analyzer is None or clock is None:
            self._terminal_failed = True
            return None
        if self._terminal_result is None and self._terminal_job is None and (
            start < end and now < self._terminal_deadline
        ):
            try:
                window = TerminalSilenceRequest(start, end, to_eof, QUIET_PEAK_DBFS)
            except ValueError:
                self._terminal_failed = True
                return None
            self._terminal_job = analyzer.submit(self._path, window)
            if self._on_terminal_analysis is not None:
                self._on_terminal_analysis(self._terminal_job.result)
        job = self._terminal_job
        if job is not None and job.result.done() and not job.result.cancelled():
            result = job.result.result()
            self._terminal_job = None
            if result is None:
                self._terminal_failed = True
                return None
            self._terminal_result = job.window, result
        if self._terminal_result is not None:
            window, result = self._terminal_result
            if (start, end, to_eof) != (window.start_ms, window.end_ms, window.to_eof):
                self._terminal_failed = True
                return None
            boundary = result.start_us
            if not playing or boundary is None or position_ms < boundary // 1000:
                return False
            presented = clock.read()
            return presented is not None and boundary <= presented < end * 1000
        if now >= self._terminal_deadline:
            self._cancel_terminal_job()
            self._terminal_failed = True
            return None
        return False

    def _bind_presentation_clock(self) -> None:
        if self._presentation_clock is not None:
            return
        bind_clock = getattr(self._runtime, "media_presentation_clock", None)
        if bind_clock is not None:
            try:
                self._presentation_clock = bind_clock(self.source)
            except Exception:  # noqa: BLE001 - a missing native clock selects live analysis
                log.debug("Could not bind the media presentation clock", exc_info=True)
        if self._presentation_clock is None:
            self._terminal_failed = True

    def _begin_time_change(self, *, wait_for_presentation: bool = False) -> MediaPresentationClock | None:
        if wait_for_presentation or (self._uses_terminal_silence and not self._terminal_failed):
            self._bind_presentation_clock()
            if self._presentation_clock is not None:
                # OBS enqueues the action for its next video tick.
                self._presentation_clock.begin_time_change()
                return self._presentation_clock
        return None

    def _set_media_time(self, source: Any, target: int) -> None:
        self._begin_time_change(wait_for_presentation=self._restart_clock is not None)
        source.media_time = target

    def _cancel_terminal_job(self) -> None:
        if self._terminal_job is not None:
            self._terminal_job.cancel()
            self._terminal_job = None

    def _reset_audio_activity(self) -> None:
        if self._audio_activity is not None:
            self._audio_activity.reset()

    def _track_selection(self) -> MediaTrackSelection:
        watch, read = self._video_readiness, self._read_track_selection
        if watch is None or watch.updating or read is None:
            return MediaTrackSelection.UNKNOWN
        return read()

    def _is_audio_only(self) -> bool:
        return self._track_selection() is MediaTrackSelection.AUDIO_ONLY

    @property
    def audio_only(self) -> bool:
        with self._transport_lock:
            return self._is_audio_only()

    def wait_for_video_frame(self, *, deadline: float) -> bool:
        """Wait for an uploaded native video frame, bounded by the deadline."""
        return self._wait_for_presentation(deadline=deadline, allow_audio_only=False)

    def wait_for_presentation(self, *, deadline: float) -> bool:
        """Wait for a frame or acknowledged transport for confirmed audio-only media."""
        return self._wait_for_presentation(deadline=deadline, allow_audio_only=True)

    def _wait_for_presentation(self, *, deadline: float, allow_audio_only: bool) -> bool:
        with self._transport_lock:
            source, watch = self.source, self._video_readiness
            if source is None or watch is None:
                return False
            self.require_video_frame()
        wake = threading.Event()
        while True:
            with self._transport_lock:
                if source is not self.source or watch is not self._video_readiness:
                    return False
                audio_only = self._is_audio_only()
                if audio_only and not allow_audio_only:
                    return False
                self._apply_startup_transport(visual_wait=not audio_only)
                state = source.media_state
                if self._presentation_ready(state, audio_only=audio_only):
                    return True
                if state == STATE_ERROR or (
                    state in (STATE_ENDED, STATE_STOPPED) and self._startup is None
                ):
                    return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            wake.wait(min(1 / 120, remaining))

    @property
    def video_frame_ready(self) -> bool:
        """Whether visual startup has completed, without waiting on the decoder."""
        with self._transport_lock:
            source = self.source
            return source is not None and self._presentation_ready(source.media_state, audio_only=False)

    @property
    def presentation_status(self) -> tuple[MediaTrackSelection, bool]:
        """Sample decoder track selection and presentation readiness together."""
        with self._transport_lock:
            source = self.source
            if source is None:
                return MediaTrackSelection.UNKNOWN, False
            selection = self._track_selection()
            ready = self._presentation_ready(
                source.media_state, audio_only=selection is MediaTrackSelection.AUDIO_ONLY,
            )
            # An uploaded frame also proves video when there is no native track report.
            if ready and selection is MediaTrackSelection.UNKNOWN:
                selection = MediaTrackSelection.VIDEO
            return selection, ready

    def _presentation_ready(self, state: int, *, audio_only: bool) -> bool:
        if self._startup is not None:
            return False
        if audio_only:
            return state in (STATE_PLAYING, STATE_PAUSED, STATE_ENDED)
        return (
            state in (STATE_PLAYING, STATE_PAUSED)
            and self._video_readiness is not None
            and self._video_readiness.ready
        )

    def require_video_frame(self) -> None:
        """Arm nonblocking visual preparation, including an audio-first pause."""
        with self._transport_lock:
            source, watch = self.source, self._video_readiness
            if source is None or watch is None or watch.ready:
                return
            if source.media_state in (STATE_ERROR, STATE_ENDED) and not watch.updating:
                return
            if self._is_audio_only():
                return
            intent = self._startup
            if intent is None:
                if source.media_state != STATE_PAUSED:
                    return
                intent = self._startup = _StartupTransport(STATE_PAUSED)
            if intent.state == STATE_STOPPED:
                return
            intent.require_video = True
            if intent.phase is _StartupPhase.ACKNOWLEDGING or source.media_state == STATE_PAUSED:
                # Resume after an audio-first pause, including one still in the
                # native action queue. Keep the requested transport state muted.
                intent.phase = _StartupPhase.DECODING
                self._apply_source_volume()
                source.media_play_pause(False)

    def open(
        self,
        path: str,
        *,
        autoplay: bool = True,
        is_local_file: bool | None = None,
        volume_percent: int = 100,
        speed_percent: int = 100,
        start_offset_ms: int = 0,
        monitor_audio_activity: bool = False,
        source_created: Callable[[Any], None] | None = None,
        on_terminal_analysis: Callable[[Future[TerminalSilence | None]], None] | None = None,
    ) -> bool:
        """Create a native decoder for ``path`` (local file or remote URL).

        ``is_local_file`` overrides the scheme-based guess (the app knows which);
        ``volume_percent`` / ``speed_percent`` set the initial volume and playback
        rate (100 = unity / normal speed). ``source_created`` receives the native
        source before the input is assigned, including on opens that later fail.
        """
        if self.owns_source:
            self.close()
        if not path:
            return False
        local = (not _is_remote(path)) if is_local_file is None else bool(is_local_file)
        progressive = not local and _is_seekable_remote(path)
        finite = local or progressive
        self._start_offset_ms = start_offset_ms if finite else 0
        input_key = "local_file" if finite else "input"
        settings: dict[str, object] = {"is_local_file": finite, input_key: path}
        if self._start_offset_ms:
            settings["start_offset_ms"] = self._start_offset_ms
        if progressive:
            settings["ffmpeg_options"] = _PROGRESSIVE_FFMPEG_OPTIONS
        # Ask libobs to decode on the GPU when hardware is available; it falls
        # back to software per stream (see _hw_decode_enabled).
        settings["hw_decode"] = _hw_decode_enabled()
        # ffmpeg_source normally starts decoding from its `activate` callback, which
        # only fires for the MAIN view — a source on an output channel. Solin shows
        # media on outputs that are deliberately *not* on a channel (the projection
        # route, the editor preview, scene-card thumbnails: show refs, not activate
        # refs), where that callback never comes and playback sits frozen at 0 ms.
        # Solin drives the transport itself, so decouple decoding from activation.
        settings["restart_on_activate"] = False
        if speed_percent and speed_percent != 100:
            settings["speed_percent"] = int(speed_percent)
        try:
            if MEDIA_SOURCE_ID not in self._runtime.ob.enum_source_types():
                log.error("The bundled Solin media source is unavailable")
                return False
            initial_settings = dict(settings)
            initial_settings[input_key] = ""
            source = self._runtime.ob.Source.create(
                MEDIA_SOURCE_ID, "solin-content-media", initial_settings,
            )
        except Exception:  # noqa: BLE001 - source creation boundary
            log.warning("Could not create ffmpeg_source for %r", path, exc_info=True)
            return False
        if source is None:
            return False
        self._source = source
        self._startup = _StartupTransport(STATE_PLAYING if autoplay else STATE_PAUSED)
        try:
            if source_created is not None:
                source_created(source)
            with self._transport_lock:
                self._video_readiness = self._runtime.watch_source_video(source)
                bind_selection = getattr(self._runtime, "media_track_selection", None)
                if bind_selection is not None:
                    self._read_track_selection = bind_selection(source)
        except Exception:  # noqa: BLE001 - candidate preparation failed
            self._discard_failed_open(path)
            return False
        self._path = path
        self._local = local
        self._speed_percent = max(1, int(speed_percent or 100))
        self._on_terminal_analysis = on_terminal_analysis
        self.set_audio_activity_enabled(monitor_audio_activity)
        self.set_volume(volume_percent)
        try:
            from solin.core.media.obs_runtime import MONITORING_MONITOR_ONLY

            # Route decoded audio to the monitoring device so it is audible on the
            # host (libobs → PipeWire/Pulse), not only mixed into program output.
            self._runtime.set_source_monitoring(source, MONITORING_MONITOR_ONLY)
            if getattr(self._runtime, "meeting_mix_enabled", False):
                from solin.core.scenes.libobs_meeting_output import route_media_to_meeting

                route_media_to_meeting(self._runtime, source, True)
        except Exception:  # noqa: BLE001 - monitoring is best-effort
            log.warning("Could not set media source monitoring", exc_info=True)
        self._set_active(source, True)
        try:
            # Configure observation, monitoring and mute before the deferred
            # update can start the decoder on the OBS video thread.
            self._video_readiness.update(settings)
        except Exception:  # noqa: BLE001 - candidate preparation failed
            self._discard_failed_open(path)
            return False
        return True

    def _discard_failed_open(self, path: str) -> None:
        log.warning("Could not open ffmpeg_source input for %r", path, exc_info=True)
        self._failed_open = True
        try:
            self.close()
        except Exception:  # noqa: BLE001 - retain the candidate for a later close
            log.warning("Could not release the failed media candidate", exc_info=True)

    def apply_startup_transport(self) -> None:
        """Apply operator intent after decoder creation and native transport ack.

        A visual wait requires an uploaded native frame when video is selected
        or track selection is pending. Confirmed audio-only transport can use
        position advancement even when a visual consumer requested a frame.
        Native transport acknowledgement does not acknowledge seek completion.
        """
        with self._transport_lock:
            self._apply_startup_transport()

    def _startup_holds_eof(self, intent: _StartupTransport) -> bool:
        # A short trimmed tail may end while decoding the initial paused picture.
        return intent.state == STATE_PAUSED and self._start_offset_ms > 0

    def _apply_startup_transport(self, *, visual_wait: bool = False) -> None:
        source, intent, watch = self.source, self._startup, self._video_readiness
        if source is None or intent is None or watch is None or watch.updating:
            return
        state = source.media_state
        ended = state == STATE_ENDED
        if state == STATE_ERROR or (ended and not self._startup_holds_eof(intent)):
            self._startup = None
            self._apply_source_volume()
            return
        if intent.phase is _StartupPhase.ACKNOWLEDGING:
            if state == intent.state:
                self._startup = None
                self._apply_source_volume()
            return
        if not watch.ready and not ended:
            if (visual_wait and intent.state != STATE_STOPPED) or (
                intent.require_video and not self._is_audio_only()
            ):
                return
            if self.position_ms <= 0:
                return
        target = self._requested_seek_ms
        if intent.state == STATE_PLAYING:
            if target is not None:
                self._set_media_time(source, target)
            self._startup = None
            self._apply_source_volume()
            return
        if intent.state == STATE_STOPPED:
            source.media_stop()
            watch.invalidate()
        else:
            source.media_play_pause(True)
            self._set_media_time(source, self._start_offset_ms if target is None else target)
        intent.phase = _StartupPhase.ACKNOWLEDGING

    def _set_active(self, source: Any, active: bool) -> None:
        """Hold an activate ref while the media is open, so it can be heard.

        libobs' audio monitoring drops every buffer while ``activate_refs`` is zero
        (``pulseaudio-output.c`` and ``wasapi-output.c`` both bail out on it), and
        only the MAIN view raises that counter. Solin shows media on outputs that
        deliberately take *show* refs instead — projection, the editor preview, the
        scene-card thumbnails — so a song routed anywhere but the virtual camera was
        decoded and then silently discarded on its way to the speakers.

        This is an activate ref, not an output channel: the source is not composited
        into the program canvas, and monitor-only routing still keeps it out of the
        program mix.
        """
        pointer = getattr(source, "_ptr", None)
        if pointer is None or active == self._active:
            return
        try:
            from pylibobs._ffi import get_lib

            # CFFI resolves these unwrapped symbols dynamically.
            lib: Any = get_lib()
            if active:
                lib.obs_source_inc_active(pointer)
            else:
                lib.obs_source_dec_active(pointer)
        except Exception:  # noqa: BLE001 - unwrapped libobs symbol
            log.warning("Could not change the media source activation", exc_info=True)
            return
        self._active = active

    @property
    def volume_percent(self) -> int:
        return self._volume_percent

    def set_volume(self, volume_percent: int) -> None:
        """Set the source volume (100 = unity gain)."""
        self._volume_percent = max(0, int(volume_percent))
        self._apply_source_volume()

    def set_speed(self, speed_percent: int) -> None:
        """Update the native playback rate without resetting transport or video."""
        with self._transport_lock:
            speed = max(1, int(speed_percent))
            source = self.source
            if source is None or speed == self._speed_percent:
                return
            try:
                source.update({"speed_percent": speed})
            except Exception:  # noqa: BLE001 - libobs boundary
                log.debug("could not set media speed", exc_info=True)
                return
            self._speed_percent = speed
            self._reset_audio_activity()

    def _apply_source_volume(self) -> None:
        """Keep pending startup transport silent until its intent is applied."""
        source = self.source
        if source is None:
            return
        muted = self._startup is not None and (
            self._startup.state != STATE_PLAYING or self._requested_seek_ms is not None
        )
        percent = 0 if muted else self._volume_percent
        try:
            source.volume = max(0.0, int(percent) / 100.0)
        except Exception:  # noqa: BLE001 - libobs boundary
            log.debug("could not set media volume", exc_info=True)

    def play(self) -> None:
        with self._transport_lock:
            if self._startup is not None:
                self._startup.state = STATE_PLAYING
            self._apply_source_volume()
        source = self.source
        if source is not None:
            source.media_play_pause(False)

    def pause(self) -> None:
        with self._transport_lock:
            self._reset_audio_activity()
            if self.source is not None and self._startup is not None:
                self._startup.state = STATE_PAUSED
                self._apply_source_volume()
                return
        source = self.source
        if source is not None:
            source.media_play_pause(True)

    def _invalidate_video_readiness(self) -> None:
        if self._video_readiness is not None:
            self._video_readiness.invalidate()

    def stop(self) -> None:
        with self._transport_lock:
            self._reset_audio_activity()
            self._requested_seek_ms = None
            self._restart_clock = None
            if self._startup is not None:
                self._startup = _StartupTransport(STATE_STOPPED)
                self._apply_source_volume()
                return
        self._invalidate_video_readiness()
        source = self.source
        if source is not None:
            try:
                source.media_stop()
            except Exception:  # noqa: BLE001 - libobs boundary
                log.debug("media_stop errored", exc_info=True)

    def restart(self, *, wait_for_presentation: bool = False) -> None:
        with self._transport_lock:
            self._reset_audio_activity()
            self._requested_seek_ms = None
            if self._startup is not None:
                self._startup = _StartupTransport(STATE_PLAYING)
            self._apply_source_volume()
            self._invalidate_video_readiness()
            source = self.source
            if source is not None:
                wait_for_presentation = wait_for_presentation and (
                    self._local or _is_seekable_remote(self._path)
                )
                clock = self._begin_time_change(wait_for_presentation=wait_for_presentation)
                self._restart_clock = clock if wait_for_presentation else None
                source.media_restart()

    def sample_restart_presentation(self, state: int, *, pause_requested: bool) -> bool | None:
        """Return True at confirmation, False while pending, and None otherwise."""
        with self._transport_lock:
            clock = self._restart_clock
            if clock is None or state == STATE_ERROR:
                self._restart_clock = None
                return None
            expected_state = state == STATE_PAUSED if pause_requested else state in (STATE_PLAYING, STATE_ENDED)
            if not expected_state or clock.read() is None:
                return False
            self._restart_clock = None
            return True

    def seek(self, milliseconds: int) -> None:
        source = self.source
        if source is None:
            return
        target = max(0, int(milliseconds))
        if not self._local and not _is_seekable_remote(self._path):
            return
        with self._transport_lock:
            self._reset_audio_activity()
            self._requested_seek_ms = target
            if self._startup is not None:
                self._startup.phase = _StartupPhase.DECODING
                self._apply_source_volume()
                return
            self._set_media_time(source, target)

    @property
    def position_ms(self) -> int:
        return self._read_int("media_time")

    @property
    def duration_ms(self) -> int:
        return self._read_int("media_duration")

    @property
    def state(self) -> int:
        source = self.source
        if source is None:
            return STATE_NONE
        try:
            state = int(source.media_state)
            intent = self._startup
            if intent is not None and state != STATE_ERROR and (
                state != STATE_ENDED or self._startup_holds_eof(intent)
            ):
                return intent.state
            return state
        except Exception:  # noqa: BLE001 - libobs boundary
            return STATE_ERROR

    def _read_int(self, attribute: str) -> int:
        source = self.source
        if source is None:
            return 0
        try:
            return max(0, int(getattr(source, attribute)))
        except Exception:  # noqa: BLE001 - libobs boundary
            return 0

    def detach_presentation(self) -> Any | None:
        """Unload transport while leaving its silent last picture drawable.

        The caller owns the returned source and must release it after the scene
        outputs stop showing it, or when ready content replaces it. Keeping the
        source for a transition must not keep its decoder or input open.
        """
        if self._failed_open or self._closing_source is not None:
            # A rejected candidate or an interrupted close only needs cleanup.
            self.close()
            return None
        source = self._source
        if source is not None:
            try:
                source.volume = 0.0
                source.media_play_pause(True)
            except Exception:  # noqa: BLE001 - do not orphan a failed native source
                self.close()
                raise
            try:
                # ffmpeg_source unloads the decoder when its input changes;
                # an empty input leaves the native video texture intact. Disable
                # end clearing before teardown callbacks and leave an empty local
                # input so a retired network source cannot schedule reconnection.
                source.update({
                    "is_local_file": True,
                    "local_file": "",
                    "input": "",
                    "clear_on_media_end": False,
                })
            except Exception:  # noqa: BLE001 - borrowed scenes still own the picture
                log.warning("Could not unload retired media input", exc_info=True)
        return self._detach_source()

    def _stop_audio_activity(self) -> None:
        self._cancel_terminal_job()
        self._terminal_result = None
        self._terminal_deadline = None
        self._terminal_failed = False
        self._presentation_clock = None
        if self._audio_activity is not None:
            self._audio_activity.close()
            self._audio_activity = None

    def _detach_source(self) -> Any | None:
        self.set_audio_activity_enabled(False)
        self._on_terminal_analysis = None
        with self._transport_lock:
            readiness, self._video_readiness = self._video_readiness, None
        if readiness is not None:
            # Native unregistration can wait for the render thread.
            try:
                readiness.close()
            except Exception:  # noqa: BLE001 - restore the watch on any unregister failure before re-raising
                with self._transport_lock:
                    self._video_readiness = readiness
                raise
        with self._transport_lock:
            self._read_track_selection = None
            source, self._source = self._source, None
            self._startup = None
            self._requested_seek_ms = None
            self._start_offset_ms = 0
            self._restart_clock = None
            self._path = ""
            self._local = True
            self._speed_percent = 100
        if source is not None:
            self._set_active(source, False)
        return source

    def close(self) -> None:
        source = self._closing_source
        if source is None:
            source = self._detach_source()
            if source is None:
                return
            self._closing_source = source
            try:
                source.media_stop()
            except Exception:  # noqa: BLE001 - releasing the native reference is still required
                log.debug("media_stop during close errored", exc_info=True)
        source.release()
        self._closing_source = None
        self._failed_open = False
