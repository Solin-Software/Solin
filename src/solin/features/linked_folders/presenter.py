"""Profile-scoped observation and delivery of linked folders to the desktop."""

from collections.abc import Callable
from functools import partial
from pathlib import Path
from threading import Event

from PySide6.QtCore import Property, QFileSystemWatcher, QObject, QThread, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices

from solin.core.media.assets.service import MediaAssetService
from solin.core.media.catalog import MediaCatalog
from solin.core.media.downloads import DownloadService

from ..media_tree.controller import MediaTree
from ..media_tree.domain import Policy
from ..meetings.presenter import Meetings
from ..meetings.records import MeetingKey
from ..playlists.presenter import PlaylistCatalog
from ..playlists.repository import CatalogCommand
from ..profiles.preferences import Preferences
from .reconcile import ScanOptions
from .workspace import Action, FolderWorker, Report, State


class Observation(QObject):
    changed = Signal(str)
    failed = Signal()

    @Slot()
    def start(self) -> None:
        self.watcher = QFileSystemWatcher(self)
        self.watcher.directoryChanged.connect(self.changed)
        self.watcher.fileChanged.connect(self.changed)

    @Slot(object)
    def watch(self, paths: frozenset[str]) -> None:
        current = set(self.watcher.directories() + self.watcher.files())
        if removed := current - paths:
            self.watcher.removePaths(list(removed))
        if added := paths - current:
            if self.watcher.addPaths(list(added)):
                self.failed.emit()
                return
            # Close the gap between enumeration and registration.
            self.changed.emit("")


class FolderBinding(QObject):
    changed = Signal()

    def __init__(self, owner: "LinkedFolders", tree: MediaTree):
        super().__init__(tree)
        self.owner = owner
        self.tree = tree
        owner.changed.connect(self.changed)

    @property
    def state(self) -> State:
        return self.owner.states.get(self.tree.context, State())

    @Property(list, notify=changed)
    def managedPaths(self) -> list[str]:
        return list(self.state.managed)

    @Property(str, notify=changed)
    def version(self) -> str:
        return self.state.version

    @Property(bool, notify=changed)
    def configured(self) -> bool:
        return bool(self.owner.configured)

    @Property(bool, notify=changed)
    def available(self) -> bool:
        return bool(self.owner.available)

    @Property(bool, notify=changed)
    def busy(self) -> bool:
        return bool(self.owner.busy)

    @Property(bool, notify=changed)
    def exists(self) -> bool:
        return self.state.exists

    @Property(bool, notify=changed)
    def active(self) -> bool:
        return self.state.active

    @Property(str, notify=changed)
    def path(self) -> str:
        return self.state.path

    @Property(str, notify=changed)
    def status(self) -> str:
        if not self.owner.available:
            return str(self.owner.status)
        if self.tree.context not in self.owner.states:
            return "checking"
        return self.state.status

    @Slot(str)
    def perform(self, operation: str) -> None:
        if operation == "open":
            self.owner.showFolder(self.tree.context)
        elif operation == "refresh":
            self.owner.refresh()
        elif (
            operation in {"create", "enable", "disable", "remove"}
            and self.tree.ready
            and not self.tree.saving
        ):
            # The meeting can change independently while its folder is absent.
            revision = self.tree.property("revision") if operation in {"create", "enable"} else None
            self.owner.execute(operation, self.tree.context, revision=revision)


