"""The hosted-meeting program output, inside the libobs sidecar.

libobs encodes the program (the main video mix) with x264 into a ``null_output``; a
packet callback hands every encoded access unit to ``solin-galene-bridge publish``,
which sends it to Galene over WHIP. Audio is the **meeting mix** (libobs track 6:
media playback + the hall feed input, never the loopback captures), taken as raw PCM
and encoded by the bridge with Opus in-band FEC.

Clocks: video packets are stamped with ``sys_dts_usec`` (system time; the output
rebases ``dts_usec``) and raw audio with its own system timestamp, so both share one
clock and the bridge can drive RTP timestamps and sender reports from capture time.

Hall echo cancellation: with ``echo_ref_port``, ``publish`` takes what ``receive`` plays
into the hall (the remote voices) on that port and removes it from the hall feed's sound
in the program, so remote speakers do not hear themselves come back late.

Media over the hall feed: while a video or song plays, the hall feed is muted in the
meeting. The media already reaches the meeting directly, and a mixer that returns its
main mix to the computer sends it back through the hall feed too, late by the hall
delay, so attendees would hear it twice (:class:`HallFeedGate`).

Writes to the bridge go through a bounded queue on a writer thread, so a stalled
bridge never blocks libobs' encoder or audio threads (excess media is dropped).
"""

from __future__ import annotations

import json
import logging
import math
from array import array
import queue
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, cast

from solin.core.hosted_meeting.binaries import helper_environment
from solin.core.scenes.hall_leveler import HallLeveler, LevelSettings
from solin.core.media.obs_runtime import (
    MEETING_AUDIO_MIXERS,
    MEETING_MIX_INDEX,
    MONITORING_MONITOR_AND_OUTPUT,
    MONITORING_MONITOR_ONLY,
)

log = logging.getLogger(__name__)

KIND_VIDEO = 1
KIND_PCM = 2
_QUEUE_LIMIT = 600  # ~10 s of video + audio chunks
_X264_OPTS = "bframes=0 scenecut=0"
_LEVELS_INTERVAL_S = 0.25
_GATE_INTERVAL_S = 0.05
_GATE_RELEASE_MARGIN_S = 0.5  # after the hall delay: the mixer's own return latency and more
_MEDIA_REPORT_STALE_S = 1.5   # the media poller reports at least every 0.25 s while media is open

_INPUT_CAPTURE_KINDS = {
    "win32": ("wasapi_input_capture",),
    "darwin": ("coreaudio_input_capture",),
}
_DEFAULT_INPUT_KINDS = ("pulse_input_capture", "alsa_input_capture")


@dataclass(frozen=True, slots=True)
class MeetingOutputRequest:
    bridge: str
    whip_url: str
    token: str
    width: int = 640
    height: int = 360
    video_kbps: int = 450
    audio_only: bool = False
    fec: bool = True
    hall_feed_mode: str = "system_default"  # "system_default" | "device" | "none"
    hall_feed_device: str = ""
    hall_feed_delay_ms: int = 0
    hall_level: LevelSettings = LevelSettings()
    echo_ref_port: int = 0  # local UDP port of the hall echo reference (0 = no echo cancellation)

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> MeetingOutputRequest:
        def text(key: str, default: str = "") -> str:
            value = payload.get(key, default)
            return str(value) if value is not None else default

        return cls(
            bridge=text("bridge"), whip_url=text("whip_url"), token=text("token"),
            width=int(payload.get("width") or 640), height=int(payload.get("height") or 360),
            video_kbps=int(payload.get("video_kbps") or 450),
            audio_only=bool(payload.get("audio_only", False)), fec=bool(payload.get("fec", True)),
            hall_feed_mode=text("hall_feed_mode", "system_default"),
            hall_feed_device=text("hall_feed_device"),
            hall_feed_delay_ms=max(0, min(5000, int(payload.get("hall_feed_delay_ms") or 0))),
            hall_level=_level_settings(text("hall_level", "auto")),
            echo_ref_port=max(0, min(65535, int(payload.get("echo_ref_port") or 0))),
        )


