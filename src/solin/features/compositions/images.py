"""Decode bounded stills off the GUI thread and publish immutable PNG files."""

from hashlib import file_digest
from pathlib import Path
from threading import Event
from uuid import uuid4

from PySide6.QtCore import QSize
from PySide6.QtGui import QColorSpace, QImage, QImageReader, QImageWriter

from solin.core.media.probe import decode_picture


def check_directory(directory: Path) -> None:
    if any(path.is_symlink() or path.is_junction() for path in (directory, directory.parent)):
        raise ValueError("Unsafe composition image directory")


def _animated_png(path: Path, stop: Event) -> bool:
    # Qt's PNG handler exposes only the default frame. acTL must precede IDAT.
    with path.open("rb") as stream:
        stream.seek(8)
        while len(header := stream.read(8)) == 8:
            _check(stop)
            if header[4:] == b"acTL":
                return True
            if header[4:] in (b"IDAT", b"IEND"):
                break
            stream.seek(int.from_bytes(header[:4], "big") + 4, 1)
    return False


def _check(stop: Event) -> None:
    if stop.is_set():
        raise InterruptedError("Composition image import cancelled")


def _decode(path: Path, stop: Event) -> QImage:
    reader = QImageReader(str(path))
    reader.setDecideFormatFromContent(True)
    kind = reader.format().data()
    if kind not in (b"jpeg", b"png", b"webp"):
        raise ValueError("Unsupported composition image")
    size = reader.size()
    if (
        size.isEmpty()
        or max(size.width(), size.height()) > 32768
        or size.width() * size.height() > 64_000_000
    ):
        raise ValueError("Invalid composition image size")
    if reader.imageCount() > 1 or (kind == b"png" and _animated_png(path, stop)):
        raise ValueError("Animated composition image")
    image = decode_picture(reader, stop.is_set, bounds=QSize(4096, 4096))
    _check(stop)
    if image.isNull():
        raise ValueError("Invalid composition image")
    if image.colorSpace().isValid():
        image.convertToColorSpace(QColorSpace(QColorSpace.NamedColorSpace.SRgb))
    return image.convertToFormat(QImage.Format.Format_RGBA8888)


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def publish_image(staged: Path, target: Path) -> bool:
    """Return whether this operation owns a new file for rollback."""
    if target.exists(follow_symlinks=False):
        if (
            not target.is_file(follow_symlinks=False)
            or target.stat().st_size != staged.stat().st_size
            or digest(target) != target.stem
        ):
            raise ValueError("Inconsistent composition image")
        return False
    staged.replace(target)
    return True


def store_image(path: Path, assets: Path, stop: Event) -> str:
    _check(stop)
    check_directory(assets)
    if not path.is_file() or path.stat().st_size > 128 * 1024 * 1024:
        raise ValueError("Missing or oversized composition image")
    image = _decode(path, stop)
    _check(stop)
    assets.mkdir(parents=True, exist_ok=True)
    temp = assets / f".import-{uuid4().hex}"
    try:
        # Wrap only the normalized pixels. Discard source metadata and device scale.
        pixels = QImage(
            image.constBits(), image.width(), image.height(), image.bytesPerLine(), image.format()
        )
        if not QImageWriter(str(temp), b"png").write(pixels):
            raise OSError("Could not write composition image")
        _check(stop)
        target = assets / (digest(temp) + ".png")
        _check(stop)
        publish_image(temp, target)
        return target.name
    finally:
        temp.unlink(missing_ok=True)
