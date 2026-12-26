"""Worker-owned Program recording. The caller reserves and publishes the temporary file."""

from contextlib import ExitStack
from pathlib import Path

from ...recording import VIDEO_PROFILES
from ..runtime import Runtime
from .audio import captures
from .output import Output, start_output


class RecordingError(RuntimeError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class Recorder:
    def __init__(self, runtime: Runtime):
        self._runtime = runtime
        self._audio = captures(runtime)
        self._output: Output | None = None

    @property
    def active(self) -> bool:
        return self._output is not None

    @property
    def frames(self) -> int:
        return self._output.native.total_frames if self._output else 0

    @property
    def warnings(self) -> dict[str, str]:
        return {key: slot.warning for key, slot in self._audio.items()}

    def devices(self) -> dict[str, list[dict[str, str]]]:
        return {key: slot.devices() for key, slot in self._audio.items()}

    def _select(self, microphone: dict, system_audio: dict) -> None:
        self._audio["microphone"].select(microphone)
        self._audio["system_audio"].select(system_audio)

    def set_audio(self, microphone: dict, system_audio: dict) -> dict[str, str]:
        if self.active:
            self._select(microphone, system_audio)
        return self.warnings

    def _clear(self) -> None:
        with ExitStack() as stack:
            for slot in self._audio.values():
                stack.callback(slot.close)

    def start(self, path: str, resolution: int, microphone: dict, system_audio: dict) -> None:
        if self.active:
            raise RecordingError("recording_busy")
        if type(resolution) is not int or resolution not in VIDEO_PROFILES:
            raise RecordingError("recording_video_format_unsupported")
        try:
            target = Path(path)
            if (
                not target.is_absolute()
                or target.suffix.lower() != ".mp4"
                or target.exists(follow_symlinks=False)
            ):
                raise ValueError("Expected an unused absolute MP4 staging path")
            with ExitStack() as rollback:
                rollback.callback(self._clear)
                self._select(microphone, system_audio)
                self._output = start_output(self._runtime, target, resolution)
                rollback.pop_all()
        except Exception as exc:  # noqa: BLE001 - normalize native startup failures
            raise RecordingError("recording_start_failed") from exc

    def poll(self) -> dict[str, str]:
        """Report warning changes only. Unexpected termination retires the output."""
        if self._output is None:
            return {}
        try:
            self._output.check()
        except Exception:  # noqa: BLE001 - release a failed native output
            self.stop()
            raise RecordingError("recording_stop_failed") from None
        before = self.warnings
        for slot in self._audio.values():
            slot.poll()
        return self.warnings if self.warnings != before else {}

    def stop(self) -> None:
        output, self._output = self._output, None
        if output is None:
            return
        try:
            try:
                output.finish()
            finally:
                self._clear()
        except Exception as exc:  # noqa: BLE001 - partial files belong to the caller
            raise RecordingError("recording_stop_failed") from exc

    def close(self) -> None:
        self.stop()
