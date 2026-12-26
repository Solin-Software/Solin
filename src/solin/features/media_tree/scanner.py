"""Scan local media or check existing references without changing the tree."""

from dataclasses import dataclass
from os.path import abspath, isfile
from pathlib import Path

from PySide6.QtCore import QSize, QThread, Signal
from PySide6.QtGui import QImageReader

from solin.core.media.assets.service import revision
from solin.core.media.probe import probe_media
from solin.core.media.scan import MediaScan


@dataclass(frozen=True)
class ScannedFile:
    path: str
    title: str
    media_type: str
    duration: int = 0


def read_file(source: str) -> ScannedFile | None:
    # Normalize lexically so a link retains the path the user selected.
    path = abspath(source)
    if not isfile(path):
        return None
    image = QImageReader(path)
    if image.canRead():
        # A readable header alone does not exclude a truncated image.
        image.setScaledSize(QSize(1, 1))
        if image.read().isNull():
            return None
        return ScannedFile(path, Path(path).stem, "image")
    info = probe_media(Path(path))
    if info is None:
        return None
    return ScannedFile(path, info.title, "video" if info.has_video else "audio", info.duration)


class _Scan(QThread):
    def __init__(self, paths: tuple[str, ...]) -> None:
        super().__init__()
        self.paths = paths
        self.files: tuple[ScannedFile, ...] = ()

    def run(self) -> None:
        files: list[ScannedFile] = []
        for path in self.paths:
            if self.isInterruptionRequested():
                return
            try:
                file = read_file(path)
            except (OSError, ValueError, RuntimeError):
                continue
            if file is not None:
                files.append(file)
        self.files = tuple(files)


@dataclass(frozen=True, slots=True)
class FileRevision:
    signature: str | None
    generation: int = 0


class _Check(QThread):
    def __init__(self, paths: tuple[str, ...], previous: dict[str, FileRevision] | None) -> None:
        super().__init__()
        self.paths = paths
        self.previous = previous
        self.missing: set[str] = set()
        self.versions: dict[str, FileRevision] = {}
        self.changed = False

    def run(self) -> None:
        for path in self.paths:
            if self.isInterruptionRequested():
                return
            version = revision(path)
            if version is None:
                self.missing.add(path)
            # Establishing the baseline must not restart in-flight thumbnail requests.
            old = self.previous.get(path) if self.previous else None
            if old and old.signature == version:
                self.versions[path] = old
            else:
                self.versions[path] = FileRevision(version, old.generation + 1 if old else 0)
        self.changed = self.versions != self.previous


class TreeScanner(MediaScan[_Scan | _Check]):
    finished = Signal(object, int)
    checked = Signal(object, object)

    def start(self, paths: tuple[str, ...]) -> None:
        self._begin(lambda: _Scan(paths))

    def check(self, paths: tuple[str, ...], previous: dict[str, FileRevision] | None = None) -> None:
        self._begin(lambda: _Check(paths, previous))

    def _publish(self, scan: _Scan | _Check) -> None:
        if isinstance(scan, _Check):
            self.checked.emit(scan.missing, scan.versions if scan.changed else None)
        else:
            self.finished.emit(scan.files, len(scan.paths) - len(scan.files))
