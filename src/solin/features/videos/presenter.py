"""Search and category view of the video catalog for one picker."""

from PySide6.QtCore import Property, QAbstractItemModel, QObject, Signal, Slot

from solin.core.media.assets.service import MediaAssetService

from ..media_tree.domain import Node
from ..profiles.preferences import Preferences
from . import catalog
from .catalog import Entry
from .rows import VideoRows
from .service import VideoLibrary


class VideoPicker(QObject):
    changed = Signal()
    queryChanged = Signal()
    sectionChanged = Signal()
    sectionsChanged = Signal()

    def __init__(
        self, library: VideoLibrary, settings: Preferences, assets: MediaAssetService, parent: QObject
    ):
        super().__init__(parent)
        self._library = library
        self._settings = settings
        self._rows = VideoRows(assets, self)
        self._entries: tuple[Entry, ...] = ()
        self._sections: list[dict] = []
        self._section = ""
        self._query = ""
        self._closed = False
        library.changed.connect(self._sync)

    @Property(QAbstractItemModel, constant=True)
    def rows(self) -> VideoRows:
        return self._rows

    @Slot()
    def open(self) -> None:
        """Begin a new selection with every category and no search."""
        if self._closed:
            return
        self._select("", "")
        self._library.open()

    @Slot()
    def release(self) -> None:
        self._library.release()

    @Slot()
    def refresh(self) -> None:
        self._library.refresh()

    @Slot(str)
    def setQuery(self, value: str) -> None:
        self._select(self._section, value)

    query = Property(str, lambda self: self._query, setQuery, notify=queryChanged)

    @Slot(str)
    def setSection(self, value: str) -> None:
        if not value or any(section["key"] == value for section in self._sections):
            self._select(value, self._query)

    section = Property(str, lambda self: self._section, setSection, notify=sectionChanged)

    @Property(list, notify=sectionsChanged)
    def sections(self) -> list[dict]:
        return self._sections

    @Property(int, notify=changed)
    def count(self) -> int:
        return self._rows.rowCount()

    @Property(int, notify=changed)
    def totalCount(self) -> int:
        return len(self._entries)

    @Property(bool, notify=changed)
    def refreshing(self) -> bool:
        return self._library.refreshing

    @Property(bool, notify=changed)
    def loading(self) -> bool:
        """The selected category has nothing to show yet, but it may soon."""
        library = self._library
        return (
            library.refreshing and not self._entries and not (self._section and library.loaded(self._section))
        )

    @Property(float, notify=changed)
    def progress(self) -> float:
        """Completed fraction, or negative while the amount of work is still unknown."""
        return self._library.completed / self._library.total if self._library.total else -1.0

    @Property(str, notify=changed)
    def error(self) -> str:
        return "" if self._library.refreshing else self._library.error

    def _select(self, section: str, query: str) -> None:
        moved, searched = section != self._section, query != self._query
        if self._closed or not (moved or searched):
            return
        self._section, self._query = section, query
        if moved:
            self._entries = self._library.entries(section)
        self._rows.replace(catalog.matching(self._entries, query))
        if moved:
            self.sectionChanged.emit()
        if searched:
            self.queryChanged.emit()
        self.changed.emit()

    @Slot()
    def _sync(self) -> None:
        if self._closed:
            return
        library = self._library
        sections = [dict(key=section.key, title=section.title) for section in library.sections]
        listed = sections != self._sections
        self._sections = sections
        dropped = bool(self._section) and all(s["key"] != self._section for s in sections)
        if dropped:
            self._section = ""
        self._entries = library.entries(self._section)
        visible = catalog.matching(self._entries, self._query)
        if dropped:
            self._rows.replace(visible)
        else:
            self._rows.update(visible)
        if listed:
            self.sectionsChanged.emit()
        if dropped:
            self.sectionChanged.emit()
        self.changed.emit()

    def node(self, key: str) -> Node | None:
        """Capture the video from the current edition, even if a search has since hidden it."""
        if self._closed:
            return None
        for entry in self._entries:
            if entry.video.key == key:
                quality = self._settings.data.options.video_quality
                return catalog.node(entry.video, self._library.language, quality)
        return None

    def close(self) -> None:
        self._closed = True