def publish_command(request: MeetingOutputRequest) -> list[str]:
    """The ``solin-galene-bridge publish`` command line for this output."""

    command = [request.bridge, "publish", "--whip", request.whip_url, "--token", request.token]
    if not request.fec:
        command.append("--no-fec")
    if request.echo_ref_port and request.hall_feed_mode != "none":
        # The hall feed's sound is stamped hall_feed_delay_ms late (its sync offset).
        command += ["--echo-ref-port", str(request.echo_ref_port),
                    "--echo-delay-ms", str(request.hall_feed_delay_ms)]
    return command


def _level_settings(value: str) -> LevelSettings:
    """``auto`` | ``off`` | a fixed boost in dB (the hosted-meeting setting)."""

    if value in ("auto", "off"):
        return LevelSettings(value)
    return LevelSettings.parse("fixed", value)


def frame(kind: int, pts_ns: int, data: bytes) -> bytes:
    return struct.pack(">BqI", kind, pts_ns, len(data)) + data


def interleave_stereo(planes: list[bytes], frames: int) -> bytes:
    """Planar float32 (libobs) → interleaved little-endian stereo float32 (the bridge)."""

    left = array("f", planes[0][:frames * 4])
    right = array("f", planes[1][:frames * 4]) if len(planes) > 1 and planes[1] else left
    out = array("f", bytes(8 * len(left)))
    out[0::2] = left
    out[1::2] = right[:len(left)]
    if sys.byteorder != "little":
        out.byteswap()
    return out.tobytes()


class HallFeedGate:
    """Whether the hall feed is muted in the meeting, from whether media is playing.

    Mutes as soon as media plays. Opens again only once media has been quiet for
    ``release_s``: the hall feed is delayed (its sync offset), so the end of a video
    comes back through it that much later.
    """

    def __init__(self, release_s: float) -> None:
        self._release_s = max(0.0, release_s)
        self._quiet_since: float | None = None
        self.muted = False

    def update(self, media_playing: bool, now: float) -> bool:
        if media_playing:
            self._quiet_since = None
            self.muted = True
        elif self.muted:
            if self._quiet_since is None:
                self._quiet_since = now
            if now - self._quiet_since >= self._release_s:
                self.muted = False
                self._quiet_since = None
        return self.muted


