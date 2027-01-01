"""Session-owned working copy, separate from saved themes and the on-air document."""

from dataclasses import asdict, replace
from math import isfinite
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import Property, QObject, QSize, Qt, QTimer, QUrl, Signal, Slot

from solin.core.media.managed_images import store_image

from ..epub_text import Verse
from .layout import Style
from .library import ThemeLibrary
from .preview import Preview
from .storage import MAX_THEMES, PersonalTheme, Themes, valid_name
from .themes import THEMES, Theme

_SAMPLE = (
    Verse(1, ("Aa Bb Cc Dd Ee Ff Gg Hh Ii Jj Kk Ll Mm",)),
    Verse(2, ("Nn Oo Pp Qq Rr Ss Tt Uu Vv Ww Xx Yy Zz",)),
)


class ThemeEditor(QObject):
    changed = Signal()
    frameChanged = Signal()
    openRequested = Signal()
    imported = Signal(str)
    exported = Signal()

    def __init__(self, library: ThemeLibrary, projection: Preview, parent: QObject):
        super().__init__(parent)
        self._library = library
        self._projection = projection
        self._opened = self._visible = self._busy = self.frozen = False
        self._error = self._key = ""
        self._draft = self._base = THEMES["night"]
        self._initial: str | None = None
        self._incoming: list[Path] = []
        self._verses: tuple[Verse, ...] = ()
        self._reference = ""
        self._chapter = ""
        self._size = QSize(1920, 1080)
        self.frames = Preview(library.tasks, self.frameChanged.emit, cache_photo=True)
        self._schedule = QTimer(self, singleShot=True, interval=32)
        self._schedule.timeout.connect(self._render)
        self.changed.connect(self.frameChanged)
        self._separate = False
        library.changed.connect(self._library_changed)
        library.saved.connect(self._drain, Qt.ConnectionType.QueuedConnection)

    def prepare(
        self, key: str, verses: tuple[Verse, ...], reference: str, chapter: str, size: QSize, separate: bool
    ) -> None:
        if not self._opened:
            self._initial = key
        sample = verses, reference, chapter, size, separate
        if sample != (self._verses, self._reference, self._chapter, self._size, self._separate):
            self._verses, self._reference, self._chapter, self._size, self._separate = sample
            self._queue()

    @Slot()
    def open(self) -> None:
        if self._visible:
            return
        self._opened = self._visible = True
        self.frames.anchor = self._projection.anchor
        self._library.open()
        self._library_changed()
        if self._library.ready:
            self._queue()

    @Slot()
    def pause(self) -> None:
        self._visible = False
        self._schedule.stop()
        self.frames.clear()
        self.frameChanged.emit()

    @Slot()
    def _library_changed(self) -> None:
        if self._opened and self._library.ready and self._initial is not None:
            self.choose(self._library.available(self._initial))
            self._initial = None
        self.changed.emit()
        self._drain()

    @property
    def _editable(self) -> bool:
        return self._opened and self._library.ready and not self._busy and not self.frozen

    @Slot(str)
    def choose(self, key: str) -> None:
        if not self._editable:
            return
        design = self._library.design(key) if key else THEMES["reading"]
        if design:
            self._key = key
            self._base = design
            self._set_draft(design)

    def _set_draft(self, theme: Theme) -> None:
        self._draft = theme
        self._error = ""
        self._queue()
        self.changed.emit()

    def _queue(self) -> None:
        if self._visible and not self._schedule.isActive():
            self._schedule.start()
        self.frameChanged.emit()

    @Slot()
    def _render(self) -> None:
        style = Style(
            self._key,
            "",
            100,
            self._separate,
            chapter=self._chapter or "1",
            design=self._draft,
            assets=self._library.assets,
        )
        # The design surface is independent of the size of the editor window.
        size = self._size.scaled(1280, 1280, Qt.AspectRatioMode.KeepAspectRatio)
        self.frames.compose(self._verses or _SAMPLE, self._reference or "1:1–2", style, size)

    @Slot(int)
    def setPage(self, number: int) -> None:
        if self._editable and not self._schedule.isActive():
            self.frames.turn(number - 1)

    def close(self) -> None:
        self.frozen = True
        self.pause()

    @Slot(str, "QVariant")
    def update(self, field: str, value: object) -> None:
        if not self._editable or field == "image" or field not in Theme.__dataclass_fields__:
            return
        original = getattr(self._draft, field)
        if type(original) is int and isinstance(value, (int, float)) and isfinite(value):
            value = round(value)
        if field == "texture" and value == "":
            value = None
        if value != original:
            try:
                design = replace(self._draft, **{field: value})
            except (TypeError, ValueError):
                return
            self._set_draft(design)

    @Slot(float)
    def moveDivider(self, position: float) -> None:
        self._move_divider(position, relative=False)

    @Slot(float)
    def stepDivider(self, step: float) -> None:
        self._move_divider(step, relative=True)

    def _move_divider(self, value: float, *, relative: bool) -> None:
        if not self._editable or not isfinite(value) or not (doc := self.frames.document):
            return
        # Key repeats build on the draft. A pointer drop targets the displayed frame.
        design = self._draft
        if design.placement in ("side", "end"):
            right = design.band_on_right(doc.rtl)
            if relative:
                split = design.split - value if right else design.split + value
            else:
                split = 1 - value if right else value
            self.update("split", min(0.45, max(0.20, split)))
        elif design.vertical != "group":
            margin = design.margin_y if relative else doc.vertical_margin
            delta = value if relative else value - doc.divider_position(self.frames.index)
            margin += -delta if design.placement == "footer" else delta
            self.update("margin_y", min(0.18, max(0.02, margin)))

    @Slot(QUrl)
    def importTheme(self, url: QUrl) -> None:
        if self._editable and url.isLocalFile():
            self.open_files((url.toLocalFile(),))

    def open_files(self, paths: tuple[str, ...]) -> None:
        if self.frozen or not paths:
            return
        self._incoming.extend(Path(path) for path in paths)
        if not self._visible:
            self.openRequested.emit()
        self._drain()

    @Slot()
    def _drain(self) -> None:
        if not self._incoming or not self._visible or not self._editable:
            return
        paths, self._incoming = tuple(self._incoming), []
        if len(paths) + len(self._library.personal) > MAX_THEMES:
            self._fail("limit")
            return
        self._busy = True
        self._error = ""
        self.changed.emit()

        def finished(success: bool) -> None:
            self._busy = False
            if not success:
                self._fail("import")
                return
            self.changed.emit()
            # The same discard confirmation protects drafts when opening a file.
            self.imported.emit(self._library.personal[-1].key)

        self._library.import_files(paths, finished)

    @Slot(QUrl)
    def exportTheme(self, url: QUrl) -> None:
        if not self._editable or not url.isLocalFile():
            return
        name = self._library.names().get(self._key) or Path(url.toLocalFile()).stem.strip()
        if not valid_name(name):
            self._fail("export")
            return
        item = PersonalTheme(uuid4().hex, name, self._draft)
        self._busy = True
        self._error = ""
        self.changed.emit()

        def finished(success: bool) -> None:
            self._busy = False
            if not success:
                self._fail("export")
                return
            self.changed.emit()
            self.exported.emit()

        self._library.export_file(item, Path(url.toLocalFile()), finished)

    @Slot()
    def resetFraming(self) -> None:
        if self._editable:
            self._set_draft(replace(self._draft, zoom=1.0, offset_x=0.0, offset_y=0.0))

    @Slot()
    def clearImage(self) -> None:
        if self._editable:
            self._set_draft(replace(self._draft, image=""))

    @Slot(QUrl)
    def loadImage(self, url: QUrl) -> None:
        if not self._editable:
            return
        if not url.isLocalFile():
            self._fail("image")
            return
        path, assets = Path(url.toLocalFile()), self._library.assets
        self._busy = True
        self.changed.emit()

        def loaded(image: str | None) -> None:
            self._busy = False
            if image:
                self._set_draft(replace(self._draft, image=image, texture=None))
            else:
                self._fail("image")
            self._drain()

        self._library.tasks.start(lambda stop: store_image(path, assets, stop), loaded)

    def _fail(self, code: str) -> None:
        self._error = code
        self.changed.emit()

    @Slot()
    def retry(self) -> None:
        if self._library.failed:
            self._library.open()
            self.changed.emit()
        elif self._editable:
            self.frames.clear()
            self._queue()

    @Slot()
    def dismissError(self) -> None:
        self._fail("")

    def _valid_name(self, name: str, excluding: str = "") -> bool:
        if not valid_name(name) or any(
            key != excluding and label.casefold() == name.casefold()
            for key, label in self._library.names().items()
        ):
            self._fail("duplicate")
            return False
        return True

    @Slot(str)
    def save(self, name: str) -> None:
        if not self._editable:
            return
        themes = self._library.personal
        if name:
            name = name.strip()
            if not self._valid_name(name):
                return
            if len(themes) >= MAX_THEMES:
                self._fail("limit")
                return
            item = PersonalTheme(uuid4().hex, name, self._draft)
            self._commit((*themes, item), item.key)
        elif any(t.key == self._key for t in themes):
            self._commit(
                tuple(replace(t, design=self._draft) if t.key == self._key else t for t in themes), self._key
            )

    @Slot(str)
    def rename(self, name: str) -> None:
        themes = self._library.personal
        name = name.strip()
        if self._editable and any(t.key == self._key for t in themes) and self._valid_name(name, self._key):
            self._commit(
                tuple(replace(t, name=name) if t.key == self._key else t for t in themes),
                self._key,
                rename=True,
            )

    @Slot()
    def remove(self) -> None:
        themes = self._library.personal
        if self._editable and any(t.key == self._key for t in themes):
            self._commit(tuple(t for t in themes if t.key != self._key), "")

    def _commit(self, themes: Themes, key: str, *, rename: bool = False) -> None:
        self._busy = True
        self._error = ""
        self.changed.emit()

        def done(success: bool) -> None:
            self._busy = False
            if not success:
                self._fail("save")
                return
            if not rename:
                self._key = key
                self._base = self._draft if key else THEMES["reading"]
                if not key:
                    self._set_draft(self._base)
            self.changed.emit()

        self._library.save(themes, done)

    @Property(dict, notify=changed)
    def spec(self) -> dict:
        return asdict(self._draft) | {"texture": self._draft.texture or ""}

    @Property(str, notify=frameChanged)
    def error(self) -> str:
        if self._library.failed:
            return "load"
        return self._error or ("render" if self.frames.failed else "")

    active = Property(str, lambda self: self._key, notify=changed)
    name = Property(str, lambda self: self._library.names().get(self._key, ""), notify=changed)
    dirty = Property(bool, lambda self: self._draft != self._base, notify=changed)
    busy = Property(bool, lambda self: self._busy or self._library.loading, notify=changed)
    ready = Property(bool, lambda self: self._library.ready, notify=changed)
    preview = Property(QUrl, lambda self: self.frames.url, notify=frameChanged)
    page = Property(
        int, lambda self: self.frames.index + 1 if self.frames.document else 0, notify=frameChanged
    )
    pageCount = Property(
        int, lambda self: self.frames.document.count if self.frames.document else 0, notify=frameChanged
    )
    previewBusy = Property(
        bool, lambda self: self._schedule.isActive() or self.frames.pending is not None, notify=frameChanged
    )
    dividerPosition = Property(
        float,
        lambda self: (
            self.frames.document.divider_position(self.frames.index) if self.frames.document else 0.5
        ),
        notify=frameChanged,
    )
    aspectRatio = Property(float, lambda self: self._size.width() / self._size.height(), notify=frameChanged)
