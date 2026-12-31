"""One pinned page per profile. Only the publisher that owns the current epoch may replace it."""

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Property, QObject, QRectF, QSize, QTimer, Signal, Slot
from PySide6.QtGui import QImage
from PySide6.QtQuick import QQuickItem
from sideview.quick import SideViewFrameOutput

from solin.core.projection import ProjectionGeometry
from solin.core.tasks import Tasks

from .document import page_script, parse_targets
from .media import BrowserMedia
from .pointer import ControlTap
from .urls import jw_url, resolve_address, wol_url

if TYPE_CHECKING:
    from ..profiles.session import ProfileSession


class Browser(QObject):
    pinChanged = Signal()
    captureFailed = Signal()

    def __init__(self, session: "ProfileSession", directory: Path, geometry: ProjectionGeometry):
        super().__init__(session)
        self._directory = str(directory)
        self._profile = session.profile_id
        self._geometry = geometry
        self._player = session.player
        self.tasks = Tasks(self)
        self._media = BrowserMedia(session, self.tasks)
        self._control = ControlTap(self)
        self._media.imageReady.connect(self._still)
        self._output = SideViewFrameOutput(self)
        self._output.frameChanged.connect(self._frame)
        self._player.trackChanged.connect(self._track_changed)
        self._player.stateChanged.connect(self._state_changed)
        self._deadline = QTimer(self, interval=8000, singleShot=True)
        self._deadline.timeout.connect(self.captureError)
        self._pin = ""
        self._title = ""
        self._generation = 0
        self._epoch = 0
        self._paused = False
        self._switching = False
        self._closed = False

    @Property(QObject, constant=True)
    def controlTap(self) -> ControlTap:
        return self._control

    @Property(QObject, constant=True)
    def media(self) -> BrowserMedia:
        return self._media

    @Property(str, constant=True)
    def sessionId(self) -> str:
        return self._profile

    @Property(str, constant=True)
    def sessionRoot(self) -> str:
        return self._directory

    @Property(str, notify=pinChanged)
    def pinned(self) -> str:
        return self._pin

    @Slot(str, result=str)
    def wol(self, language: str) -> str:
        return wol_url(language)

    @Slot(str, result=str)
    def jw(self, language: str) -> str:
        return jw_url(language)

    @Slot(str, result=str)
    def resolve(self, text: str) -> str:
        return resolve_address(text)

    @Slot(result=float)
    def aspectRatio(self) -> float:
        return self._geometry.aspect_ratio()

    @Slot(bool, bool, bool, result=str)
    def script(self, highlight: bool, spotlight: bool, casting: bool) -> str:
        return page_script(highlight, casting, spotlight=spotlight)

    @Slot(str, result="QVariantMap")
    def mediaTargets(self, message: str) -> dict[str, object]:
        return {} if self._closed else parse_targets(message)

    @Slot(str, QQuickItem, str)
    def cast(self, key: str, source: QQuickItem, title: str) -> None:
        if self._closed or not key or not source:
            return
        if self._pin == key:
            self.stop()
            return
        if not self._player.allow_manual_projection_change():
            return
        self._media.cancelDirect()
        self.stop()
        self._pin = key
        self._title = title
        generation = self._generation
        self._output.setProperty("source", source)
        self.pinChanged.emit()
        if generation != self._generation:
            return
        self._deadline.start()
        self._output.setProperty("active", True)

    @Slot()
    def stop(self) -> None:
        owned = self._epoch and self._epoch == self._player.epoch
        self._detach()
        if owned:
            self._player.closeSession()

    def _detach(self) -> None:
        self._generation += 1
        self._epoch = 0
        self._paused = False
        self._deadline.stop()
        if self._pin:
            self._pin = ""
            self._output.setProperty("active", False)
            self._output.setProperty("source", None)
            self.pinChanged.emit()

    @Slot()
    def _track_changed(self) -> None:
        if not self._switching:
            self._media.cancelDirect()
            self._detach()

    @Slot()
    def _state_changed(self) -> None:
        if self._pin and self._epoch and self._player.failed:
            self._detach()
            self.captureFailed.emit()

    @Slot()
    def captureError(self) -> None:
        if self._pin:
            self.stop()
            self.captureFailed.emit()

    def _present(self, frame: QImage, title: str) -> None:
        generation = self._generation
        self._switching = True
        try:
            epoch = self._player.present(title, frame, source="browser")
        finally:
            self._switching = False
        if generation != self._generation:
            if epoch:
                self._player.release_presentation(epoch)
        elif epoch:
            self._epoch = epoch
        else:
            # A rejected first frame must not keep capturing or retry on every frame.
            self._detach()

    @Slot(QImage)
    def _frame(self, frame: QImage) -> None:
        if self._closed or not self._pin or self._paused or frame.isNull():
            return
        if self._epoch:
            self._player.submit_frame(self._epoch, frame)
        else:
            self._deadline.stop()
            self._present(frame, self._title)

    @Slot(bool)
    def pauseForCrop(self, paused: bool) -> None:
        if paused:
            self._media.cancelDirect()
        self._paused = paused
        if self._pin and not self._epoch:
            if paused:
                self._deadline.stop()
            else:
                self._deadline.start()

    @Slot(QImage, result=QSize)
    def imageSize(self, image: QImage) -> QSize:
        return image.size()

    @Slot(QImage, QRectF, str)
    def crop(self, image: QImage, selection: QRectF, title: str) -> None:
        # Selection is normalized to the exact overlay snapshot, independent of device scale.
        rect = selection.normalized().intersected(QRectF(0, 0, 1, 1))
        if self._closed or image.isNull() or rect.isEmpty():
            self.pauseForCrop(False)
            self.captureFailed.emit()
            return
        w, h = image.width(), image.height()
        pixels = QRectF(rect.x() * w, rect.y() * h, rect.width() * w, rect.height() * h).toAlignedRect()
        self._generation += 1
        token = self._generation

        def complete(result: QImage | None) -> None:
            if token != self._generation:
                return
            if result is None or result.isNull():
                self.pauseForCrop(False)
                self.captureFailed.emit()
            else:
                self._still(result, title)

        self.tasks.start(lambda _: image.copy(pixels.intersected(image.rect())), complete)

    @Slot(QImage, str)
    def _still(self, frame: QImage, title: str) -> None:
        if not self._closed and not frame.isNull():
            self._detach()
            self._present(frame, title)

    def close(self) -> None:
        self._closed = True
        self._media.close()
        self._detach()
        self.tasks.close()
