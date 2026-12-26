"""Browse prepared meetings and playlists beside any page. The pages own every edit."""

from collections.abc import Callable
from typing import cast

from PySide6.QtCore import Property, QAbstractItemModel, QObject, Signal, Slot

from ..library.matching import search_key
from ..linked_folders.presenter import LinkedFolders
from ..media_tree.controller import MediaTree
from ..media_tree.rows import TreeRows
from ..meetings.presenter import Meetings
from ..meetings.weeks import MeetingWeeks
from ..playlists.presenter import PlaylistCatalog
from .rows import PanelRows
from .storage import GroupCommand, GroupResult


class MediaPanel(QObject):
    """Keep the panel's own week, search and open collection while its view comes and goes."""

    cardsChanged = Signal()
    listChanged = Signal()
    collectionChanged = Signal()

    def __init__(
        self,
        profile: str,
        meetings: Meetings,
        playlists: PlaylistCatalog,
        folders: LinkedFolders,
        submit: Callable[[GroupCommand], None],
        parent: QObject,
    ):
        super().__init__(parent)
        self._profile = profile
        self._meetings = meetings
        self._playlists = playlists
        self._folders = folders
        self._submit = submit
        self._weeks = MeetingWeeks(self)
        self._linked = False
        self._query = ""
        self._rows = PanelRows(self)
        self._store: MediaTree | None = None
        self._catalog: PlaylistCatalog | None = None
        self._context = ""
        self._kind = ""
        self._date = ""
        self._request: GroupCommand | None = None
        self._groups: dict[str, bool] | None = None
        self._ready = False
        meetings.follow(self._weeks)
        meetings.cardsChanged.connect(self._meetings_changed)
        playlists.changed.connect(self._lists_changed)
        folders.changed.connect(self._lists_changed)

    @Property(QObject, constant=True)
    def weeks(self) -> MeetingWeeks:
        return self._weeks

    @Property(list, notify=cardsChanged)
    def cards(self) -> list[dict]:
        return self._meetings.cards_in(self._weeks.selected)

    def _selected_list(self) -> PlaylistCatalog:
        return self._folders if self._linked and self._folders.configured else self._playlists

    @Property(bool, notify=listChanged)
    def linked(self) -> bool:
        """Whether the list shows linked folders instead of personal playlists."""
        return self._selected_list() is self._folders

    @Slot(bool)
    def showLinked(self, linked: bool) -> None:
        if linked != self._linked:
            self._linked = linked
            self.listChanged.emit()
            if linked and not self._folders.busy and self._folders.status != "checking":
                self._folders.refresh()

    @Property(str, notify=listChanged)
    def query(self) -> str:
        return self._query

    @Slot(str)
    def search(self, text: str) -> None:
        if text != self._query:
            self._query = text
            self.listChanged.emit()

    @Property(list, notify=listChanged)
    def entries(self) -> list[dict]:
        return self._selected_list().matching(search_key(self._query))

    @Property(bool, notify=listChanged)
    def hasEntries(self) -> bool:
        """Whether there is anything to search, regardless of the current query."""
        return bool(self._selected_list().items)

    @Property(str, notify=collectionChanged)
    def context(self) -> str:
        """Identity of the open meeting or playlist. Empty while the panel shows the lists."""
        return self._context

    @Property(str, notify=collectionChanged)
    def kind(self) -> str:
        return self._kind

    @Property(str, notify=collectionChanged)
    def date(self) -> str:
        return self._date

    @Property(str, notify=collectionChanged)
    def name(self) -> str:
        """Name of the open playlist. The interface names meetings from their kind and date."""
        entry = self._catalog.items.get(self._context) if self._catalog else None
        return entry.name if entry else ""

    @Property(QObject, notify=collectionChanged)
    def store(self) -> MediaTree | None:
        return self._store

    @Property(bool, notify=collectionChanged)
    def ready(self) -> bool:
        """Whether the rows of the open collection are available."""
        return self._ready

    @Property(QAbstractItemModel, constant=True)
    def rows(self) -> PanelRows:
        return self._rows

    @Slot(str)
    def openMeeting(self, context: str) -> None:
        """Open a prepared meeting. Otherwise prepare it and report progress on its card."""
        cards = self._meetings.cards_in(self._weeks.selected)
        card = next((card for card in cards if card["context"] == context), None)
        if card and (store := self._meetings.open(context)):
            self._show(store, None, card["kind"], card["date"])

    @Slot(str)
    def openList(self, context: str) -> None:
        catalog = self._selected_list()
        if context in catalog.items and not catalog.frozen:
            store = catalog.destination(context)
            store.invalidate_files()
            self._show(store, catalog, "linked" if catalog is self._folders else "playlist", "")

    def _show(self, store: MediaTree, catalog: PlaylistCatalog | None, kind: str, date: str) -> None:
        self._release()
        self._store, self._catalog = store, catalog
        self._context, self._kind, self._date = store.context, kind, date
        store.stateChanged.connect(self._synchronize)
        store.filesChecked.connect(self._rows.refresh_files)
        store.load()
        self._request = GroupCommand(self._profile, store.context)
        self._submit(self._request)
        self.collectionChanged.emit()

    def _release(self) -> None:
        if self._store:
            self._store.stateChanged.disconnect(self._synchronize)
            self._store.filesChecked.disconnect(self._rows.refresh_files)
        self._store = self._catalog = self._request = self._groups = None
        self._context = self._kind = self._date = ""
        self._ready = False
        self._rows.show(None, {})

    @Slot()
    def close(self) -> None:
        if self._store:
            self._release()
            self.collectionChanged.emit()

    @Slot(object)
    def completed(self, result: GroupResult) -> None:
        if result.command is self._request:
            self._request = None
            self._groups = result.collapsed
            self._synchronize()

    @Slot()
    def _synchronize(self) -> None:
        store, groups = self._store, self._groups
        if store is None or groups is None:
            return
        if not self._ready:
            if not store.ready:
                return
            self._ready = True
            self._rows.show(cast(TreeRows, store.rows), groups)
            added = self._rows.synchronize()
            self.collectionChanged.emit()
        elif store.tree is self._rows.tree:
            return
        else:
            added = self._rows.synchronize()
        if added:
            # The storage worker gives new groups their first state, like the initial read.
            self._submit(GroupCommand(self._profile, store.context))

    @Slot(str)
    def toggle(self, key: str) -> None:
        if self._ready and self._rows.position(key) >= 0 and key in self._rows.tree.children:
            collapsed = self._rows.toggle(key)
            self._submit(GroupCommand(self._profile, self._context, key, collapsed))

    @Slot()
    def refresh(self) -> None:
        """Catch up with the calendar and the files after the window returns to the foreground."""
        self._weeks.refresh()
        if self._store:
            self._store.checkFiles()

    @Slot()
    def _meetings_changed(self) -> None:
        # A new language or week starts from an empty catalog. Wait for it before judging.
        if (
            self._store
            and self._catalog is None
            and self._meetings.loaded
            and not self._meetings.prepared(self._context)
        ):
            self.close()
        self.cardsChanged.emit()

    @Slot()
    def _lists_changed(self) -> None:
        if self._catalog:
            if self._context not in self._catalog.items:
                self.close()
            elif (store := self._catalog.destination(self._context)) is not self._store:
                self._show(store, self._catalog, self._kind, "")
            else:
                self.collectionChanged.emit()
        self.listChanged.emit()
