"""Render one page at a time on the calling worker."""

from math import isfinite, sqrt
from pathlib import Path

from PySide6.QtCore import QSize, QSizeF
from PySide6.QtGui import QImage, QPainter
from PySide6.QtPdf import QPdfDocument

from .limits import MAX_PAGES, Cancelled, check, check_size

_DPI = 150
_MAX_EDGE = 4096
_MAX_PIXELS = 9_000_000


def render_size(points: QSizeF) -> QSize:
    width, height = points.width(), points.height()
    if not all(isfinite(side) and side > 0 for side in (width, height)):
        raise ValueError("Invalid PDF page size")
    scale = min(_DPI / 72, _MAX_EDGE / max(width, height), sqrt(_MAX_PIXELS / width / height))
    pixels = max(1, round(width * scale))
    return QSize(pixels, min(_MAX_PIXELS // pixels, max(1, round(height * scale))))


def _save(image: QImage, path: Path) -> None:
    if image.isNull():
        raise RuntimeError("Could not render PDF page")
    if image.hasAlphaChannel():
        paper = QImage(image.size(), QImage.Format.Format_RGB32)
        if paper.isNull():
            raise RuntimeError("Could not allocate PDF page")
        paper.fill(0xFFFFFFFF)
        painter = QPainter(paper)
        try:
            painter.drawImage(0, 0, image)
        finally:
            painter.end()
        image = paper
    if not image.save(str(path), quality=85):
        raise OSError("Could not write PDF page")


def page_path(directory: Path, index: int) -> Path:
    return directory / f"page_{index:03d}.jpg"


def render(source: Path, directory: Path, cancelled: Cancelled) -> tuple[Path, ...]:
    document = QPdfDocument()
    try:
        error = document.load(str(source))
        if error != QPdfDocument.Error.None_:
            raise RuntimeError(f"Could not open PDF ({error.name})")
        count = document.pageCount()
        if not 0 < count <= MAX_PAGES:
            raise ValueError("Invalid PDF page count")
        paths = []
        size = 0
        for index in range(count):
            check(cancelled)
            path = page_path(directory, index + 1)
            _save(document.render(index, render_size(document.pagePointSize(index))), path)
            size += path.stat().st_size
            check_size(size)
            paths.append(path)
        return tuple(paths)
    finally:
        document.close()
        # On Windows the native reader holds the file until destruction. A worker
        # exception can retain this frame beyond staging cleanup.
        del document
