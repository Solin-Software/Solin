"""Compact H.264/AAC Program recording with independent encoder scaling.

Hardware encoders use bounded VBR; the x264 fallback uses CRF with a VBV ceiling.
Only the recording encoder is scaled, leaving the shared Program mix unchanged.

Audio track: the audio encoder binds mix track 1 (``RECORDING_MIX_INDEX``), which
carries the microphone and system-audio captures (see ``libobs_audio_sources``).
Media sources are monitor-only with no mixer tracks, so media is heard in the
recording through the system-audio capture alone, never twice.
"""

from __future__ import annotations

import logging
import os
from concurrent.futures import Future, InvalidStateError
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from solin.core.media.mp4 import require_finalized_mp4
from solin.core.media.obs_runtime import RECORDING_MIX_INDEX
from solin.core.scenes.recording import DEFAULT_RECORDING_RESOLUTION, recording_staging_path
from solin.core.storage.binary_files import move_file_exclusive

log = logging.getLogger(__name__)

# Recording muxers, in order of preference. ``mp4_output`` is OBS' modern
# in-process hybrid-MP4 muxer (30.2+): it writes the container directly, needs no
# external helper binary, and finalizes a playable file even after a crash.
# ``ffmpeg_muxer`` is the classic muxer — robust where the ``obs-ffmpeg-mux``
# helper executable ships, but it spawns that helper (unavailable in some
# libobs distributions), so it is only a fallback here.
_OUTPUT_KINDS = ("mp4_output", "ffmpeg_muxer")

# Hardware H.264 encoders in preference order, then the universal CPU encoder as
# the final fallback. Recording tries each *registered* candidate in turn and
# drops to the next on any create/start failure, so a box without working
# hardware encode still records via x264. Only encoders the runtime actually
# loaded (``enum_encoder_types``) are attempted.
_HW_VIDEO_ENCODERS = (
    "obs_nvenc_h264_tex",  # NVIDIA NVENC (texture input, modern OBS)
    "jim_nvenc",           # NVIDIA NVENC (older id)
    "obs_qsv11",           # Intel Quick Sync
    "h264_texture_amf",    # AMD AMF
    "ffmpeg_vaapi",        # generic VAAPI (Linux)
)
_CPU_VIDEO_ENCODER = "obs_x264"
_AUDIO_ENCODER = "ffmpeg_aac"
_AUDIO_BITRATE = 128
_MUXER_STOP_TIMEOUT = 10.0
_OBS_OUTPUT_SUCCESS = 0


@dataclass(frozen=True, slots=True)
class _RecordingProfile:
    bitrate: int
    maximum_bitrate: int


# Kilobits/second at 30 FPS. CRF can spend far less on a static speaker/slide;
# the ceiling leaves headroom for movement without unbounded recording sizes.
_PROFILES = {
    360: _RecordingProfile(500, 900),
    540: _RecordingProfile(900, 1600),
    720: _RecordingProfile(1500, 2500),
    1080: _RecordingProfile(3000, 5000),
}


def _video_settings(encoder_id: str, height: int, fps: int) -> dict[str, object]:
    profile = _PROFILES[height]
    multiplier = max(1.0, fps / 30)
    bitrate = round(profile.bitrate * multiplier)
    maximum = round(profile.maximum_bitrate * multiplier)
    if encoder_id == _CPU_VIDEO_ENCODER:
        return {
            "rate_control": "CRF", "crf": 23, "profile": "high",
            "preset": "veryfast" if height == 1080 else "faster",
            "keyint_sec": 2,
            "x264opts": f"vbv-maxrate={maximum} vbv-bufsize={maximum * 3}",
        }
    settings: dict[str, object] = {
        "rate_control": "VBR", "bitrate": bitrate, "keyint_sec": 2,
    }
    if encoder_id == "ffmpeg_vaapi":
        # VAAPI uses FFmpeg's numeric H.264 profile and its own ceiling key.
        settings.update(profile=100, maxrate=maximum)
    else:
        settings["profile"] = "high"
        if encoder_id == "h264_texture_amf":
            # AMF's VBR implementation derives its peak as 1.5 * bitrate.
            settings["preset"] = "quality"
        else:
            settings["max_bitrate"] = maximum
    return settings


