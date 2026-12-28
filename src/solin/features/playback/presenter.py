"""Qt properties, queue artwork, image drafts and operator preview for one playback service."""

from collections.abc import Iterable
from typing import TYPE_CHECKING

from PySide6.QtCore import Property, QAbstractItemModel, QObject, QSize, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QGuiApplication, QImage

from solin.core.media.assets.service import MediaAssetService
from solin.core.media.catalog import MediaCatalog
from solin.core.media.engine import PlaybackEngine
from solin.core.media.pages import ImagePages, SingleImage
from solin.core.projection import ProjectionGeometry

from .framing import ImageFraming
from .library import QueueRows
from .preparation import image_selection
from .queue import Order, Track
from .service import PlaybackService

if TYPE_CHECKING:
    from ..profiles.preferences import Preferences


def _animate_framing() -> bool:
    hints = QGuiApplication.styleHints()
    motion = hints.accessibility().motionPreference()
    return motion != Qt.MotionPreference.ReducedMotion


class Playback(QObject):
    lockedChanged = Signal()
    manualChangeBlocked = Signal()
    trackChanged = Signal()
    currentChanged = Signal()
    orderChanged = Signal()
    selectionChanged = Signal()
    silenceChanged = Signal()
    stateChanged = Signal()
    controlsChanged = Signal()
    timelineChanged = Signal()
    previewChanged = Signal()
    outputsChanged = Signal()
    outputFailed = Signal(str, str, arguments=["targetId", "reason"])
    activityChanged = Signal()

    def __init__(
        self,
        settings: "Preferences",
        parent: QObject,
        assets: MediaAssetService,
        *,
        downloads: MediaCatalog | None = None,
        geometry: ProjectionGeometry | None = None,
        composed_outputs: bool = False,
    ):
        super().__init__(parent)
        geometry = geometry or ProjectionGeometry()
        self.service = service = PlaybackService(
            settings,
            self,
            downloads=downloads,
            geometry=geometry,
            composed_outputs=composed_outputs,
            animate_framing=_animate_framing,
        )
        self.audio = service.audio
        self._rows = QueueRows(self, assets)
        self._rows.tasks.idle.connect(self.activityChanged)
        self._rows.currentChanged.connect(self.currentChanged)
        service.pageThumbnail.connect(self._rows.publish)
        self._attached = False
        self._preview_failed = False
        self.editor = ImageFraming(settings, geometry, self)
        self.editor.committed.connect(service.project)
        service.sourceReleasing.connect(self.editor.clear)
        service.sourceReleasing.connect(self.detachPreview)
        service.stillLoaded.connect(self.editor.load)
        service.reframed.connect(self.editor.reframe)
        service.engine.previewFailed.connect(self._preview_error)
        service.trackChanged.connect(self._track_changed)
        service.orderChanged.connect(self.orderChanged)
        service.selectionChanged.connect(self.selectionChanged)
        service.silenceChanged.connect(self.silenceChanged)
        service.stateChanged.connect(self.stateChanged)
        service.controlsChanged.connect(self.controlsChanged)
        service.timelineChanged.connect(self.timelineChanged)
        service.outputsChanged.connect(self.outputsChanged)
        service.outputFailed.connect(self.outputFailed)
        service.activityChanged.connect(self.activityChanged)
        service.lockedChanged.connect(self.lockedChanged)
        service.manualChangeBlocked.connect(self.manualChangeBlocked)

    @Slot()
    def _track_changed(self) -> None:
        self._rows.replace(self.service.tracks, self.service.index)
        self.currentChanged.emit()
        self.trackChanged.emit()

    @Property(bool, notify=lockedChanged)
    def locked(self) -> bool:
        return self.service.locked

    def allow_manual_projection_change(self, *, notify: bool = True) -> bool:
        return self.service.allow_manual_projection_change(notify=notify)

    @property
    def visual_state(self) -> bool | None:
        return self.service.visual_state

    @property
    def projecting(self) -> bool:
        return self.service.projecting

    @property
    def engine(self) -> PlaybackEngine:
        return self.service.engine

    @Property(QObject, constant=True)
    def surfaceSession(self) -> QObject:
        return self.engine.surfaces

    @property
    def retiring(self) -> bool:
        return self.service.retiring

    @property
    def selecting(self) -> bool:
        return self.service.selecting

    @property
    def running(self) -> bool:
        return self.service.running or self._rows.tasks.running

    @Property(QObject, constant=True)
    def framing(self) -> ImageFraming:
        return self.editor

    @Property(QAbstractItemModel, constant=True)
    def rows(self) -> QueueRows:
        return self._rows

    @Property(int, notify=trackChanged)
    def count(self) -> int:
        return self._rows.rowCount()

    @Property(bool, notify=trackChanged)
    def hasSession(self) -> bool:
        return self.service.has_session

    @Property(bool, notify=trackChanged)
    def isImage(self) -> bool:
        return self.service.is_image

    @Property(bool, notify=trackChanged)
    def timed(self) -> bool:
        return self.service.timed

    @Property(int, notify=trackChanged)
    def index(self) -> int:
        return self.service.index

    @Property(int, notify=trackChanged)
    def epoch(self) -> int:
        return self.service.epoch

    @Property(dict, notify=currentChanged)
    def current(self) -> dict:
        if track := self.service.current:
            return self._rows.describe(track, self.service.index, current=True)
        presentation = self.service.presentation
        return dict(
            key="",
            title=presentation.title if presentation else "",
            format="",
            duration=0,
            mediaType=presentation.source if presentation else "",
            thumbnail=QUrl(),
        )

    @Property(bool, notify=controlsChanged)
    def transportBlocked(self) -> bool:
        return self.service.transport_blocked

    @Property(bool, notify=controlsChanged)
    def seekBlocked(self) -> bool:
        return self.service.seek_blocked

    @Property(bool, notify=stateChanged)
    def playing(self) -> bool:
        return self.service.playing

    @Property(str, notify=stateChanged)
    def errorString(self) -> str:
        return self.service.error

    @Property(bool, notify=stateChanged)
    def failed(self) -> bool:
        return self.service.failed

    @Property(bool, notify=stateChanged)
    def hasVideo(self) -> bool:
        return self.service.has_video

    @Property(QSize, notify=stateChanged)
    def videoSize(self) -> QSize:
        return self.service.video_size

    @Property(float, notify=timelineChanged)
    def duration(self) -> float:
        return self.service.duration

    @Property(float, notify=timelineChanged)
    def position(self) -> float:
        return self.service.position

    @Property(bool, notify=previewChanged)
    def previewFailed(self) -> bool:
        return self._preview_failed

    @property
    def volume(self) -> float:
        return self.service.volume

    @Property(bool, notify=silenceChanged)
    def silent(self) -> bool:
        return self.service.silent

    def toggle_mute(self) -> None:
        self.service.toggle_mute()

    def adjust_volume(self, value: float) -> None:
        self.service.adjust_volume(value)

    @Property(int, notify=orderChanged)
    def order(self) -> int:
        return self.service.order

    @Slot(int)
    def setOrder(self, value: int) -> None:
        self.service.set_order(value)

    def request(
        self, tracks: Iterable[Track], key: str, *, order: Order | None = None, start_paused: bool = False
    ) -> None:
        self.service.request(tracks, key, order=order, start_paused=start_paused)

    def request_image(self, image: QImage, title: str) -> None:
        """Route a rendered snapshot through normal queue selection without a disk round trip."""
        self.request_images(SingleImage(image, title), 0)

    def request_images(self, pages: ImagePages, start: int) -> None:
        """Keep the whole immutable sequence and open its zero-based starting page."""
        if not 0 <= start < pages.count:
            return
        self.request(*image_selection(pages, start))

    def cancel_selection(self) -> None:
        self.service.cancel_selection()

    def present(self, title: str, image: QImage, *, source: str) -> int:
        return self.service.present(title, image, source=source)

    def release_presentation(self, epoch: int) -> None:
        self.service.release_presentation(epoch)

    def submit_frame(self, epoch: int, frame: QImage) -> None:
        self.service.submit_frame(epoch, frame)

    def skip(self, offset: int) -> None:
        self.service.skip(offset)

    @Slot(int)
    def toggle(self, index: int) -> None:
        self.service.toggle(index)

    @Slot(float)
    def seek(self, position: float) -> None:
        self.service.seek(position)

    def stop(self) -> None:
        self.service.stop()

    @Slot()
    def closeSession(self) -> None:
        self.service.close_session()

    def shutdown(self) -> None:
        self.service.shutdown()

    def wait_for_shutdown(self) -> None:
        self.service.wait_for_shutdown()
        self._rows.tasks.shutdown()

    @Slot(str, str, int, int)
    def output(self, targetId: str, endpoint: str, width: int, height: int) -> None:
        self.service.output(targetId, endpoint, width, height)

    @Slot(str)
    def detachOutput(self, targetId: str) -> None:
        self.service.detach_output(targetId)

    @Slot(str, int, int)
    def preview(self, endpoint: str, width: int, height: int) -> None:
        if not endpoint:
            self.detachPreview()
        elif not self.isImage and self.hasVideo and self.service.has_source and width > 0 and height > 0:
            self._attached = True
            self.engine.command(self.service.epoch, "preview", endpoint=endpoint, width=width, height=height)

    @Slot()
    def detachPreview(self) -> None:
        if self._attached:
            self._attached = False
            self.engine.command(self.service.epoch, "preview", endpoint="", width=0, height=0)
        if self._preview_failed:
            self._preview_failed = False
            self.previewChanged.emit()

    @Slot(int, str)
    def _preview_error(self, epoch: int, reason: str) -> None:
        if epoch == self.service.epoch and self._attached:
            self._preview_failed = True
            self.previewChanged.emit()
