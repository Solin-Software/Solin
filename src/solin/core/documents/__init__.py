"""Worker entry point for conversion into caller-owned staging storage."""

from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

from PySide6.QtCore import QCoreApplication, QThread

from . import cache, office
from .limits import check, check_size
from .office import export_pdf
from .pdf import render

# Bound peak raster memory and simultaneous headless processes across import workers.
_SLOT = Lock()


def office_available() -> bool:
    return office.executable() is not None


def convert(path: Path, destination: Path, cancelled: Callable[[], bool]) -> tuple[Path, ...]:
    """Run on an import worker. The owner retains destination until all readers finish."""
    if QCoreApplication.instance() is not None and QThread.isMainThread():
        raise RuntimeError("Document conversion requires a worker thread")
    check(cancelled)
    suffix = path.suffix.lower()
    if suffix != ".pdf" and suffix not in office.EXTENSIONS:
        raise ValueError("Unsupported document format")
    while not _SLOT.acquire(timeout=0.1):
        check(cancelled)
    try:
        check(cancelled)
        if not path.is_file():
            raise FileNotFoundError(path)
        check_size(path.stat().st_size)
        key = cache.digest(path, cancelled)
        root = destination.absolute()
        target = root / f"document-v1-{key.hex()}{suffix}"
        if pages := cache.cached(target, cancelled):
            check(cancelled)
            return pages

        root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=root, prefix=".convert-") as temporary:
            work = Path(temporary)
            source = work / ("input" + suffix)
            with source.open("xb") as output:
                if cache.digest(path, cancelled, output) != key:
                    raise RuntimeError("Document changed during import")
            check(cancelled)
            pdf = source if suffix == ".pdf" else export_pdf(source, cancelled)
            staged = work / "pages"
            staged.mkdir()
            pages = render(pdf, staged, cancelled)
            cache.index(staged, target.name, pages, cancelled)
            check(cancelled)
            previous = work / "previous"
            if target.exists():
                target.rename(previous)
            try:
                staged.rename(target)
            except OSError:
                if previous.exists():
                    previous.rename(target)
                raise
            return tuple(target / page.name for page in pages)
    finally:
        _SLOT.release()
