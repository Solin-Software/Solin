"""Worker-owned Program publisher. No editor, preview or projection surface is sampled."""

import logging
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass
from threading import Event
from time import monotonic
from typing import Any

from ..protocol import HallAudio, MeetingOutputSettings
from .hall_leveler import TICK_S, HallLeveler
from .meeting_bridge import Bridge, publish_command
from .meeting_mix import MIX_INDEX, HallFeedGate, MediaLane, connect_media
from .runtime import Runtime

_INPUTS = ("wasapi_input_capture", "coreaudio_input_capture", "pulse_input_capture", "alsa_input_capture")
_HALL_CHANNEL = 3  # Program occupies 0, recording owns 1 and 2.
_LEVEL_INTERVAL = 0.25


@dataclass(frozen=True)
class MeetingReply:
    message: dict


def start_video(runtime: Runtime, stack: ExitStack, request: MeetingOutputSettings, bridge: Bridge) -> Any:
    ob, lib, ffi = runtime.ob, runtime.lib, runtime.ffi
    video = ob.VideoEncoder.create(
        "obs_x264",
        "solin-meeting-video",
        dict(
            rate_control="CBR",
            bitrate=request.video_kbps,
            keyint_sec=2,
            preset="veryfast",
            tune="zerolatency",
            profile="baseline",
            x264opts="bframes=0 scenecut=0",
            repeat_headers=True,
        ),
    )
    stack.callback(video.release)
    runtime.limit_frame_rate(video)
    lib.obs_encoder_set_scaled_size(video._ptr, request.width, request.height)
    if (lib.obs_encoder_get_width(video._ptr), lib.obs_encoder_get_height(video._ptr)) != (
        request.width,
        request.height,
    ):
        raise RuntimeError("Encoder rejected meeting dimensions")
    # null_output requires audio. The bridge itself encodes raw PCM with Opus FEC.
    audio = ob.AudioEncoder.create("ffmpeg_opus", "solin-meeting-audio", {"bitrate": 64}, mixer_idx=MIX_INDEX)
    stack.callback(audio.release)
    output = ob.Output.create("null_output", "solin-meeting")
    stack.callback(output.release)
    output.set_video_encoder(video)
    output.set_audio_encoder(audio, 0)

    @ffi.callback("void(void *, struct encoder_packet *)")
    def packet(_data: Any, value: Any) -> None:
        # The binding's dict callback omits sys_dts_usec. Only this clock matches PCM.
        if value.type == 1:
            bridge.video(int(value.sys_dts_usec) * 1000, bytes(ffi.buffer(value.data, value.size)))

    lib.obs_output_add_packet_callback(output._ptr, packet, ffi.NULL)
    stack.callback(lib.obs_output_remove_packet_callback, output._ptr, packet, ffi.NULL)
    if not output.start():
        raise RuntimeError("Cannot start Program encoder")
    stack.callback(output.stop, wait=True, timeout=1.0)
    return output


class _Hall:
    def __init__(self, runtime: Runtime, stack: ExitStack, request: MeetingOutputSettings, playing: bool):
        registered = runtime.ob.enum_source_types()
        kind = next((kind for kind in _INPUTS if kind in registered), None)
        if not kind:
            raise RuntimeError("Hall capture unavailable")
        self._audio = request.audio()
        device = self._audio.device or "default"
        self._lib = runtime.lib
        self._feed = runtime.ob.Source.create_private(kind, "solin-hall-feed", {"device_id": device})
        stack.callback(self._feed.release)
        self._feed.audio_mixers = 1 << MIX_INDEX
        self._lib.obs_source_set_sync_offset(self._feed._ptr, request.hall_feed_delay_ms * 1_000_000)
        self.leveler = HallLeveler(runtime.ob, self._feed, request.hall_level, stack)
        self.gate = HallFeedGate(request.hall_feed_delay_ms)
        self.update(playing, monotonic())
        self._lib.obs_set_output_source(_HALL_CHANNEL, self._feed._ptr)
        stack.callback(self._lib.obs_set_output_source, _HALL_CHANNEL, runtime.ffi.NULL)

    def adjust(self, audio: HallAudio, bridge: Bridge) -> None:
        previous = self._audio
        if audio.device != previous.device:
            self._feed.update({"device_id": audio.device or "default"})
        if audio.level != previous.level or audio.device != previous.device:
            self.leveler.set_level(audio.level)
        if audio.delay_ms != previous.delay_ms:
            self.gate.set_delay(audio.delay_ms)
            self._lib.obs_source_set_sync_offset(self._feed._ptr, audio.delay_ms * 1_000_000)
            bridge.set_echo_delay(audio.delay_ms)
        self._audio = audio

    def update(self, playing: bool, now: float) -> None:
        before = self.gate.muted
        if self.gate.update(playing, now) != before:
            self._lib.obs_source_set_muted(self._feed._ptr, self.gate.muted)


