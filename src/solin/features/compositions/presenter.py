"""Coordinate explicit edits, durable template operations and immutable image output."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from threading import Event
from typing import Any
from uuid import uuid4

from PySide6.QtCore import Property, QIODevice, QObject, QSaveFile, QSize, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QColor, QImage, QImageWriter

from solin.core.tasks import Tasks

from .editor import Editor
from .images import store_image
from .model import MAX_PRESETS, Document, Preset
from .presets import builtins
from .repository import PALETTE_SIZE, Library, Repository
from .transfer import export_preset, import_preset


def _output_frame(frame: QImage, size: QSize) -> QImage:
    # Qt rounds the logical grab size before converting it back to physical pixels.
    if frame.size() != size:
        frame = frame.scaled(
            size, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
        if frame.isNull():
            raise MemoryError("Could not resize the captured image")
    frame.setDevicePixelRatio(1.0)
    return frame


def _write_png(path: Path, image: QImage, stop: Event) -> bool:
    output = QSaveFile(str(path))
    if not output.open(QIODevice.OpenModeFlag.WriteOnly):
        return False
    if not QImageWriter(output, b"png").write(image) or stop.is_set():
        output.cancelWriting()
        return False
    return output.commit()


def _available(name: str, taken: set[str]) -> str:
    candidate = name
    index = 1
    while candidate.casefold() in taken:
        index += 1
        suffix = f" ({index})"
        candidate = name[: 120 - len(suffix)] + suffix
    taken.add(candidate.casefold())
    return candidate


class Compositions(Editor):
    libraryChanged = Signal()
    readyChanged = Signal()
    projectRequested = Signal(QImage, str)
    sizeChanged = Signal()
    openRequested = Signal()
    confirmRequested = Signal(str)
    saved = Signal(bool)
    exported = Signal()
    captureRequested = Signal()
    imageOffered = Signal(QImage, str)

    def __init__(self, database: Path, profile_id: str, output: Callable[[], QSize], parent: QObject):
        self._repository = Repository(database, profile_id)
        super().__init__(self._repository.assets, parent)
        self.tasks = Tasks(self, concurrency=1)
        self._output = output
        self._size = QSize(1920, 1080)
        self._defaults: tuple[Preset, ...] = ()
        self._library = Library()
        self._active = ""
        self._pending: Callable[[], None] | None = None
        self._incoming: list[Path] = []
        self._capture: tuple[str, str, Document] | None = None
        self._closed = False
        self.saving = False

    def _run(
        self, work: Callable[[Event], Any], finish: Callable[[Any], None], error: str, *, write: bool = False
    ) -> None:
        self._busy = True
        self.saving = write
        self.busyChanged.emit()

        def done(result: Any) -> None:
            self.saving = False
            self._busy = False
            if result is None or result is False:
                self.failed.emit(error)
            else:
                finish(result)
            self.busyChanged.emit()
            if write:
                self.saved.emit(result is not None and result is not False)
            self._drain()

        self.tasks.start(work, done)

    def freeze(self, frozen: bool) -> None:
        self.frozen = frozen
        self.busyChanged.emit()
        if not frozen:
            self._drain()

    def close(self) -> None:
        self._closed = True
        self._pending = None
        self._capture = None
        self._incoming.clear()
        self.tasks.close()

    @Property(bool, notify=readyChanged)
    def ready(self) -> bool:
        return self._ready

    @Slot()
    def start(self) -> None:
        if self._closed or self._ready or self._busy:
            return
        repo = self._repository

        def loaded(library: Library) -> None:
            self._library = library
            self._defaults = builtins()
            self._ready = True
            self._apply(self._find(library.last) or self._defaults[0])
            self.readyChanged.emit()

        self._run(lambda _: repo.load(), loaded, "load")

    def _find(self, key: str) -> Preset | None:
        return next((p for p in self._defaults + self._library.presets if p.id == key), None)

    def _apply(self, preset: Preset) -> None:
        self._active = preset.id
        self.reset(preset.document)
        self.refreshSize()
        self.libraryChanged.emit()

    @Slot()
    def retranslate(self) -> None:
        if not self._ready:
            return
        previous = self._defaults
        self._defaults = builtins()
        if (
            not self.dirty
            and any(p.id == self._active for p in previous)
            and (preset := self._find(self._active))
        ):
            self._apply(preset)
        else:
            self.libraryChanged.emit()

    @Slot()
    def refreshSize(self) -> None:
        output = self._output() if self._library.automatic else QSize()
        if output.isEmpty():
            output = QSize(self._base.width, self._base.height)
        if output.width() > 3840 or output.height() > 2160:
            output = output.scaled(3840, 2160, Qt.AspectRatioMode.KeepAspectRatio)
        if output != self._size:
            self._size = output
            self.sizeChanged.emit()

    @Property(int, notify=sizeChanged)
    def width(self) -> int:
        return self._size.width()

    @Property(int, notify=sizeChanged)
    def height(self) -> int:
        return self._size.height()

    def _snapshot(self) -> Document:
        return replace(self.state.document, width=self._size.width(), height=self._size.height())

    @Property(str, notify=libraryChanged)
    def active(self) -> str:
        return self._active

    @Property(str, notify=libraryChanged)
    def name(self) -> str:
        return self._name()

    def _name(self) -> str:
        current = self._find(self._active)
        return current.name if current else self.tr("Untitled")

    @Property(bool, notify=libraryChanged)
    def personal(self) -> bool:
        return any(p.id == self._active for p in self._library.presets)

    @Property(list, notify=libraryChanged)
    def templates(self) -> list[dict[str, Any]]:
        return [
            dict(id=p.id, name=p.name, personal=p in self._library.presets)
            for p in self._defaults + self._library.presets
        ]

    @Slot(str, result="QVariantMap")
    def thumbnail(self, key: str) -> dict[str, Any]:
        p = self._find(key)
        if not p:
            return {}
        return dict(
            layers=self.records(p.document),
            color=p.document.color,
            width=p.document.width,
            height=p.document.height,
        )

    @Property(bool, notify=libraryChanged)
    def confirm(self) -> bool:
        return self._library.confirm

    @Property(bool, notify=libraryChanged)
    def automatic(self) -> bool:
        return self._library.automatic

    @Property(list, notify=libraryChanged)
    def palette(self) -> list[str]:
        return list(self._library.palette)

    def _save(self, library: Library, after: Callable[[], None] | None = None) -> None:
        repo = self._repository

        def persist(_: Event) -> bool:
            repo.save(library)
            return True

        def saved(_: bool) -> None:
            self._library = library
            if after:
                after()
            self.refreshSize()
            self.libraryChanged.emit()

        self._run(persist, saved, "save", write=True)

    @Slot(bool)
    def setAutomatic(self, value: bool) -> None:
        if self.editable:
            self._save(replace(self._library, automatic=value))

    @Slot(bool)
    def setConfirm(self, value: bool) -> None:
        if self.editable:
            self._save(replace(self._library, confirm=value))

    @Slot(str)
    def rememberColor(self, color: str) -> None:
        if self.editable and QColor.isValidColorName(color):
            color = QColor(color).name(QColor.NameFormat.HexArgb)
            if color in self._library.palette:
                return
            self._save(replace(self._library, palette=(color, *self._library.palette[: PALETTE_SIZE - 1])))

    def _replace(self, action: Callable[[], None], label: str) -> None:
        if self.dirty and self._library.confirm:
            self._pending = action
            self.confirmRequested.emit(label)
        else:
            action()

    @Slot(bool)
    def resolve(self, discard: bool) -> None:
        action, self._pending = self._pending, None
        if discard and action and self.editable:
            action()
        self._drain()

    @Slot(str)
    def choose(self, key: str) -> None:
        if self.editable and (p := self._find(key)):
            self._replace(lambda: self._apply(p), p.name)

    @Slot()
    def blank(self) -> None:
        if self.editable:
            self._replace(self._blank, self.tr("New composition"))

    def _blank(self) -> None:
        self._active = ""
        self.reset(Document(layers=()))
        self.refreshSize()
        self.libraryChanged.emit()

    @Slot(str, result=bool)
    def available(self, name: str) -> bool:
        return bool(
            name.strip()
            and name.isprintable()
            and len(name) <= 120
            and all(
                name.strip().casefold() != p.name.casefold() for p in self._library.presets + self._defaults
            )
        )

    @Slot(str)
    def save(self, name: str) -> None:
        if not self.editable:
            return
        rows = self._library.presets
        if name:
            if not self.available(name):
                self.failed.emit("duplicate")
                return
            if len(rows) >= MAX_PRESETS:
                self.failed.emit("limit")
                return
            p = Preset(uuid4().hex, name.strip(), self._snapshot())
            rows = (*rows, p)
        else:
            if not self.personal:
                return
            p = Preset(self._active, self._name(), self._snapshot())
            rows = tuple(p if old.id == p.id else old for old in rows)

        def accepted() -> None:
            self._active = p.id
            self._base = p.document
            self.state = replace(self.state, document=p.document)
            self.documentChanged.emit()

        self._save(replace(self._library, presets=rows, last=p.id), accepted)

    @Slot(str)
    def deletePreset(self, key: str) -> None:
        if not self.editable or not any(p.id == key for p in self._library.presets):
            return
        rows = tuple(p for p in self._library.presets if p.id != key)
        last = "" if self._library.last == key else self._library.last

        def after() -> None:
            if self._active == key:
                self._apply(self._defaults[0])

        self._save(replace(self._library, presets=rows, last=last), after)

    @Slot(QUrl, bool)
    def loadImage(self, url: QUrl, replacing: bool) -> None:
        if not self.editable or not url.isLocalFile():
            return
        assets = self._assets
        path = Path(url.toLocalFile())
        key = self.state.selection if replacing else ""
        if replacing and (not (layer := self.state.layer(key)) or layer.kind != "image" or layer.locked):
            return
        self._run(
            lambda stop: store_image(path, assets, stop),
            lambda source: self.apply_image(source, key),
            "image",
        )

    @Slot(QUrl)
    def exportModel(self, url: QUrl) -> None:
        if not self.editable or not url.isLocalFile():
            return
        p = Preset(uuid4().hex, self._name(), self._snapshot())
        assets = self._assets
        path = Path(url.toLocalFile())

        def write(stop: Event) -> bool:
            export_preset(p, path, assets, stop)
            return True

        self._run(write, lambda _: self.exported.emit(), "export", write=True)

    @Slot(QUrl)
    def importModel(self, url: QUrl) -> None:
        if url.isLocalFile():
            self.open_files((url.toLocalFile(),))

    def open_files(self, paths: tuple[str, ...]) -> None:
        if self._closed:
            return
        self._incoming.extend(Path(path) for path in paths)
        self.openRequested.emit()
        if self._ready:
            self._drain()
        else:
            self.start()

    def _drain(self) -> None:
        if not self._incoming or not self.editable or self._pending or self._closed:
            return
        paths, self._incoming = self._incoming, []
        if len(paths) + len(self._library.presets) > MAX_PRESETS:
            self.failed.emit("limit")
            return
        library = self._library
        taken = {p.name.casefold() for p in self._defaults + library.presets}
        repo = self._repository

        def run(stop: Event) -> Library:
            added = []
            for path in paths:
                p = import_preset(path, repo.assets, stop)
                added.append(replace(p, name=_available(p.name, taken)))
            result = replace(library, presets=library.presets + tuple(added))
            repo.save(result)
            return result

        def imported(result: Library) -> None:
            self._library = result
            self.libraryChanged.emit()
            p = result.presets[-1]
            self._replace(lambda: self._apply(p), p.name)

        self._run(run, imported, "import", write=True)

    @Slot(str, QUrl)
    def render(self, action: str, url: QUrl) -> None:
        if (
            not self.editable
            or action not in ("project", "send", "png")
            or (action == "png" and not url.isLocalFile())
        ):
            return
        self.endGesture()
        self._capture = (action, url.toLocalFile(), self._snapshot())
        self._busy = True
        self.busyChanged.emit()
        self.captureRequested.emit()

    @Slot("QVariant")
    def captured(self, image: QImage | None) -> None:
        capture, self._capture = self._capture, None
        if not capture:
            return
        action, path, document = capture
        self._busy = False
        size = self._size
        if image is None or image.isNull() or document != self._snapshot():
            self.failed.emit("capture")
        elif action == "png":
            self._run(
                lambda stop: _write_png(Path(path), _output_frame(image, size), stop),
                lambda _: self.exported.emit(),
                "export",
                write=True,
            )
            return
        elif not self.frozen:

            def publish(frame: QImage) -> None:
                if not self.frozen:
                    destination = self.imageOffered if action == "send" else self.projectRequested
                    destination.emit(frame, self._name())

            if image.size() != size:
                self._run(lambda _: _output_frame(image, size), publish, "capture")
                return
            publish(_output_frame(image, size))
        self.busyChanged.emit()
        self._drain()
