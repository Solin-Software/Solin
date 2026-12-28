"""Profile-scoped meeting preparation and navigation, independent of QML page lifetime."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, timedelta
from functools import partial
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING
from uuid import uuid4

from PySide6.QtCore import Property, QObject, Signal, Slot

from solin.core.jw.language_catalog import LanguageCatalog
from solin.core.media.downloads import DownloadService
from solin.core.media.publication_assets import PublicationAssetLease, PublicationAssetStore
from solin.core.media.remote import valid_url
from solin.core.tasks import Tasks

from ..library.downloads import SharedDownloads
from ..media_tree.controller import MediaTree
from ..media_tree.transfers import REMOTE, CacheInspection, Transfer
from . import preparation
from .maintenance import collect
from .memorial_calendar import memorial_date_for_year
from .policy import DEFAULT_POLICY, MeetingContentPolicy, Operation
from .records import MeetingKey, Resolution, Snapshot, Source
from .storage import MeetingCommand, MeetingResult
from .weeks import MeetingWeeks

if TYPE_CHECKING:
    from ..profiles.preferences import Preferences


@dataclass(slots=True)
class Request:
    stop: Event
    manual: bool
    maintenance: bool
    lease: PublicationAssetLease | None
    progress: int = -1

    def cancel(self) -> None:
        self.stop.set()
        if self.lease:
            self.lease.close()


_AUTO_OWNER = "meetings-auto"
_ACTIVE = {"queued", "downloading"}


@dataclass(slots=True)
class VideoSelection:
    source: Source
    stop: Event
    manual: bool
    command: MeetingCommand | None = None


class Meetings(QObject):
    cardsChanged = Signal()
    openRequested = Signal(QObject, str, str, arguments=["store", "kind", "meetingDay"])
    _progress = Signal(object, object, int)
    _resolved = Signal(object, object, object)

    def __init__(
        self,
        profile: str,
        preferences: "Preferences",
        weeks: MeetingWeeks,
        database: Path,
        cache: Path,
        download: DownloadService,
        language_catalog: LanguageCatalog,
        submit: Callable[[MeetingCommand], None],
        tree: Callable[[str], MediaTree],
        parent: QObject,
        *,
        shared_downloads: SharedDownloads,
        policy: MeetingContentPolicy = DEFAULT_POLICY,
    ):
        super().__init__(parent)
        self._profile = profile
        self._preferences = preferences
        self._weeks = weeks
        self._views = [weeks]
        self._database = database
        self._policy = policy
        self._assets = PublicationAssetStore(database)
        self._collecting = False
        self._collect_again = False
        self._image_checks: set[MeetingKey] = set()
        self._missing: set[MeetingKey] = set()
        self._updates: set[MeetingKey] = set()
        self._cache = cache
        self._download = download
        self._submit = submit
        self._tree = tree
        self._opened: dict[MeetingKey, MediaTree] = {}
        self._transfers: dict[str, Transfer] = {}
        self._selecting: dict[tuple[MeetingKey, str], VideoSelection] = {}
        self._automatic_urls: set[str] = set()
        self._files_revision = 0
        self.tasks = Tasks(self)
        self._files = shared_downloads
        self._files.batchRemoved.connect(self._removed)
        self._closed = False
        self._languages = language_catalog
        language_catalog.loaded.connect(self._select_language)
        self._waiting_for_language = False
        self._memorial: date | None = None
        self._language = ""
        self._sign = False
        self._saved_signs: set[str] = set()
        self._pending: dict[MeetingKey, Request] = {}
        self._resolving: dict[MeetingKey, Event] = {}
        self._states: dict[MeetingKey, str] = {}
        self._saved: dict[MeetingKey, Snapshot] = {}
        self._loaded = False
        self._token = ""
        self._progress.connect(self._report)
        self._resolved.connect(self._apply_links)
        self._download.changed.connect(self._transfer)
        self._weeks.selectionChanged.connect(self._browse)
        self._weeks.dayChanged.connect(self._browse)
        self._weeks.weeksChanged.connect(self._reset)
        preferences.meetingsAutoDownloadChanged.connect(self._auto_changed)
        preferences.mediaLanguageChanged.connect(self._select_language)

    def start(self) -> None:
        """Request the initial catalog after the storage result handler is connected."""
        self._select_language()

    @property
    def loaded(self) -> bool:
        return self._loaded

    def follow(self, weeks: MeetingWeeks) -> None:
        """Serve another week selection like the one on the Meetings page."""
        self._views.append(weeks)
        weeks.selectionChanged.connect(self._browse)
        weeks.weeksChanged.connect(self.cardsChanged)

    def _browsed(self) -> dict[MeetingKey, None]:
        """Return the meetings of every selected week, without repeating a shared week."""
        return {key: None for weeks in self._views for key in self._keys(weeks.selected)}

    @property
    def automatic(self) -> bool:
        return self._preferences.data.options.meetings_auto_download

    @Slot()
    def _select_language(self) -> None:
        if self._closed:
            return
        was_waiting = self._waiting_for_language
        language = self._preferences.media_code
        classification = self._languages.sign_language(language)
        if classification is None:
            self._languages.loadLanguages()
        self._waiting_for_language = classification is None and self._languages.loading
        sign = language in self._saved_signs if classification is None else classification
        if (language, sign) != (self._language, self._sign):
            self._language, self._sign = language, sign
            self._reset()
        elif was_waiting and self._loaded:
            self._maintain()

    @Slot()
    def _reset(self) -> None:
        if self._closed:
            return
        for request in self._pending.values():
            request.cancel()
        for stop in self._resolving.values():
            stop.set()
        self._resolving.clear()
        for tree in self._opened.values():
            tree.set_resolving(False)
        self._pending.clear()
        self._cancel_selections()
        self._automatic_urls.clear()
        self._download.cancel(_AUTO_OWNER)
        self._states.clear()
        self._image_checks.clear()
        self._missing.clear()
        self._updates.clear()
        self._token = uuid4().hex
        self._loaded = False
        self._saved.clear()
        year = self._weeks.current.year
        self.tasks.start(lambda _: memorial_date_for_year(year), self._calendar)
        self._submit(MeetingCommand("catalog", self._profile, self._token, oldest=self._weeks.oldest))
        self.cardsChanged.emit()

    def _calendar(self, day: date | None) -> None:
        if day and day.year == self._weeks.current.year:
            self._memorial = day
            self._browse()

    def _keys(self, monday: date) -> list[MeetingKey]:
        keys = [MeetingKey(kind, monday, self._language, self._sign) for kind in ("mwb", "wt")]
        if self._memorial and monday <= self._memorial < monday + timedelta(days=7):
            event = MeetingKey("memorial", self._memorial, self._language, False)
            if event in self._saved or self._memorial <= self._weeks.today + timedelta(days=7):
                keys.append(event)
        return keys

    @Property(list, notify=cardsChanged)
    def cards(self) -> list[dict]:
        return self.cards_in(self._weeks.selected)

    def cards_in(self, monday: date) -> list[dict]:
        cards = []
        for key in self._keys(monday):
            snapshot = self._saved.get(key)
            request = self._pending.get(key)
            status = (
                "ready"
                if snapshot
                else "loading"
                if request or not self._loaded or self._waiting_for_language
                else self._states.get(key, "idle")
            )
            cards.append(
                dict(
                    context=key.context,
                    kind=key.kind,
                    status=status,
                    refreshing=bool(snapshot and request),
                    canRepair=bool(snapshot and not request and self._can_repair(key)),
                    canUpdate=bool(snapshot and not request and self._can_update(snapshot)),
                    progress=request.progress if request else -1,
                    title=snapshot.title if snapshot else "",
                    cover=snapshot.cover if snapshot else "",
                    count=len(snapshot.sources) if snapshot else 0,
                    date=key.day.isoformat(),
                )
            )
        return cards

    def _maintain(self) -> None:
        if self._waiting_for_language:
            return
        for key in self._saved:
            self._prepare(key)
        self._synchronize()
        self.cardsChanged.emit()

    @staticmethod
    def _apply_commands(tree: MediaTree, snapshot: Snapshot) -> None:
        tree.set_title_keys(snapshot.section_codes)
        tree.set_restore_revision(snapshot.revision if snapshot.can_restore else None)
        tree.set_additional_media(snapshot.revision, snapshot.additional_media)

    @Slot(str)
    def activate(self, kind: str) -> None:
        if not self._loaded or self._closed:
            return
        key = next((k for k in self._keys(self._weeks.selected) if k.kind == kind), None)
        if key and (store := self._open(key)):
            self.openRequested.emit(store, key.kind, key.day.isoformat())

    @Slot(str)
    def show(self, context: str) -> None:
        """Activate a meeting on the Meetings page after moving the page to its week."""
        for index, keys in enumerate(self.destination_weeks().values()):
            for key in keys:
                if key.context == context:
                    self._weeks.select(index)
                    self.activate(key.kind)
                    return

    def open(self, context: str) -> MediaTree | None:
        """Return a prepared meeting. Otherwise start preparing it, as a card on the page does."""
        key = self._find(context)
        return self._open(key) if key else None

    def _open(self, key: MeetingKey) -> MediaTree | None:
        snapshot = self._saved.get(key)
        if not snapshot:
            self._prepare(key, manual=True)
            return None
        store = self._open_tree(snapshot)
        self._image_checks.add(key)
        store.invalidate_files()
        return store

    def destination_weeks(self) -> dict[date, list[MeetingKey]]:
        if not self._loaded or self._closed:
            return {}
        return {monday: self._keys(monday) for monday in self._weeks.dates()}

    def _find(self, context: str) -> MeetingKey | None:
        weeks = self.destination_weeks().values()
        return next((key for week in weeks for key in week if key.context == context), None)

    def destination(self, context: str) -> MediaTree | None:
        key = self._find(context)
        if key is None:
            raise ValueError("Unknown meeting")
        if key in self._saved:
            store = self._open_tree(self._saved[key])
            store.load()
            return store
        if key not in self._pending:
            self._prepare(key, manual=True)
        return None

    def prepared(self, context: str) -> bool:
        return any(k.context == context for k in self._saved)

    def preparing(self, context: str) -> bool:
        return any(key.context == context for key in self._pending)

    def retry_source(self, tree: MediaTree, node_id: str) -> bool:
        """Resolve publication sources through their owner so an update is not a user relink."""
        for key, snapshot in self._saved.items():
            if self._opened.get(key) is not tree:
                continue
            if any(s.key == node_id and s.needs_resolution for s in snapshot.sources):
                if key not in self._resolving and tree.ready:
                    self._resolve(snapshot)
                return True
            break
        return False

    def _open_tree(self, snapshot: Snapshot) -> MediaTree:
        key = snapshot.key
        if key not in self._opened:
            tree = self._tree(key.context)
            tree.saved.connect(partial(self._edited, key))
            tree.filesChecked.connect(partial(self._files_checked, key))
            tree.downloadRequested.connect(partial(self._manual_download, key))
            self._opened[key] = tree
        store = self._opened[key]
        self._apply_commands(store, snapshot)
        if key not in self._resolving and any(s.url.startswith("pending:") for s in snapshot.sources):
            self._resolve(snapshot)
        store.set_resolving(key in self._resolving)
        for source in snapshot.sources:
            if status := self._transfers.get(source.url):
                store.transfer(source.url, status)
        # A new tree checks its paths after loading. Reused trees need a fresh scan.
        return store

    def _files_checked(self, key: MeetingKey, missing: set[str]) -> None:
        if self._closed or key not in self._image_checks:
            return
        if not missing or not any(s.url in missing and s.publication_image for s in self._saved[key].sources):
            self._image_checks.remove(key)
            return
        if key in self._pending:
            # Maintenance may have checked the image before it disappeared.
            return
        # Consume this check before repair. Its own rescan must never start a retry loop.
        self._image_checks.remove(key)
        if self._policy.auto_recover_images:
            self._prepare(key, operation=Operation.REPAIR)
        elif key not in self._missing:
            self._missing.add(key)
            self.cardsChanged.emit()

    def linked_meetings(self) -> tuple[MeetingKey, ...]:
        return tuple(key for key in self._saved if key.kind in ("mwb", "wt") and self._matches(key))

    def folder_updated(self, key: MeetingKey, *, tree_changed: bool, detached: bool) -> None:
        if self._closed or key not in self._saved:
            return
        if tree_changed:
            self._edited(key, True)
        tree = self._opened.get(key)
        if tree is None:
            return
        if detached:
            self._image_checks.add(key)
        if tree_changed:
            tree.refresh()
        else:
            # A sync client can replace or remove bytes without editing a row.
            tree.invalidate_files()

    def _edited(self, key: MeetingKey, _success: bool) -> None:
        if not self._closed and key in self._saved:
            self._submit(MeetingCommand("read", self._profile, self._token, key))

    @Slot()
    def _browse(self) -> None:
        self.cardsChanged.emit()
        if self._loaded and self.automatic:
            for key in self._browsed():
                if key not in self._saved and key not in self._states:
                    self._prepare(key)

    @Slot()
    def _auto_changed(self) -> None:
        if self.automatic:
            self._synchronize()
            for snapshot in self._saved.values():
                if self._eligible(snapshot.key):
                    self._inspect(snapshot)
        else:
            self._cancel_selections(automatic_only=True)
            self._automatic_urls.clear()
            self._download.cancel(_AUTO_OWNER)
            for key, request in list(self._pending.items()):
                if not request.manual and not request.maintenance:
                    request.cancel()
                    del self._pending[key]
            self.cardsChanged.emit()

    def _synchronize(self) -> None:
        if self._closed or not self._loaded:
            return
        self._browse()
        for monday in (self._weeks.current, self._weeks.current + timedelta(days=7)):
            for key in self._keys(monday):
                if key.kind == "memorial":
                    continue
                if self.automatic and key not in self._saved:
                    self._prepare(key)

    def _eligible(self, key: MeetingKey) -> bool:
        return (
            self.automatic
            and key.kind != "memorial"
            and key.day in (self._weeks.current, self._weeks.current + timedelta(days=7))
        )

    def _prefetch(self, saved: Snapshot, *, inspected: bool = False) -> None:
        if not self._eligible(saved.key):
            return
        for source in saved.sources:
            if not source.eligible or source.url in self._automatic_urls or not valid_url(source.url):
                continue
            status = self._transfers.get(source.url, REMOTE).state_for(source.cache_checksum)
            if status in _ACTIVE:
                self._enqueue(source, manual=False)
            elif inspected and status == "remote":
                self._request_download(saved.key, source, manual=False)

    def _manual_download(self, key: MeetingKey, occurrence: str) -> None:
        if self._closed or key not in self._opened:
            return
        node = self._opened[key].tree.by_id[occurrence]
        if saved := self._saved.get(key):
            for source in saved.sources:
                if (
                    source.key == occurrence
                    and source.url == node.path
                    and source.cache_checksum == node.details.checksum
                ):
                    self._request_download(key, source, manual=True)
                    return
        self._download.request(node.path, title=node.title, checksum=node.details.checksum)

    def _enqueue(self, source: Source, *, manual: bool) -> None:
        if manual:
            self._download.request(source.url, title=source.title, checksum=source.checksum)
        elif source.url not in self._automatic_urls:
            self._automatic_urls.add(source.url)
            self._download.request(
                source.url, automatic=True, owner=_AUTO_OWNER, title=source.title, checksum=source.checksum
            )

    def _cancel_selections(self, *, automatic_only: bool = False) -> None:
        for identity, selection in list(self._selecting.items()):
            if not automatic_only or not selection.manual:
                selection.stop.set()
                del self._selecting[identity]
                key, url = identity
                if key in self._opened and url not in self._transfers:
                    self._opened[key].transfer(url, REMOTE)

    def _request_download(self, key: MeetingKey, source: Source, *, manual: bool) -> None:
        identity = key, source.url
        if pending := self._selecting.get(identity):
            pending.manual |= manual
            return
        preferred = self._preferences.data.options.video_quality
        status = self._transfers.get(source.url)
        if (status and status.state in _ACTIVE) or not source.needs_quality(preferred):
            self._enqueue(source, manual=manual)
            return

        # Automatic requests already passed the meeting's batched cache inspection.
        catalog = self._assets.catalog if manual else None
        if manual:
            self._opened[key].transfer(source.url, Transfer("queued"))

        def selected(result: Resolution | str | None) -> None:
            status = self._transfers.get(source.url)
            if status and status.state != "error":
                del self._selecting[identity]
                return
            if not isinstance(result, Resolution):
                del self._selecting[identity]
                if result:
                    self._transfer(source.url, "ready", 1.0, result)
                else:
                    self._transfer(source.url, "error", 0.0, "")
                return
            patches = tuple(
                replace(result, source=item)
                for item in self._saved[key].sources
                if item.url == source.url and item.ref == source.ref and item.media_type == source.media_type
            )
            if not patches:
                del self._selecting[identity]
                return
            selection.command = MeetingCommand("resolve", self._profile, self._token, key, patches=patches)
            self._submit(selection.command)

        stop = self.tasks.start(
            lambda stop: preparation.video_download(catalog, key, source, preferred, stop),
            selected,
            2 if manual else 0,
        )
        selection = self._selecting[identity] = VideoSelection(source, stop, manual)

    def _selection_saved(self, result: MeetingResult) -> None:
        command = result.command
        if not command.key or not command.patches:
            return
        first = command.patches[0]
        identity = command.key, first.source.url
        selection = self._selecting.get(identity)
        if not selection or selection.command is not command:
            return
        del self._selecting[identity]
        if result.error:
            self._transfer(first.source.url, "error", 0.0, "")
            return
        if first.source.url not in self._transfers and command.key in self._opened:
            self._opened[command.key].transfer(first.source.url, REMOTE)
        if selection.manual and result.snapshots:
            # Only request the committed URL if the occurrence survived concurrent edits.
            keys = {patch.source.key for patch in command.patches}
            for source in result.snapshots[0].sources:
                if source.key in keys and source.url == first.url and source.ref == first.source.ref:
                    self._enqueue(source, manual=True)
                    break

    @Slot(str, str, float, str, str)
    def _transfer(self, url: str, state: str, progress: float, path: str, checksum: str = "") -> None:
        previous = self._transfers.get(url)
        if state not in _ACTIVE:
            self._automatic_urls.discard(url)
        status = (previous or REMOTE).advance(state, progress, path, checksum)
        self._publish(url, status)
        if state in _ACTIVE and (not previous or previous.state not in _ACTIVE):
            self._join_transfer(url)

    def _publish(self, url: str, status: Transfer) -> None:
        if status.state == "remote":
            self._transfers.pop(url, None)
        else:
            self._transfers[url] = status
        for tree in self._opened.values():
            tree.transfer(url, status)

    def _join_transfer(self, url: str) -> None:
        # Another owner can reserve the URL during either cache inspection or JW lookup.
        for identity, selection in list(self._selecting.items()):
            if identity[1] == url and not selection.command:
                selection.stop.set()
                del self._selecting[identity]
                if selection.manual:
                    self._enqueue(selection.source, manual=True)
        if self.automatic and url not in self._automatic_urls and not self._closed:
            for saved in self._saved.values():
                if self._eligible(saved.key):
                    for source in saved.sources:
                        if source.eligible and source.url == url:
                            self._enqueue(source, manual=False)
                            return

    def _can_repair(self, key: MeetingKey) -> bool:
        return not self._policy.auto_recover_images and key in self._missing

    def _can_update(self, snapshot: Snapshot) -> bool:
        return not self._policy.auto_update and (not snapshot.complete or snapshot.key in self._updates)

    @Slot(str)
    def repair(self, kind: str) -> None:
        self._manual(kind, Operation.REPAIR)

    @Slot(str)
    def update(self, kind: str) -> None:
        self._manual(kind, Operation.UPDATE)

    def _manual(self, kind: str, operation: Operation) -> None:
        for key in self._keys(self._weeks.selected):
            if key.kind != kind or key in self._pending or key not in self._saved:
                continue
            allowed = (
                self._can_repair(key) if operation == Operation.REPAIR else self._can_update(self._saved[key])
            )
            if allowed:
                self._prepare(key, manual=True, operation=operation)

    def _prepare(
        self, key: MeetingKey, *, manual: bool = False, operation: Operation = Operation.MAINTAIN
    ) -> None:
        if self._closed or self._waiting_for_language:
            return
        if request := self._pending.get(key):
            request.manual |= manual
            return
        saved = self._saved.get(key)

        lease = self._assets.lease()

        def work(stop: Event) -> preparation.Prepared:
            return preparation.prepare(
                key,
                saved,
                self._database,
                self._cache,
                stop,
                lambda value: self._progress.emit(key, stop, value),
                policy=self._policy,
                operation=operation,
                assets=lease,
            )

        stop = self.tasks.start(work, partial(self._prepared, key), 2 if manual else -1 if saved else 0)
        self._pending[key] = Request(stop, manual, saved is not None, lease)
        if not saved or manual:
            self.cardsChanged.emit()

    @Slot(object, object, int)
    def _report(self, key: MeetingKey, stop: Event, progress: int) -> None:
        request = self._pending.get(key)
        if request and request.stop is stop and request.progress != progress:
            request.progress = progress
            if not request.maintenance and key in self._browsed():
                self.cardsChanged.emit()

    def _finish_request(self, key: MeetingKey) -> None:
        self._pending.pop(key, None)
        if key in self._image_checks:
            self._opened[key].invalidate_files()

    def _prepared(self, key: MeetingKey, result: preparation.Prepared | None) -> None:
        request = self._pending[key]
        lease = request.lease
        assert lease
        if result and result.restored:
            self._files_changed()
        elif result and result.status == "repaired" and key in self._opened:
            # Another meeting may have restored shared bytes since the scan.
            self._opened[key].invalidate_files()
        if result and (result.edition or result.bindings):
            request.lease = None  # The storage worker releases the pin after commit or rollback.
            self._submit(
                MeetingCommand(
                    "baseline" if result.status == "baseline" else "publish" if result.edition else "bind",
                    self._profile,
                    self._token,
                    key,
                    result.edition,
                    patches=result.bindings,
                    lease=lease,
                )
            )
            return
        lease.close()
        if result and result.cover:
            self._submit(MeetingCommand("cover", self._profile, self._token, key, cover=result.cover))
            return
        self._finish_request(key)
        if result:
            if result.missing:
                self._missing.add(key)
            else:
                self._missing.discard(key)
            if result.status == "update_available":
                self._updates.add(key)
            elif result.status == "unchanged":
                self._updates.discard(key)
        self._states[key] = result.status if result else "error"
        if not self._pending:
            self._collect()
        self.cardsChanged.emit()

    def _matches(self, key: MeetingKey) -> bool:
        return self._language == key.language and (self._sign == key.sign or key.kind == "memorial")

    @Slot(object)
    def completed(self, result: MeetingResult) -> None:
        command = result.command
        if command.token != self._token or self._closed:
            return
        if command.action == "resolve":
            self._selection_saved(result)
        if command.action == "catalog":
            self._loaded = True
            if result.error:
                self._states.update(dict.fromkeys(self._browsed(), "error"))
            self._saved_signs = {item.key.language for item in result.snapshots if item.key.sign}
            if self._languages.sign_language(self._language) is None:
                self._sign = self._language in self._saved_signs
        if command.action in ("publish", "cover", "bind", "baseline") and command.key:
            self._finish_request(command.key)
            if result.error:
                self._states[command.key] = "error"
            elif command.action == "publish":
                self._updates.discard(command.key)
                self._missing.discard(command.key)
        for snapshot in result.snapshots:
            key = snapshot.key
            if not self._matches(key):
                continue
            old = self._saved.get(key)
            self._saved[key] = snapshot
            if key in self._opened:
                self._apply_commands(self._opened[key], snapshot)
            if command.action in ("publish", "resolve", "bind") and key in self._opened and old != snapshot:
                self._opened[key].refresh()
            elif command.action == "publish" and key in self._opened:
                # A fresh edition can republish missing bytes at the same path.
                self._opened[key].invalidate_files()
            self._inspect(snapshot)
            if (
                command.action == "baseline"
                or (command.action == "bind" and old != snapshot)
                or (command.action == "cover" and command.cover and snapshot.cover == command.cover.uri)
            ):
                # Resume ordinary revision checks after the offline artwork repair.
                self._prepare(key)
            if command.action in ("catalog", "publish"):
                self._resolve(snapshot)
            elif command.action == "read" and old and old.can_restore and not snapshot.can_restore:
                # A restored occurrence may need a URL or an illustration evicted while hidden.
                if any(s.needs_resolution for s in snapshot.sources):
                    self._resolve(snapshot)
                if key in self._opened and any(s.publication_image for s in snapshot.sources):
                    self._image_checks.add(key)
                    self._opened[key].invalidate_files()
        if command.action == "catalog" and not result.error:
            self._maintain()
        if not self._pending and command.action != "resolve" and not result.error:
            self._collect()
        self.cardsChanged.emit()

    def _inspect(self, snapshot: Snapshot) -> None:
        revision = self._files_revision

        def checked(results: dict[str, Transfer] | None) -> None:
            if revision != self._files_revision or self._saved.get(snapshot.key) is not snapshot:
                return
            if results is None:
                return
            for url, hit in inspection.current(self._transfers, results):
                self._publish(url, hit)
            self._prefetch(snapshot, inspected=True)

        # Join existing jobs immediately, even when no file needs a cache lookup.
        self._prefetch(snapshot)
        inspection = CacheInspection(
            self._transfers, ((s.url, s.cache_checksum) for s in snapshot.sources if valid_url(s.url))
        )
        if inspection.pending:
            catalog = self._assets.catalog
            self.tasks.start(lambda _: inspection.lookup(catalog), checked, 1)

    def _resolve(self, snapshot: Snapshot) -> None:
        key = snapshot.key
        if previous := self._resolving.pop(key, None):
            previous.set()
        pending = tuple(source for source in snapshot.sources if source.needs_resolution)
        if key in self._opened:
            self._opened[key].set_resolving(bool(pending))
        if not pending:
            return

        preferred = self._preferences.data.options.video_quality

        def work(stop: Event) -> None:
            preparation.resolve(
                key, pending, stop, lambda patches: self._resolved.emit(key, stop, patches), preferred
            )

        def done(_: None) -> None:
            self._resolving.pop(key, None)
            if key in self._opened:
                self._opened[key].set_resolving(False)

        self._resolving[key] = self.tasks.start(work, done)

    @Slot(object, object, object)
    def _apply_links(self, key: MeetingKey, stop: Event, patches: tuple[Resolution, ...]) -> None:
        if not stop.is_set() and self._resolving.get(key) is stop:
            self._submit(MeetingCommand("resolve", self._profile, self._token, key, patches=patches))

    def _collect(self) -> None:
        if self._closed:
            return
        if self._collecting:
            self._collect_again = True
            return
        self._collecting = True
        current = self._weeks.current
        language = self._language

        def finished(_: None) -> None:
            self._collecting = False
            if self._collect_again:
                self._collect_again = False
                self._collect()

        self.tasks.start(
            lambda stop: collect(
                self._database,
                stop,
                cache=self._cache,
                current=current,
                language=language,
                policy=self._policy,
            ),
            finished,
            -2,
        )

    def _files_changed(self) -> None:
        for tree in self._opened.values():
            tree.invalidate_files()

    @Property(QObject, constant=True)
    def sharedDownloads(self) -> SharedDownloads:
        return self._files

    @Slot(object)
    def _removed(self, paths: frozenset[str]) -> None:
        if self._closed:
            return
        self._files_revision += 1
        removed = {Path(path) for path in paths}
        for url, status in tuple(self._transfers.items()):
            if status.path and Path(status.path) in removed:
                self._transfer(url, "remote", 0.0, "")
        for key, snapshot in self._saved.items():
            if any(s.media_type == "image" and s.url in paths for s in snapshot.sources):
                self._missing.add(key)
        self._files_changed()
        self.cardsChanged.emit()

    def close(self) -> None:
        self._closed = True
        for request in self._pending.values():
            request.cancel()
        self._cancel_selections()
        self.tasks.close()