class MeetingCommands:
    """One worker serializes teardown and replacement. Gate edges wake it immediately."""

    def __init__(self, runtime: Runtime, deliver: Callable[[MeetingReply], None]) -> None:
        self._runtime = runtime
        self._deliver = deliver
        self._changed = Event()
        self.foreground = MediaLane(self._changed)
        self.background = MediaLane(self._changed)
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="meeting-output")
        self._serial = 0
        self._stop = Event()
        self._audio: deque[HallAudio] = deque(maxlen=1)

    def submit(self, command: dict) -> None:
        serial = command.get("serial")
        if type(serial) is not int:
            return
        if command.get("operation") == "audio":
            if serial == self._serial and not self._stop.is_set():
                try:
                    audio = HallAudio(**command["audio"])
                except (KeyError, TypeError, ValueError):
                    logging.warning("Invalid hall audio update")
                    return
                self._audio.append(audio)
                self._changed.set()
            return
        if serial <= self._serial:
            return
        self._serial = serial
        self._stop.set()
        self._changed.set()
        self._stop = Event()
        # Each worker sees only the latest edit for its own publisher.
        self._audio = deque(maxlen=1)
        self._worker.submit(self._apply, serial, command, self._stop, self._audio)

    def close(self) -> None:
        self._stop.set()
        self._changed.set()
        self._worker.shutdown(cancel_futures=True)

    def _apply(self, serial: int, command: dict, stop: Event, audio: deque[HallAudio]) -> None:
        def state(value: str) -> None:
            if not stop.is_set():
                self._deliver(MeetingReply(dict(type="meeting_state", serial=serial, state=value)))

        if stop.is_set():
            return
        if command.get("operation") == "stop":
            state("idle")
            return
        try:
            if command.get("operation") != "start":
                raise ValueError("Invalid publisher operation")
            request = MeetingOutputSettings(**command["settings"])
            args = publish_command(request)
            state("starting")
            with ExitStack() as stack:
                runtime = self._runtime
                capture = request.hall_feed_mode != "none"
                connect_media(runtime, stack, (self.foreground, self.background), capture)
                hall = _Hall(runtime, stack, request, self._playing(monotonic())) if capture else None
                if stop.is_set():
                    return
                bridge = Bridge(self._changed, state)
                bridge.start(args)
                stack.callback(bridge.close)
                handle = runtime.ob.add_raw_audio_callback(bridge.audio, MIX_INDEX, channels=2)
                stack.callback(runtime.ob.remove_raw_audio_callback, handle, MIX_INDEX)
                video = None if request.audio_only else start_video(runtime, stack, request, bridge)
                self._watch(serial, stop, bridge, hall, video, audio)
        except Exception as exc:  # noqa: BLE001 - native failures must not leak credentials
            logging.warning("Meeting publisher failed (%s)", type(exc).__name__)
            state("failed")

    def _playing(self, now: float) -> bool:
        return self.foreground.playing(now) or self.background.playing(now)

    def _watch(
        self,
        serial: int,
        stop: Event,
        bridge: Bridge,
        hall: _Hall | None,
        video: Any,
        audio: deque[HallAudio],
    ) -> None:
        now = monotonic()
        levels_due = now + _LEVEL_INTERVAL
        tick_due = now + TICK_S
        while True:
            self._changed.clear()
            if stop.is_set():
                return
            if self.foreground.failed or self.background.failed:
                raise RuntimeError("Cannot route meeting audio")
            if bridge.failed or (video is not None and not video.active):
                raise RuntimeError("Meeting publisher disconnected")
            now = monotonic()
            if hall:
                if audio:
                    hall.adjust(audio.pop(), bridge)
                hall.update(self._playing(now), now)
                if now >= tick_due:
                    hall.leveler.tick(hall.gate.muted)
                    tick_due = now + TICK_S
            if now >= levels_due:
                self._deliver(
                    MeetingReply(
                        dict(
                            type="meeting_levels",
                            serial=serial,
                            hall=max(-100.0, hall.leveler.level_db) if hall else -100.0,
                            program=max(-100.0, bridge.level()),
                            gain=hall.leveler.gain_db if hall else 0.0,
                        )
                    )
                )
                levels_due = now + _LEVEL_INTERVAL
            self._changed.wait((min(tick_due, levels_due) if hall else levels_due) - now)
