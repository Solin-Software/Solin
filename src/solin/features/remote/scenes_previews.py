"""Translate authenticated viewport demand into one shared scene feed."""

from math import ceil
from multiprocessing.shared_memory import SharedMemory
from time import monotonic
from uuid import uuid4

from PySide6.QtCore import QBuffer, QIODevice, QObject, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QImage, QImageWriter

from solin.core.media.sidecar.scene_previews import BATCH_SIZE, CELL_BYTES, SIZE, STRIDE
from solin.core.remote_control.media.scene_previews import (
    MAX_PREVIEW_BYTES,
    PreviewKey,
    PreviewProfile,
    RemoteScenePreviewHub,
    ScenePreviewDemand,
)
from solin.core.tasks import Tasks
from solin.features.scenes.presenter import Scenes

_SOURCE_WARMUP_SECONDS = 2.0


def _compress(pixels: bytes, profile: PreviewProfile) -> bytes:
    image = QImage(pixels, *SIZE, STRIDE, QImage.Format.Format_RGB32)
    if profile.size != SIZE:
        image = image.scaled(
            *profile.size, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
    for quality in profile.qualities:
        buffer = QBuffer()
        writer = QImageWriter(buffer, b"jpeg" if profile is PreviewProfile.LAN else b"webp")
        writer.setQuality(quality)
        if (
            buffer.open(QIODevice.OpenModeFlag.WriteOnly)
            and writer.write(image)
            and buffer.size() <= MAX_PREVIEW_BYTES
        ):
            return bytes(buffer.data().data())
    return b""


def _encode(sample: dict, demand: ScenePreviewDemand) -> dict[PreviewKey, bytes]:
    try:
        memory = SharedMemory(name=sample["name"], track=False)
    except FileNotFoundError:
        # A newer configuration or shutdown can retire the slot before dispatch.
        return {}
    try:
        buffer = memory.buf
        if not buffer or not buffer[0]:
            return {}
        try:
            batch = sample["ids"]
            cells = sample["valid"]
            if not (0 < len(cells) == len(batch) <= BATCH_SIZE and set(batch).issubset(demand.scene_ids)):
                return {}
            profiles: dict[str, list[PreviewProfile]] = {}
            for scene_id, profile in demand.variants:
                profiles.setdefault(scene_id, []).append(profile)
            frames = {}
            for index, valid in enumerate(cells):
                offset = 1 + index * CELL_BYTES
                pixels = bytes(buffer[offset : offset + CELL_BYTES]) if valid else b""
                scene_id = batch[index]
                for profile in profiles[scene_id]:
                    frames[scene_id, profile] = (
                        _compress(pixels, profile) if len(pixels) == CELL_BYTES else b""
                    )
            return frames
        finally:
            buffer[0] = 0
    finally:
        memory.close()


class ScenePreviews(QObject):
    _changed = Signal()

    def __init__(self, scenes: Scenes, parent: QObject):
        super().__init__(parent)
        self._scenes = scenes
        self.tasks = Tasks(self, concurrency=1)
        self._demand = ScenePreviewDemand()
        self._token = ""
        self._warming: dict[str, float] = {}
        self._refresh = QTimer(self)
        self._refresh.setSingleShot(True)
        self._refresh.setTimerType(Qt.TimerType.PreciseTimer)
        self._refresh.timeout.connect(self._sync)
        self.hub = RemoteScenePreviewHub(self._changed.emit)
        self._changed.connect(self._sync, Qt.ConnectionType.QueuedConnection)
        scenes.previewReady.connect(self._sample)

    @Slot()
    def _sync(self) -> None:
        demand = self.hub.take_demand()
        self._refresh.stop()
        if demand.wake_at is not None:
            self._refresh.start(max(1, ceil((demand.wake_at - monotonic()) * 1000)))
        if self._demand != demand:
            self.tasks.close()
            self._demand = demand
            scene_ids = demand.scene_ids
            self._warming = {key: self._warming[key] for key in scene_ids if key in self._warming}
            self._token = uuid4().hex if scene_ids else ""
            self._scenes.set_previews(self._token, scene_ids)

    @Slot(dict)
    def _sample(self, sample: dict) -> None:
        if self._token and sample["token"] == self._token:
            demand = self._demand
            hub = self.hub
            # A newly attached camera can report no pixels until its first video frame.
            # Keep its feed alive briefly, without delaying other cards or caching a startup miss.
            warming = set()
            if demand.internet:
                now = monotonic()
                for key, valid in zip(sample["ids"], sample["valid"], strict=False):
                    if not valid and now < self._warming.setdefault(key, now + _SOURCE_WARMUP_SECONDS):
                        warming.add(key)

            def publish(_):
                frames = _encode(sample, demand)
                if warming:
                    frames = {key: data for key, data in frames.items() if key[0] not in warming}
                hub.publish(demand.generation, frames)

            self.tasks.start(publish, lambda _: None)

    def stop(self) -> None:
        self.hub.stop()
        self._sync()