def _hw_encode_enabled() -> bool:
    """Whether to try hardware video encoders for recording (on by default).

    Set ``SOLIN_RECORD_HW_ENCODE=0`` to force the CPU encoder (x264) — e.g. a box
    whose hardware encoder is present but produces bad files. Even with hardware
    enabled, recording always falls back to x264 when no HW encoder can start.
    """
    flag = os.environ.get("SOLIN_RECORD_HW_ENCODE", "1").strip().lower()
    return flag not in ("0", "false", "off", "no")


class LibobsRecorder:
    """Owns a libobs recording output + its encoders."""

    def __init__(self, runtime: Any) -> None:
        self._runtime = runtime
        self._output: Any = None
        self._video_encoder: Any = None
        self._audio_encoder: Any = None
        self._path = ""
        self._staging: Path | None = None
        self._stop_observation: tuple[Future[int | None], object] | None = None

    @property
    def active(self) -> bool:
        return self._output is not None

    @property
    def ended(self) -> bool:
        observation = self._stop_observation
        return observation is not None and observation[0].done() and not self._output.active

    @property
    def path(self) -> str:
        return self._path

    def start(
        self, path: str, *,
        width: int = DEFAULT_RECORDING_RESOLUTION * 16 // 9,
        height: int = DEFAULT_RECORDING_RESOLUTION,
        request_id: str | None = None,
    ) -> bool:
        if self._output is not None:
            return False  # already recording
        if (
            type(width) is not int or type(height) is not int
            or height not in _PROFILES or width != height * 16 // 9
        ):
            return False
        ob = self._runtime.ob
        output_kind = self._select_output_kind(ob.enum_output_types())
        if output_kind is None:
            log.warning(
                "no recording muxer is available (looked for %s)",
                ", ".join(_OUTPUT_KINDS),
            )
            return False
        candidates = self._video_encoder_candidates(ob.enum_encoder_types())
        destination = Path(path)
        staging = recording_staging_path(destination, request_id or uuid4().hex)
        try:
            if destination.exists(follow_symlinks=False):
                return False
            staging.parent.mkdir(mode=0o700)
        except OSError:
            log.warning("Could not reserve the recording workspace for %r", path, exc_info=True)
            return False
        try:
            for encoder_id in candidates:
                if self._try_start(ob, output_kind, encoder_id, str(staging), width, height):
                    self._path = path
                    self._staging = staging
                    log.info("recording started with the %s video encoder", encoder_id)
                    return True
        finally:
            if not self.active:
                try:
                    if staging.exists() and staging.stat().st_size == 0:
                        staging.unlink()
                    if not staging.exists():
                        staging.parent.rmdir()
                except OSError:
                    log.warning("Could not clean the recording workspace for %r", path, exc_info=True)
        log.warning("Could not start recording to %r with any encoder", path)
        return False

    def _try_start(
        self,
        ob: Any,
        output_kind: str,
        video_encoder_id: str,
        path: str,
        width: int,
        height: int,
    ) -> bool:
        """Attempt one full recording start with ``video_encoder_id``.

        Returns True and records on success; on any failure (encoder create,
        output create/bind, or ``output.start()`` returning False) it releases
        whatever it made and returns False so the caller tries the next
        candidate — this is the hardware→software fallback.
        """
        video_encoder = audio_encoder = output = None
        stop_result: Future[int | None] = Future()

        def stopped(code: int | None) -> None:
            try:
                stop_result.set_result(code)
            except InvalidStateError:
                pass  # Keep the first terminal result for this output.

        try:
            video_encoder = ob.VideoEncoder.create(
                video_encoder_id, "solin-rec-video",
                _video_settings(video_encoder_id, height, self._runtime.video.fps),
            )
            self._runtime.scale_video_encoder(video_encoder, width=width, height=height)
            audio_encoder = ob.AudioEncoder.create(
                _AUDIO_ENCODER, "solin-rec-audio", {"bitrate": _AUDIO_BITRATE},
                mixer_idx=RECORDING_MIX_INDEX,
            )
            output = ob.Output.create(output_kind, "solin-recording", {"path": path})
            output.set_video_encoder(video_encoder)
            output.set_audio_encoder(audio_encoder, 0)
            stop_observer = self._runtime.observe_recording_stop(output, stopped)
            if not output.start():
                raise RuntimeError("recording output.start() returned False")
        except Exception as exc:  # noqa: BLE001 - encoder/output/libobs boundary
            # Expected on boxes without this hardware encoder — fall back quietly.
            log.info(
                "recording video encoder %r unavailable (%s); trying the next",
                video_encoder_id, type(exc).__name__,
            )
            log.debug("recording encoder %r failure detail", video_encoder_id, exc_info=True)
            for obj in (output, video_encoder, audio_encoder):
                if obj is not None:
                    try:
                        obj.release()
                    except Exception:  # noqa: BLE001 - best-effort cleanup
                        log.debug("recording cleanup release errored", exc_info=True)
            return False
        self._output = output
        self._video_encoder = video_encoder
        self._audio_encoder = audio_encoder
        self._stop_observation = (stop_result, stop_observer)
        return True

    @staticmethod
    def _select_output_kind(available: Any) -> str | None:
        registered = set(available)
        for kind in _OUTPUT_KINDS:
            if kind in registered:
                return kind
        return None

    @staticmethod
    def _video_encoder_candidates(available: Any) -> list[str]:
        """Registered hardware encoders (preferred) then x264 as the last resort."""
        registered = set(available)
        ordered: list[str] = []
        if _hw_encode_enabled():
            ordered = [enc for enc in _HW_VIDEO_ENCODERS if enc in registered]
        ordered.append(_CPU_VIDEO_ENCODER)  # universal CPU fallback, always last
        return ordered

    def stop(self) -> None:
        output = self._output
        if output is None:
            return
        destination = Path(self._path)
        staging = self._staging
        observation = self._stop_observation
        assert staging is not None and observation is not None
        result, _stop_observer = observation
        try:
            if not result.done():
                output.stop(wait=True, timeout=_MUXER_STOP_TIMEOUT)
        except Exception as error:  # noqa: BLE001 - libobs boundary
            raise OSError("Could not finalize the recording muxer") from error
        finally:
            # pylibobs force-stops an output still active after the graceful
            # timeout. That native stop can produce the first terminal signal.
            output_released = self._release()
        if not output_released:
            raise OSError("Could not release the recording muxer")
        if not result.done():
            raise OSError("The recording muxer did not report a stop result")
        code = result.result()
        if code != _OBS_OUTPUT_SUCCESS:
            raise OSError(f"The recording muxer did not report success (stop code: {code})")
        # OBS can signal success before its buffered writer flushes the file.
        require_finalized_mp4(staging)
        if move_file_exclusive(staging, destination):
            try:
                staging.parent.rmdir()
            except OSError:
                log.warning("Could not remove the recording workspace for %s", destination, exc_info=True)

    def _release(self) -> bool:
        self._path = ""
        self._staging = None
        output_released = True
        for attr in ("_output", "_video_encoder", "_audio_encoder"):
            obj = getattr(self, attr, None)
            setattr(self, attr, None)
            if obj is not None:
                try:
                    obj.release()
                except Exception:  # noqa: BLE001 - libobs boundary
                    log.debug("%s release errored", attr, exc_info=True)
                    if attr == "_output":
                        output_released = False
        self._stop_observation = None
        return output_released
