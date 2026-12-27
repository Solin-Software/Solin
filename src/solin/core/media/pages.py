"""Immutable image sequences shared by preview, playback and import workers."""

from dataclasses import dataclass
from typing import Protocol

from PySide6.QtGui import QImage


class ImagePages(Protocol):
    """Metadata is cheap. Render only on workers, independently of the originating view."""

    @property
    def count(self) -> int: ...

    def title(self, index: int) -> str: ...

    def render(self, index: int) -> QImage: ...


@dataclass(frozen=True, slots=True)
class SingleImage:
    """Capture the current image using Qt's implicit sharing."""

    image: QImage
    name: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "image", QImage(self.image))

    @property
    def count(self) -> int:
        return 0 if self.image.isNull() else 1

    def title(self, index: int) -> str:
        if index != 0:
            raise IndexError(index)
        return self.name

    def render(self, index: int) -> QImage:
        if index != 0:
            raise IndexError(index)
        return QImage(self.image)
