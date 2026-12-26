"""Operator draft and explicit projection commits, scoped to one image occurrence."""

from collections.abc import Callable
from math import isfinite
from typing import TYPE_CHECKING

from PySide6.QtCore import Property, QObject, QPointF, QUrl, Signal, Slot
from PySide6.QtGui import QImage

from solin.core.media.framing import IDENTITY_IMAGE_TRANSFORM, ImageTransform
from solin.core.projection import ProjectionGeometry

if TYPE_CHECKING:
    from ..profiles.preferences import Preferences


class ImageFraming(QObject):
    sourceChanged = Signal()
    changed = Signal()
    committed = Signal(int, object, bool)

    def __init__(self, settings: "Preferences", geometry: ProjectionGeometry, parent: QObject):
        super().__init__(parent)
        self._geometry = geometry
        self._settings = settings
        self._aspect = geometry.aspect_ratio()
        self._epoch = 0
        self._image = QImage()
        self._source = QUrl()
        self._draft = self._applied = ImageTransform()
        self.publish: Callable[[QImage], QUrl] | None = None

    @property
    def applied(self) -> ImageTransform:
        return self._applied

    @Slot(object)
    def reframe(self, target: ImageTransform) -> None:
        if target == self._applied:
            return
        self._draft = self._applied = target
        self.changed.emit()

    @Slot(int, QImage, object)
    def load(self, epoch: int, image: QImage, initial: ImageTransform = IDENTITY_IMAGE_TRANSFORM) -> None:
        self._image = image
        self._epoch = epoch
        self._source = self.publish(image) if self.publish and not image.isNull() else QUrl()
        self._aspect = self._geometry.aspect_ratio()
        self._draft = self._applied = initial
        self.sourceChanged.emit()
        self.changed.emit()

    @Slot()
    def clear(self) -> None:
        if self._epoch:
            self.load(0, QImage())

    @Property(QUrl, notify=sourceChanged)
    def source(self) -> QUrl:
        return self._source

    @Property(float, notify=changed)
    def aspect(self) -> float:
        return self._aspect

    @Property(bool, notify=changed)
    def match(self) -> bool:
        return self._settings.data.options.match_projection_aspect

    @Property(bool, notify=changed)
    def constrained(self) -> bool:
        return self.match and self._settings.data.options.constrain_to_frame

    @Property(bool, notify=changed)
    def dirty(self) -> bool:
        return self._draft != self._applied

    @Property(bool, notify=changed)
    def canReset(self) -> bool:
        return self._draft != self._applied or self._draft != ImageTransform()

    @Property(float, notify=changed)
    def zoom(self) -> float:
        return self._draft.zoom

    @Property(QPointF, notify=changed)
    def offset(self) -> QPointF:
        return QPointF(self._draft.norm_x, self._draft.norm_y)

    @Slot(bool)
    def setMatch(self, enabled: bool) -> None:
        if self._settings.set_framing(
            match=enabled, constrain=self._settings.data.options.constrain_to_frame
        ):
            self._aspect = self._geometry.aspect_ratio()
            self._draft = ImageTransform()
            self.changed.emit()

    @Slot(bool)
    def setConstrained(self, enabled: bool) -> None:
        if self.match and self._settings.set_framing(match=True, constrain=enabled):
            self._adjust()

    @Slot(float)
    def magnify(self, factor: float) -> None:
        if isfinite(factor) and factor > 0:
            self._adjust(factor=factor)

    @Slot(float, float)
    def pan(self, dx: float, dy: float) -> None:
        if isfinite(dx) and isfinite(dy):
            self._adjust(dx=dx, dy=dy)

    def _adjust(self, *, factor: float = 1, dx: float = 0, dy: float = 0) -> None:
        if not self._image.isNull():
            self._draft = self._draft.adjusted(
                (self._image.width(), self._image.height()),
                self._aspect,
                factor=factor,
                dx=dx,
                dy=dy,
                constrain=bool(self.constrained),
            )
            self.changed.emit()

    @Slot(bool)
    def apply(self, animate: bool) -> None:
        if self._epoch and self.dirty:
            self._applied = self._draft
            self.committed.emit(self._epoch, self._applied, animate)
            self.changed.emit()

    @Slot(bool)
    def reset(self, animate: bool) -> None:
        self._draft = ImageTransform()
        if self.dirty:
            self.apply(animate)
        else:
            self.changed.emit()
