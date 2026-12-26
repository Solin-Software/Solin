"""Encode the main mix independently of the shared canvas and projection surfaces."""

import logging
from concurrent.futures import Future, InvalidStateError
from contextlib import ExitStack, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ...recording import VIDEO_PROFILES
from ..runtime import Runtime, hardware_encode
from .mp4 import require_finalized

MIX_INDEX = 0
_HARDWARE = ("obs_nvenc_h264_tex", "obs_qsv11", "h264_texture_amf", "ffmpeg_vaapi")


def _settings(encoder: str, height: int) -> dict[str, object]:
    target, maximum = VIDEO_PROFILES[height]
    if encoder == "obs_x264":
        return dict(
            rate_control="CRF",
            crf=23,
            profile="high",
            keyint_sec=2,
            preset="veryfast" if height == 1080 else "faster",
            x264opts=f"vbv-maxrate={maximum} vbv-bufsize={maximum * 3}",
        )
    settings: dict[str, object] = dict(rate_control="VBR", bitrate=target, keyint_sec=2, profile="high")
    if encoder == "ffmpeg_vaapi":
        settings.update(profile=100, maxrate=maximum)
    elif encoder == "h264_texture_amf":
        settings["preset"] = "quality"  # AMF derives peak bitrate from the target.
    else:
        settings["max_bitrate"] = maximum
    return settings


def _observe(runtime: Runtime, output: Any, result: Future[int | None]) -> Any:
    # pylibobs.Output.connect_signal discards calldata, including the muxer's status.
    lib, ffi = runtime.lib, runtime.ffi
    handler = lib.obs_output_get_signal_handler(output._ptr)
    if handler == ffi.NULL:
        raise RuntimeError("Missing output signal handler")

    @ffi.callback("void(void *, calldata_t *)")
    def stopped(_data: Any, params: Any) -> None:
        value = ffi.new("long long *")
        found = lib.calldata_get_data(params, b"code", value, ffi.sizeof("long long"))
        with suppress(InvalidStateError):  # Preserve the first terminal result.
            result.set_result(int(value[0]) if found else None)

    lib.signal_handler_connect(handler, b"stop", stopped, ffi.NULL)
    return stopped


@dataclass(slots=True)
class Output:
    native: Any
    path: Path
    result: Future[int | None]
    observer: Any  # Pin the CFFI trampoline through native release, including forced stop.
    lifetime: ExitStack

    def check(self) -> None:
        if self.result.done() or not self.native.active:
            raise OSError("Recording ended unexpectedly")

    def finish(self) -> None:
        try:
            self.check()
            self.native.stop(wait=True, timeout=10.0)
        finally:
            self.lifetime.close()
        if not self.result.done() or self.result.result() != 0:
            raise OSError("Recording muxer did not confirm success")
        # OBS signals stop before the buffered writer has closed the file.
        require_finalized(self.path)


def _start(runtime: Runtime, path: Path, height: int, encoder: str) -> Output:
    ob, lib = runtime.ob, runtime.lib
    with ExitStack() as stack:
        video = ob.VideoEncoder.create(encoder, "solin-rec-video", _settings(encoder, height))
        stack.callback(video.release)
        runtime.limit_frame_rate(video)
        width = height * 16 // 9
        lib.obs_encoder_set_scaled_size(video._ptr, width, height)
        lib.obs_encoder_set_gpu_scale_type(video._ptr, int(ob.ScaleType.LANCZOS))
        if (lib.obs_encoder_get_width(video._ptr), lib.obs_encoder_get_height(video._ptr)) != (width, height):
            raise RuntimeError("Encoder rejected the recording size")

        audio = ob.AudioEncoder.create("ffmpeg_aac", "solin-rec-audio", {"bitrate": 128}, mixer_idx=MIX_INDEX)
        stack.callback(audio.release)
        output = ob.Output.create("mp4_output", "solin-recording", {"path": str(path)})
        stack.callback(output.release)
        output.set_video_encoder(video)
        output.set_audio_encoder(audio, 0)
        result: Future[int | None] = Future()
        observer = _observe(runtime, output, result)
        if not output.start():
            raise RuntimeError("Cannot start recording output")
        return Output(output, path, result, observer, stack.pop_all())


def start_output(runtime: Runtime, path: Path, height: int) -> Output:
    # The staged runtime deliberately excludes the external FFmpeg mux helper.
    encoders = set(runtime.ob.enum_encoder_types())
    if "mp4_output" not in runtime.ob.enum_output_types() or "ffmpeg_aac" not in encoders:
        raise RuntimeError("Missing MP4 output or AAC encoder")
    candidates = (*_HARDWARE, "obs_x264") if hardware_encode() else ("obs_x264",)
    for encoder in candidates:
        if encoder in encoders:
            try:
                return _start(runtime, path, height, encoder)
            except Exception:  # noqa: BLE001 - hardware may register but fail at initialization
                logging.warning("Could not start recording with %s", encoder, exc_info=True)
                if path.exists() and path.stat().st_size:
                    raise  # Never overwrite partial media.
    raise RuntimeError("No usable recording encoder")
