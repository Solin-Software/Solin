"""Worker-side metadata and bounded, independently owned artwork."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QThread
from PySide6.QtGui import QImage, QImageIOHandler, QImageReader

from .extraction.process import extract, extraction_slot
from .extraction.protocol import MAX_HEIGHT, MAX_WIDTH, ImagePolicy

_POLICIES = {"audio": ImagePolicy.COVER, "video": ImagePolicy.FRAME}


@dataclass(frozen=True, slots=True)
class MediaInfo:
    title: str
    duration: int
    has_video: bool


def probe_media(path: Path) -> MediaInfo | None:
    """Read local audio/video metadata on a worker. Duration is in milliseconds."""
    cancelled = QThread.currentThread().isInterruptionRequested
    info = extract(path, policy=ImagePolicy.NONE, cancelled=cancelled)
    if info is None or cancelled():
        return None
    return MediaInfo(info.title.strip() or path.stem, info.duration, info.has_video)


def _fit(size: QSize, bounds: QSize) -> QSize:
    if size.width() <= bounds.width() and size.height() <= bounds.height():
        return size
    return size.scaled(bounds, Qt.AspectRatioMode.KeepAspectRatio).expandedTo(QSize(1, 1))


def _read_image(path: Path, cancelled: Callable[[], bool]) -> QImage:
    with extraction_slot(path, cancelled) as deadline:
        if deadline is None:
            return QImage()
        return decode_picture(QImageReader(str(path)), cancelled)


def decode_picture(
    reader: QImageReader, cancelled: Callable[[], bool], *, bounds: QSize | None = None
) -> QImage:
    """Orient and scale for the caller's target, defaulting to artwork resolution."""
    reader.setAutoTransform(True)
    if bounds is None:
        bounds = QSize(MAX_WIDTH, MAX_HEIGHT)
    size = reader.size()
    if not size.isEmpty():
        # Qt applies EXIF orientation after decoder-side scaling.
        rotated = reader.transformation() & QImageIOHandler.Transformation.TransformationRotate90
        target = _fit(size, bounds.transposed() if rotated else bounds)
        if target != size:
            reader.setScaledSize(target)
    if cancelled():
        return QImage()
    image = reader.read()
    if image.isNull() or cancelled():
        return QImage()
    # Some handlers cannot report dimensions before decoding.
    target = _fit(image.size(), bounds)
    if target != image.size():
        return image.scaled(target, mode=Qt.TransformationMode.SmoothTransformation)
    return image


def read_artwork(path: Path, media_type: str, cancelled: Callable[[], bool]) -> QImage:
    """Return a worker-decoded thumbnail or a null image on failure or cancellation."""
    try:
        if media_type == "image":
            image = _read_image(path, cancelled)
        else:
            policy = _POLICIES.get(media_type)
            if policy is None:
                return QImage()
            info = extract(path, policy=policy, cancelled=cancelled)
            if info is None or info.image is None or cancelled():
                return QImage()
            raw = info.image
            # Packed BGRA maps to ARGB32 on the little-endian desktop targets.
            image = QImage(raw.pixels, raw.width, raw.height, QImage.Format.Format_ARGB32).copy()
        return QImage() if cancelled() else image
    except (OSError, ValueError, RuntimeError):
        return QImage()