class LinkedFolders(PlaylistCatalog):
    availabilityChanged = Signal()
    meetingFailed = Signal(str, arguments=["reason"])
    _watch = Signal(object)

    def __init__(
        self,
        profile: str,
        database: Path,
        preferences: Preferences,
        meetings: Meetings,
        factory: Callable[[str, Policy], MediaTree],
        assets: MediaAssetService,
        downloads: DownloadService,
        catalog: MediaCatalog,
        parent: QObject,
    ):
        super().__init__(profile, factory, assets, downloads, catalog, parent)
        self.changed.connect(self.availabilityChanged)
        self._worker = FolderWorker(database, profile)
        self._settings = preferences
        self._meetings = meetings
        self._keys: tuple[MeetingKey, ...] = ()
        self._root = ""
        self._status = ""
        self._available = False
        self._office = False
        self._closed = False
        self._scan: Event | None = None
        self.states: dict[str, State] = {}
        self._timer = QTimer(self, singleShot=True)
        self._timer.timeout.connect(self._run)
        self._delay = 1000
        self._thread = QThread(self)
        self._thread.finished.connect(self.tasks.idle)
        self._observer: Observation | None = None
        self._paths: set[str] = set()
        self._modified: set[Path] = set()
        self._full = False

    def start(self) -> None:
        self._settings.linkedFolderPathChanged.connect(self._connect)
        self._settings.scheduleChanged.connect(self.refresh)
        self._meetings.cardsChanged.connect(self._meetings_changed)
        self._connect()

    def bind(self, tree: MediaTree) -> None:
        if tree.context.startswith(("meeting:mwb:", "meeting:wt:", "linked:")):
            tree.attach_folder(FolderBinding(self, tree))
            if tree.context.startswith("meeting:"):
                tree.saved.connect(partial(self._edited, tree.context))

    def _edited(self, key: str, success: bool) -> None:
        if success and (state := self.states.get(key)) and state.exists:
            self._event(state.path)

    def office_changed(self, available: bool) -> None:
        if available != self._office:
            self._office = available
            self.refresh()

    def _meetings_changed(self) -> None:
        if self._keys != self._meetings.linked_meetings():
            self.refresh()

    def _connect(self) -> None:
        self._timer.stop()
        if self._scan:
            self._scan.set()
            self._scan = None
        self._pending = None
        self._paths.clear()
        self._modified.clear()
        self._full = False
        self._watch.emit(frozenset())
        self._root = self._settings.data.options.linked_folder_path or ""
        for key in tuple(self._trees):
            self.invalidate(key)
        self.items.clear()
        self.states.clear()
        self._available = False
        self._status = "checking" if self._root else ""
        self.changed.emit()
        if self._root:
            if not self._observer:
                observer = self._observer = Observation()
                observer.moveToThread(self._thread)
                self._thread.started.connect(observer.start)
                self._thread.finished.connect(observer.deleteLater)
                self._watch.connect(observer.watch)
                observer.changed.connect(self._event)
                observer.failed.connect(self._retry)
                self._thread.start()
            self.refresh()

    @Property(bool, notify=availabilityChanged)
    def configured(self) -> bool:
        return bool(self._root)

    @Property(bool, notify=availabilityChanged)
    def available(self) -> bool:
        return self._available

    @Property(str, notify=availabilityChanged)
    def status(self) -> str:
        return self._status

    def _entry_details(self, key: str) -> dict[str, str]:
        state = self.states[key]
        return dict(folderPath=state.path, folderVersion=state.version)

    def _fail(self, key: str, reason: str) -> None:
        if key.startswith("meeting:"):
            self.meetingFailed.emit(reason)
        else:
            self.failed.emit(reason)

    @Slot(str)
    def showFolder(self, key: str) -> None:
        state = self.states.get(key)
        if not state or not state.exists or not self._available or self._closed:
            return

        def opened(success: bool) -> None:
            if not success and self.states.get(key) == state:
                self._fail(key, "error")

        self.tasks.start(
            lambda stop: (
                not stop.is_set()
                and Path(state.path).is_dir()
                and QDesktopServices.openUrl(QUrl.fromLocalFile(state.path))
            ),
            opened,
        )

    @Slot(str)
    def resetSync(self, key: str) -> None:
        if key in self.items:
            self.execute("reset", key)

    @Slot(str, str, str)
    def change(self, action: str, key: str, name: str) -> None:
        if action == "create" or key in self.items and action in {"rename", "remove"}:
            self.execute(action, "" if action == "create" else key, name)

    def execute(self, operation: str, key: str, name: str = "", *, revision: int | None = None) -> None:
        if self.frozen or not self._available or self._pending or (key and key not in self.states):
            self._fail(key, "busy")
            return
        state = self.states.get(key, State())
        self._pending = CatalogCommand(self.profile, operation, key, name)
        self._action = Action(
            operation,
            key,
            name,
            state.path,
            state.revision if revision is None else revision,
            state.generation,
            state.identity,
        )
        self.changed.emit()
        self.refresh()

    @Slot()
    def refresh(self, success: bool = True) -> None:
        if success:
            self._event("")

    @Slot(str)
    def _event(self, path: str) -> None:
        if not self._root or self._closed:
            return
        if path and Path(path) != Path(self._root) and Path(path).is_relative_to(self._root):
            self._modified.add(Path(self._root) / Path(path).relative_to(self._root).parts[0])
        else:
            self._full = True
        if not self._scan and not self.frozen:
            self._timer.start(120 if path else 0)

    @Slot()
    def _retry(self) -> None:
        if self._root and not self._closed and not self._timer.isActive():
            self._full = True
            self._timer.start(self._delay)
            self._delay = min(60000, self._delay * 2)

    @Slot()
    def _run(self) -> None:
        if self._closed or not self._root or self.frozen or self._scan:
            return
        root = Path(self._root)
        keys = self._keys = self._meetings.linked_meetings()
        schedule = self._settings.data.schedule
        options = ScanOptions(
            self._settings.media_code, self._settings.data.options.video_quality, self._office
        )
        action = self._action if self._pending else Action()
        only = frozenset() if self._full else frozenset(self._modified)
        self._full = False
        self._modified.clear()
        worker = self._worker
        self._scan = self.tasks.start(
            lambda stop: worker.scan(root, keys, schedule, options, action, stop, only),
            partial(self._complete, action, only),
        )

    def _complete(self, action: Action, only: frozenset[Path], report: Report | None) -> None:
        self._scan = None
        if action.operation:
            self._pending = None
        if not report:
            report = Report(error="error", available=False)
        self._available = report.available
        if report.available:
            # Only invalidate paths actually scanned, before merging untouched folders.
            scanned = {
                key
                for key, state in report.states.items()
                if state.exists or (key in self.states and self.states[key].exists)
            }
            if only:

                def unaffected(value: str) -> bool:
                    return not any(Path(value).is_relative_to(folder) for folder in only)

                report.watched.update(x for x in self._paths if unaffected(x))
                for key, state in self.states.items():
                    if key not in report.states and unaffected(state.path):
                        report.states[key] = state
                        if key in self.items:
                            report.entries.append(self.items[key])
            for key, state in report.states.items():
                if (
                    state.status in {"permission_denied", "io", "in_use"}
                    and state.status != self.states.get(key, State()).status
                    and not action.operation
                ):
                    self._fail(key, state.status)
            self.states = report.states
            self.items = {e.context: e for e in sorted(report.entries, key=lambda e: e.name.casefold())}
            for key in tuple(self._trees):
                if key not in self.items:
                    self.invalidate(key)
                elif key in report.changed:
                    self._trees[key].refresh()
                elif key in scanned:
                    self._trees[key].invalidate_files()
            for meeting in self._keys:
                key = meeting.context
                if key in scanned:
                    self._meetings.folder_updated(
                        meeting, tree_changed=key in report.changed, detached=key in report.detached
                    )
            self._paths = report.watched
            self._watch.emit(frozenset(self._paths))
        problems = {
            state.status for key, state in self.states.items() if key.startswith("linked:") and state.status
        }
        self._status = (
            report.error
            if not report.available
            else ("pending" if problems == {"pending"} else "error" if problems else "")
        )
        self.changed.emit()
        if action.operation:
            if report.error:
                self._fail(action.key, report.error)
            self.saved.emit(not report.error)
        if report.created and not self.frozen:
            self.open(report.created)
        if self._full or self._modified:
            self._timer.start(100)
        elif not self._available or any(s.status for s in self.states.values()):
            self._retry()
        else:
            self._delay = 1000

    def freeze(self, frozen: bool) -> None:
        self.frozen = frozen
        if not frozen:
            self.refresh()

    @property
    def running(self) -> bool:
        return self.tasks.running or (self._closed and self._thread.isRunning())

    def close(self) -> None:
        self._closed = True
        self._timer.stop()
        self.tasks.close()
        self._thread.quit()

    def shutdown(self) -> None:
        self.close()
        self._thread.wait()
        self.tasks.shutdown()