class LibobsMeetingOutput:
    def __init__(
        self,
        runtime: Any,
        *,
        media_sources: Callable[[], list[Any]] = list,
        on_state: Callable[[str, str], None] | None = None,
        on_levels: Callable[[float, float, float], None] | None = None,
        popen: Callable[..., Any] = subprocess.Popen,
    ) -> None:
        self._runtime = runtime
        self._media_sources = media_sources
        self._on_state = on_state
        self._on_levels = on_levels
        self._mix_power = 0.0
        self._mix_samples = 0
        self._mix_lock = threading.Lock()
        self._levels_stop = threading.Event()
        self._levels_thread: threading.Thread | None = None
        self._popen = popen
        self._process: Any = None
        self._queue: queue.Queue[bytes | None] = queue.Queue(maxsize=_QUEUE_LIMIT)
        self._writer: threading.Thread | None = None
        self._reader: threading.Thread | None = None
        self._video_encoder: Any = None
        self._audio_encoder: Any = None
        self._output: Any = None
        self._packet_cb: Any = None
        self._audio_cb: Any = None
        self._hall_feed: Any = None
        self._hall_feed_channel: int | None = None
        self._leveler: HallLeveler | None = None
        self._media_lock = threading.Lock()
        self._media_playing = False
        self._media_reported_at = 0.0
        self._gate_stop = threading.Event()
        self._gate_thread: threading.Thread | None = None
        self.state = "idle"
        self.dropped = 0
        self._request: MeetingOutputRequest | None = None

    @property
    def active(self) -> bool:
        return self._process is not None

    def set_media_playing(self, playing: bool) -> None:
        """The sidecar's media poller: is a video or song playing right now? (any thread)"""

        with self._media_lock:
            self._media_playing = playing
            self._media_reported_at = time.monotonic()

    def _set_state(self, state: str, detail: str = "") -> None:
        self.state = state
        if self._on_state is not None:
            try:
                self._on_state(state, detail)
            except Exception:  # noqa: BLE001 - observer boundary
                log.exception("meeting output state observer failed")

    # ── lifecycle ─────────────────────────────────────────────────────────

    def start(self, request: MeetingOutputRequest) -> bool:
        if self._process is not None:
            self.stop()
        if not request.bridge or not request.whip_url:
            self._set_state("failed", "missing bridge or WHIP URL")
            return False
        self._request = request
        command = publish_command(request)
        try:
            flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0  # type: ignore[attr-defined]
            self._process = self._popen(command, env=helper_environment(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, creationflags=flags)
        except OSError as error:
            self._process = None
            self._set_state("failed", f"could not start the bridge: {error}")
            return False
        self._queue = queue.Queue(maxsize=_QUEUE_LIMIT)
        self._writer = threading.Thread(target=self._write_loop, name="solin-meeting-writer", daemon=True)
        self._writer.start()
        self._reader = threading.Thread(target=self._read_loop, name="solin-meeting-bridge", daemon=True)
        self._reader.start()
        self._set_state("starting")
        rate = audio_sample_rate()
        if rate not in (None, 48000):
            # The bridge encodes 48 kHz Opus; any other mix rate plays back with gaps.
            self.stop()
            self._set_state("failed", f"libobs mixes audio at {rate} Hz; the meeting needs 48000 Hz")
            return False
        try:
            self._route_audio(request)
            self._attach_audio()
            self._start_levels()
            if not request.audio_only:
                self._start_video(request)
        except Exception as error:  # noqa: BLE001 - libobs boundary
            log.warning("could not start the meeting output", exc_info=True)
            self.stop()
            self._set_state("failed", str(error))
            return False
        return True

    def stop(self) -> None:
        self._stop_levels()
        self._detach()
        process, self._process = self._process, None
        if process is not None:
            self._queue.put(None)
            writer = self._writer
            if writer is not None:
                writer.join(2.0)
            try:
                process.terminate()
                process.wait(3.0)
            except Exception:  # noqa: BLE001 - the bridge may already be gone
                try:
                    process.kill()
                except OSError:
                    log.debug("meeting bridge kill failed", exc_info=True)
        self._writer = self._reader = None
        if self.state != "failed":
            self._set_state("idle")

    def _detach(self) -> None:
        from pylibobs._ffi import ffi, get_lib  # type: ignore[import-not-found]

        # Release explicitly and in order (stop → callbacks → output → encoders):
        # wrappers left to the garbage collector can be freed after libobs shuts down.
        output, self._output = self._output, None
        if output is not None:
            try:
                output.stop()
            except Exception:  # noqa: BLE001 - libobs boundary during teardown
                log.debug("meeting null output stop failed", exc_info=True)
            if self._packet_cb is not None:
                try:
                    cast(Any, get_lib()).obs_output_remove_packet_callback(output._ptr, self._packet_cb, ffi.NULL)
                except Exception:  # noqa: BLE001 - libobs boundary during teardown
                    log.debug("packet callback removal failed", exc_info=True)
            self._release(output)
        self._packet_cb = None
        audio_cb, self._audio_cb = self._audio_cb, None
        if audio_cb is not None:
            try:
                # The mix index must match the one the callback was added on.
                self._runtime.ob.remove_raw_audio_callback(audio_cb, MEETING_MIX_INDEX)
            except Exception:  # noqa: BLE001 - libobs boundary during teardown
                log.debug("raw audio callback removal failed", exc_info=True)
        for encoder in (self._video_encoder, self._audio_encoder):
            self._release(encoder)
        self._video_encoder = self._audio_encoder = None
        self._unroute_audio()

    @staticmethod
    def _release(wrapper: Any) -> None:
        release = getattr(wrapper, "release", None)
        if callable(release):
            try:
                release()
            except Exception:  # noqa: BLE001 - libobs boundary
                log.debug("libobs release failed", exc_info=True)

    # ── audio routing: the meeting mix (track 6) ─────────────────────────

    def _route_audio(self, request: MeetingOutputRequest) -> None:
        for source in self._media_sources():
            route_media_to_meeting(self._runtime, source, True)
        self._runtime.meeting_mix_enabled = True
        if request.hall_feed_mode == "none":
            return
        device = "default" if request.hall_feed_mode != "device" else (request.hall_feed_device or "default")
        kinds = _INPUT_CAPTURE_KINDS.get(sys.platform, _DEFAULT_INPUT_KINDS)
        for kind in kinds:
            try:
                source = self._runtime.ob.Source.create(kind, "solin-meeting-hall-feed", {"device_id": device})
            except Exception:  # noqa: BLE001 - plugin boundary
                continue
            if source is None:
                continue
            source.audio_mixers = MEETING_AUDIO_MIXERS
            if request.hall_feed_delay_ms:
                set_sync_offset(source, request.hall_feed_delay_ms)
            self._leveler = HallLeveler(self._runtime.ob, source, request.hall_level)
            self._leveler.start()
            channel = self._runtime.acquire_channel()
            self._runtime.set_channel_source(channel, source)
            self._hall_feed, self._hall_feed_channel = source, channel
            self._start_gate(HallFeedGate(request.hall_feed_delay_ms / 1000 + _GATE_RELEASE_MARGIN_S))
            return
        log.warning("no hall-feed input capture is available")

    def _unroute_audio(self) -> None:
        self._stop_gate()
        self._runtime.meeting_mix_enabled = False
        for source in self._media_sources():
            route_media_to_meeting(self._runtime, source, False)
        leveler, self._leveler = self._leveler, None
        if leveler is not None:
            leveler.stop()
        channel, self._hall_feed_channel = self._hall_feed_channel, None
        feed, self._hall_feed = self._hall_feed, None
        if channel is not None:
            try:
                self._runtime.set_channel_source(channel, None)
                self._runtime.release_channel(channel)
            except Exception:  # noqa: BLE001 - libobs boundary during teardown
                log.debug("hall feed release failed", exc_info=True)
        self._release(feed)

    # ── the hall feed is muted in the meeting while media plays ───────────

    def _start_gate(self, gate: HallFeedGate) -> None:
        self._gate_stop.clear()
        self._gate_thread = threading.Thread(target=self._gate_loop, args=(gate,), name="solin-meeting-gate",
                                             daemon=True)
        self._gate_thread.start()

    def _stop_gate(self) -> None:
        self._gate_stop.set()
        thread, self._gate_thread = self._gate_thread, None
        if thread is not None:
            thread.join(1.0)

    def _media_is_playing(self, now: float) -> bool:
        with self._media_lock:
            return self._media_playing and now - self._media_reported_at < _MEDIA_REPORT_STALE_S

    def _gate_loop(self, gate: HallFeedGate) -> None:
        muted = False
        while not self._gate_stop.wait(_GATE_INTERVAL_S):
            now = time.monotonic()
            if gate.update(self._media_is_playing(now), now) == muted:
                continue
            muted = gate.muted
            if self._set_hall_feed_muted(muted):
                log.info("hall feed %s in the meeting", "muted while media plays" if muted else "back on")
        if muted:
            self._set_hall_feed_muted(False)

    def _set_hall_feed_muted(self, muted: bool) -> bool:
        feed = self._hall_feed
        if feed is None:
            return False
        try:
            from pylibobs._ffi import get_lib  # type: ignore[import-not-found]

            cast(Any, get_lib()).obs_source_set_muted(feed._ptr, muted)
            return True
        except Exception:  # noqa: BLE001 - libobs boundary
            log.warning("could not %s the hall feed", "mute" if muted else "unmute", exc_info=True)
            return False

    def _attach_audio(self) -> None:
        def on_audio(_mix: int, planes: list[bytes], frames: int, ts_ns: int) -> None:
            self._enqueue(frame(KIND_PCM, int(ts_ns), interleave_stereo(planes, frames)))
            if self._on_levels is not None and planes:
                left = array("f")
                left.frombytes(planes[0][:frames * 4])
                power = sum(sample * sample for sample in left)
                with self._mix_lock:
                    self._mix_power += power
                    self._mix_samples += len(left)

        self._audio_cb = self._runtime.ob.add_raw_audio_callback(on_audio, MEETING_MIX_INDEX, channels=2)

    # ── levels for the console's meters: the leveled hall feed and the whole mix ──

    def _start_levels(self) -> None:
        if self._on_levels is None:
            return
        self._levels_stop.clear()
        self._levels_thread = threading.Thread(target=self._levels_loop, name="solin-meeting-levels", daemon=True)
        self._levels_thread.start()

    def _stop_levels(self) -> None:
        self._levels_stop.set()
        thread, self._levels_thread = self._levels_thread, None
        if thread is not None:
            thread.join(1.0)

    def _levels_loop(self) -> None:
        while not self._levels_stop.wait(_LEVELS_INTERVAL_S):
            with self._mix_lock:
                power, samples = self._mix_power, self._mix_samples
                self._mix_power, self._mix_samples = 0.0, 0
            mix_db = 10 * math.log10(power / samples) if samples and power > 0 else float("-inf")
            leveler = self._leveler
            hall_db = leveler.level_db if leveler is not None else float("-inf")
            gain_db = leveler.gain_db if leveler is not None else 0.0
            try:
                cast(Callable[[float, float, float], None], self._on_levels)(hall_db, mix_db, gain_db)
            except Exception:  # noqa: BLE001 - observer boundary
                log.debug("meeting levels observer failed", exc_info=True)

    # ── video ─────────────────────────────────────────────────────────────

    def _start_video(self, request: MeetingOutputRequest) -> None:
        from pylibobs._ffi import ffi, get_lib  # type: ignore[import-not-found]

        ob = self._runtime.ob
        self._video_encoder = ob.VideoEncoder.create("obs_x264", "solin-meeting-video", {
            "rate_control": "CBR", "bitrate": int(request.video_kbps), "keyint_sec": 2,
            "preset": "veryfast", "tune": "zerolatency", "profile": "baseline",
            "x264opts": _X264_OPTS, "repeat_headers": True,
        })
        set_scaled_size(self._video_encoder, request.width, request.height)
        # A null output needs an audio encoder too; its packets are ignored (the
        # bridge encodes the raw meeting mix with FEC).
        self._audio_encoder = ob.AudioEncoder.create("ffmpeg_opus", "solin-meeting-audio", {"bitrate": 64},
                                                     mixer_idx=MEETING_MIX_INDEX)
        output = ob.Output.create("null_output", "solin-meeting")
        output.set_video_encoder(self._video_encoder)
        output.set_audio_encoder(self._audio_encoder, 0)

        @ffi.callback("void(void *, struct encoder_packet *)")
        def on_packet(_param: Any, packet: Any) -> None:
            try:
                if packet.type != 1:
                    return
                data = bytes(ffi.buffer(packet.data, packet.size))
                self._enqueue(frame(KIND_VIDEO, int(packet.sys_dts_usec) * 1000, data))
            except Exception:  # noqa: BLE001 - never raise into libobs
                log.debug("meeting packet callback failed", exc_info=True)

        self._packet_cb = on_packet
        cast(Any, get_lib()).obs_output_add_packet_callback(output._ptr, on_packet, ffi.NULL)
        if not output.start():
            raise RuntimeError("the meeting video output did not start")
        self._output = output

    # ── bridge I/O ────────────────────────────────────────────────────────

    def _enqueue(self, data: bytes) -> None:
        try:
            self._queue.put_nowait(data)
        except queue.Full:
            self.dropped += 1

    def _write_loop(self) -> None:
        process = self._process
        stdin = getattr(process, "stdin", None)
        while stdin is not None:
            item = self._queue.get()
            if item is None:
                break
            try:
                stdin.write(item)
                stdin.flush()
            except (BrokenPipeError, OSError, ValueError):
                break
        try:
            if stdin is not None:
                stdin.close()
        except OSError:
            pass

    def _read_loop(self) -> None:
        process = self._process
        stdout = getattr(process, "stdout", None)
        if stdout is None:
            return
        echo_reports = 0
        last_echo_active: bool | None = None
        for raw in stdout:
            try:
                event = json.loads(raw)
            except (ValueError, TypeError):
                continue
            echo = event.get("echo") if event.get("event") == "stats" else None
            if isinstance(echo, dict):
                # Hall echo cancellation at work: log it when the remotes start/stop talking
                # and once a minute meanwhile (delay found, echo removed).
                active = bool(echo.get("active"))
                echo_reports += 1
                if active != last_echo_active or (active and echo_reports % 12 == 0):
                    log.info("hall echo cancellation: %s", echo)
                last_echo_active = active
            if event.get("event") == "state":
                state = str(event.get("state") or "")
                mapped = {"connected": "live", "connecting": "starting", "reconnecting": "reconnecting",
                          "failed": "failed"}.get(state)
                if mapped:
                    self._set_state(mapped, str(event.get("detail") or ""))
        if self._process is process and process is not None:
            # The bridge exited on its own.
            self._set_state("failed", "the meeting bridge stopped")


def route_media_to_meeting(runtime: Any, source: Any, enabled: bool) -> None:
    """Put a playing media source into the meeting mix (track 6), or take it out.

    Media is normally monitor-only with no mixer tracks (heard in the hall, recorded
    through the speaker loopback). For the meeting it must also be *output* on track
    6 so remote attendees hear it directly, without the hall's echo.
    """

    if source is None:
        return
    try:
        if enabled:
            from pylibobs._ffi import get_lib  # type: ignore[import-not-found]

            cast(Any, get_lib()).obs_source_set_audio_mixers(source._ptr, MEETING_AUDIO_MIXERS)
            runtime.set_source_monitoring(source, MONITORING_MONITOR_AND_OUTPUT)
        else:
            runtime.set_source_monitoring(source, MONITORING_MONITOR_ONLY)
    except Exception:  # noqa: BLE001 - libobs boundary
        log.warning("could not route media audio to the meeting mix", exc_info=True)


def audio_sample_rate() -> int | None:
    """libobs' current mix sample rate, or None when it cannot be read."""

    try:
        from pylibobs._ffi import ffi, get_lib  # type: ignore[import-not-found]

        info = cast(Any, ffi.new("struct obs_audio_info *"))
        if not cast(Any, get_lib()).obs_get_audio_info(info):
            return None
        return int(info.samples_per_sec)
    except Exception:  # noqa: BLE001 - libobs boundary; the check is advisory
        return None


def set_sync_offset(source: Any, delay_ms: int) -> None:
    """Delay a source's audio (the camera reaches libobs later than the mixer's sound)."""

    from pylibobs._ffi import get_lib  # type: ignore[import-not-found]

    try:
        cast(Any, get_lib()).obs_source_set_sync_offset(source._ptr, int(delay_ms) * 1_000_000)
    except Exception:  # noqa: BLE001 - libobs boundary
        log.warning("could not delay the hall feed by %d ms", delay_ms, exc_info=True)


def set_scaled_size(encoder: Any, width: int, height: int) -> None:
    """Scale the meeting encoder without changing the global output size."""

    from pylibobs._ffi import ffi, get_lib  # type: ignore[import-not-found]

    try:
        lib: Any = get_lib()
        fn = getattr(lib, "obs_encoder_set_scaled_size", None)
        if fn is None:
            ffi.cdef("void obs_encoder_set_scaled_size(obs_encoder_t *encoder, uint32_t width, uint32_t height);",
                     override=True)
            fn = lib.obs_encoder_set_scaled_size
        fn(encoder._ptr, int(width), int(height))
    except Exception:  # noqa: BLE001 - fall back to the canvas size
        log.warning("could not scale the meeting encoder to %dx%d", width, height, exc_info=True)
