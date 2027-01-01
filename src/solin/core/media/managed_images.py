"""Decode bounded stills off the GUI thread and publish immutable PNG files."""

import re
from contextlib import closing
from hashlib import file_digest
from logging import getLogger
from pathlib import Path
from threading import Event
from uuid import uuid4

from PySide6.QtCore import QFile, QIODevice, QSize
from PySide6.QtGui import QColorSpace, QImage, QImageReader, QImageWriter

from .probe import decode_picture

_ASSET = re.compile(r"[0-9a-f]{64}\.png")
MAX_IMAGE_BYTES = 80 * 1024**2
_MAX_SIDE = 4096
_MAX_PNG_HEADER = 1024**2
_PNG_END = b"\0\0\0\0IEND\xae\x42\x60\x82"


def is_asset(source: str) -> bool:
    """Only content-addressed user images belong to managed storage."""
    return isinstance(source, str) and _ASSET.fullmatch(source) is not None


def check_directory(directory: Path) -> None:
    if any(path.is_symlink() or path.is_junction() for path in (directory, directory.parent)):
        raise ValueError("Unsafe image directory")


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
        raise InterruptedError("Image import cancelled")


def _decode(path: Path, stop: Event) -> QImage:
    reader = QImageReader(str(path))
    reader.setDecideFormatFromContent(True)
    kind = reader.format().data()
    if kind not in (b"jpeg", b"png", b"webp"):
        raise ValueError("Unsupported image")
    size = reader.size()
    if (
        size.isEmpty()
        or max(size.width(), size.height()) > 32768
        or size.width() * size.height() > 64_000_000
    ):
        raise ValueError("Invalid image size")
    if reader.imageCount() > 1 or (kind == b"png" and _animated_png(path, stop)):
        raise ValueError("Animated image")
    image = decode_picture(reader, stop.is_set, bounds=QSize(_MAX_SIDE, _MAX_SIDE))
    _check(stop)
    if image.isNull():
        raise ValueError("Invalid image")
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
            raise ValueError("Inconsistent image")
        return False
    staged.replace(target)
    return True


def store_image(path: Path, assets: Path, stop: Event) -> str:
    _check(stop)
    check_directory(assets)
    if not path.is_file() or path.stat().st_size > 128 * 1024 * 1024:
        raise ValueError("Missing or oversized image")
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
            raise OSError("Could not write image")
        _check(stop)
        target = assets / (digest(temp) + ".png")
        _check(stop)
        publish_image(temp, target)
        return target.name
    finally:
        temp.unlink(missing_ok=True)


def collect(assets: Path, retained: set[str]) -> None:
    """Run before history exists or after profile deletion. Keep unrelated files."""
    try:
        check_directory(assets)
        if not assets.is_dir():
            return
        for path in assets.iterdir():
            if path.name in retained or not is_asset(path.name) or not path.is_file(follow_symlinks=False):
                continue
            if digest(path) == path.stem:
                path.unlink(missing_ok=True)
        if not any(assets.iterdir()):
            assets.rmdir()
    except (OSError, ValueError):
        getLogger(__name__).warning("Image cleanup deferred", exc_info=True)


def load_image(assets: Path, source: str) -> QImage:
    """Verify a managed file before decoding it into an independent snapshot."""
    check_directory(assets)
    if not is_asset(source):
        raise ValueError("Invalid image name")
    path = assets / source
    if (
        not path.is_file(follow_symlinks=False)
        or path.stat().st_size > MAX_IMAGE_BYTES
        or digest(path) != path.stem
    ):
        raise ValueError("Missing or inconsistent image")
    return read_png(path)


def read_png(path: Path) -> QImage:
    """Decode a bounded, non-animated PNG from storage or an exchange package."""
    # Qt can decode a default frame without reporting animation or a missing end chunk.
    with closing(QFile(str(path))) as device:
        if not device.open(QIODevice.OpenModeFlag.ReadOnly):
            raise OSError(device.errorString())
        if not device.seek(8):
            raise ValueError("Missing PNG header")
        for _ in range(256):
            header = device.read(8).data()
            kind = header[4:]
            if kind == b"IDAT":
                break
            if (
                len(header) != 8
                or kind == b"acTL"
                or not device.seek(device.pos() + int.from_bytes(header[:4], "big") + 4)
            ):
                raise ValueError("Invalid or animated PNG")
            if device.pos() > _MAX_PNG_HEADER:
                raise ValueError("Oversized PNG metadata")
        else:
            raise ValueError("Excessive PNG metadata chunks")
        if not device.seek(device.size() - len(_PNG_END)) or device.read(len(_PNG_END)).data() != _PNG_END:
            raise ValueError("Invalid PNG ending")
        device.seek(0)
        reader = QImageReader(device, b"png")
        reader.setAutoDetectImageFormat(False)
        size = reader.size()
        if size.isEmpty() or max(size.width(), size.height()) > _MAX_SIDE:
            raise ValueError("Invalid managed PNG dimensions")
        image = reader.read()
        if image.isNull():
            raise ValueError("Invalid managed PNG")
        return image
