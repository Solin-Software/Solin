"""Deterministic transport boundary for interaction and profile tests."""

import wave
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from PySide6.QtCore import QObject, QUrl, Signal
from PySide6.QtGui import QImage

from solin.core.media.catalog import MediaCatalog
from solin.core.media.engine import SurfaceSession, TrimChannel
from solin.core.media.framing import ImageTransform
from solin.features.playback.presenter import Playback
from solin.features.playback.queue import Track
from tests.support.signals import wait_for_signal


def audio_file(path: Path) -> QUrl:
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 2, 8000, 0, "NONE", ""))
        stream.writeframes(bytes(16000))
    return QUrl.fromLocalFile(str(path))


def tracks(count: int) -> tuple[Track, ...]:
    return tuple(Track(str(i), f"{i}.wav", f"Track {i}", 10000, "audio") for i in range(count))


def start_playback(player: Playback, count: int = 1, index: int = 0) -> None:
    player.request(tracks(count), str(index))
    wait_for_signal(player.trackChanged)


class TrimTransport(TrimChannel):
    def __init__(self, parent: QObject):
        super().__init__(parent)
        self.commands: list[dict] = []
        self.requested.connect(self.commands.append)

    @property
    def epoch(self) -> int:
        return self.commands[-1]["epoch"]

    def report(self, state: str, *, epoch: int | None = None, video: bool = False, position: int = 0) -> None:
        self.receive(
            dict(
                type="trim_state",
                state=state,
                epoch=self.epoch if epoch is None else epoch,
                position=position,
                duration=10000,
                videoWidth=640 if video else 0,
                videoHeight=360 if video else 0,
            )
        )


class Transport(QObject):
    backgroundChanged = Signal(int, str)
    stateChanged = Signal(dict)
    previewFailed = Signal(int, str)
    sceneEvent = Signal(dict)
    editorFailed = Signal(str)
    idleApplied = Signal(int, str)
    meetingOutputState = Signal(str)
    meetingLevels = Signal(float, float, float)
    idleFailed = Signal(int, str)
    outputFailed = Signal(int, str, str)
    finished = Signal()

    def __init__(self, parent: QObject, *, downloads: MediaCatalog | None = None):
        super().__init__(parent)
        self.downloads = downloads
        self.commands: list[dict] = []
        self.background_commands: list[dict] = []
        self.running = False
        self.closing = False
        self.epoch = 0

        self.trim = TrimTransport(self)
        self.surfaces = SurfaceSession(self)

    def start_meeting_output(self, settings: object) -> None:
        self.commands.append(dict(action="meeting", operation="start", settings=settings))

    def adjust_meeting_audio(self, audio: object) -> None:
        self.commands.append(dict(action="meeting", operation="audio", audio=audio))

    def stop_meeting_output(self) -> None:
        self.commands.append(dict(action="meeting", operation="stop"))

    def background_open(
        self, serial: int, path: str, volume: float, muted: bool, *, fade_ms: int | None = None
    ) -> None:
        self.background_commands.append(
            dict(action="open", serial=serial, path=path, volume=volume, muted=muted, fade_ms=fade_ms)
        )

    def background_volume(self, serial: int, volume: float) -> None:
        self.background_commands.append(dict(action="volume", serial=serial, volume=volume))

    def background_mute(self, serial: int, muted: bool) -> None:
        self.background_commands.append(dict(action="mute", serial=serial, muted=muted))

    def background_stop(self, serial: int, fade_ms: int) -> None:
        self.background_commands.append(dict(action="stop", serial=serial, fade_ms=fade_ms))

    def set_idle(self, revision: int, path: str, kind: str) -> None:
        self.idleApplied.emit(revision, "")

    def open(
        self,
        epoch: int,
        path: str,
        volume: float,
        rate: float,
        *,
        start_paused: bool = False,
        monitor_audio: bool = False,
        start_trim_ticks: int = 0,
        end_trim_ticks: int = 0,
        base_duration_ticks: int = 0,
        checksum: str = "",
    ) -> None:
        self.running = True
        self.epoch = epoch
        self.command(
            epoch,
            "open",
            path=path,
            volume=volume,
            rate=rate,
            startPaused=start_paused,
            monitorAudio=monitor_audio,
            startTrimTicks=start_trim_ticks,
            endTrimTicks=end_trim_ticks,
            baseDurationTicks=base_duration_ticks,
            checksum=checksum,
        )

    frameSubmitted = Signal(int, QImage)

    def open_content(self, epoch: int, *, framing: ImageTransform | None = None) -> None:
        self.running = True
        self.epoch = epoch
        self.command(epoch, "open_content", framing=framing)

    def submit_frame(self, epoch: int, image: QImage) -> None:
        self.frameSubmitted.emit(epoch, image)

    def command(self, epoch: int, action: str, **fields: object) -> None:
        self.commands.append(dict(epoch=epoch, action=action, **fields))

    def report(
        self,
        state: str,
        *,
        epoch: int | None = None,
        video: bool = False,
        position: int = 0,
        silent: bool = False,
    ) -> None:
        self.stateChanged.emit(
            dict(
                state=state,
                audioSilent=silent,
                epoch=epoch if epoch is not None else self.epoch,
                position=position,
                duration=10000,
                videoWidth=640 if video else 0,
                videoHeight=360 if video else 0,
                error="runtime" if state == "error" else "",
            )
        )

    def shutdown(self) -> None:
        self.closing = True
        if not self.running:
            self.finished.emit()

    def wait_for_shutdown(self) -> None:
        self.finish()

    def finish(self) -> None:
        self.running = False
        self.finished.emit()


def simulate_playback(case: TestCase) -> None:
    case.enterContext(patch("solin.features.playback.service.PlaybackEngine", Transport))
