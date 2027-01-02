"""Serialize profile and tree commands on the thread that owns the SQLite connection."""

import sqlite3
from concurrent.futures import Future
from dataclasses import dataclass, replace
from logging import getLogger
from pathlib import Path
from queue import SimpleQueue
from threading import Event

from PySide6.QtCore import QObject, QThread, Signal

from solin.core.cameras import vault

from ..ingest.assets import collect as collect_imports
from ..media_panel.storage import GroupCommand, GroupResult
from ..media_tree.operations import Receipt, Request, perform
from ..meetings.storage import MeetingCommand, MeetingResult
from ..playlists.repository import CatalogCommand, CatalogResult
from ..timer.custom_schedule import TimerOperationError
from ..timer.operations import TimerRequest, TimerResult
from .legacy import LegacySource
from .media_migration import migrate_media
from .model import Changes, ProfileData
from .repository import DuplicateName, ProfileRepository
from .transfer import Preview


@dataclass(frozen=True)
class Command:
    action: str
    profile_id: str = ""
    name: str = ""
    values: ProfileData = ProfileData()
    changes: Changes | None = None
    skip_import: bool = False
    path: Path | None = None

    def replaces_session(self, active_id: str) -> bool:
        return self.action in ("open", "leave") or (self.action == "remove" and self.profile_id == active_id)


@dataclass(frozen=True)
class Result:
    command: Command
    catalog: dict[str, str] | None = None
    selected: str = ""
    values: ProfileData = ProfileData()
    error: str = ""
    preview: Preview | None = None


def execute(store: ProfileRepository, command: Command) -> Result:
    key = command.profile_id
    match command.action:
        case "save":
            assert command.changes is not None
            store.update(key, command.changes)
        case "start" | "leave":
            catalog = store.load_catalog()
            if command.action == "start" and len(catalog) == 1:
                key = next(iter(catalog))
                return Result(command, catalog, key, store.load(key))
            return Result(command, catalog)
        case "open":
            return Result(command, selected=key, values=store.load(key))
        case "create":
            key = store.create(command.name, command.values)
            return Result(command, selected=key, values=store.load(key))
        case "rename":
            store.rename(key, command.name)
        case "remove":
            for reference in store.remove(key):
                vault.discard(key, reference)
        case "profileWrite":
            assert command.path is not None
            store.export_profile(key, command.path)
        case "profileRead":
            assert command.path is not None
            return Result(command, preview=store.inspect_profile(command.path))
        case "profileImport":
            key, name = store.confirm_import()
            return Result(replace(command, profile_id=key, name=name))
        case "cancelImport":
            store.cancel_import()
        case _:
            raise ValueError(command.action)
    return Result(command)


class StorageWorker(QThread):
    completed = Signal(object)
    treeCompleted = Signal(object)
    catalogCompleted = Signal(object)
    meetingCompleted = Signal(object)
    timerCompleted = Signal(object)
    panelGroupsCompleted = Signal(object)

    def __init__(self, path: Path, parent: QObject, *, legacy: LegacySource | None = None):
        super().__init__(parent)
        self._path = path
        self._stop = Event()
        self._legacy = legacy
        self._requests: SimpleQueue[
            tuple[Command, Future[Result]]
            | CatalogCommand
            | Request
            | MeetingCommand
            | TimerRequest
            | GroupCommand
            | None
        ] = SimpleQueue()

    def submit(self, command: Command) -> Future[Result]:
        # The Qt event loop may have stopped when shutdown needs the last save result.
        receipt = Future[Result]()
        self._requests.put((command, receipt))
        return receipt

    @property
    def database(self) -> Path:
        return self._path

    def submit_catalog(self, command: CatalogCommand) -> None:
        self._requests.put(command)

    def submit_meeting(self, command: MeetingCommand) -> None:
        self._requests.put(command)

    def submit_timer(self, request: TimerRequest) -> None:
        self._requests.put(request)

    def submit_tree(self, command: Request) -> None:
        self._requests.put(command)

    def submit_panel_groups(self, command: GroupCommand) -> None:
        self._requests.put(command)

    def finish(self) -> None:
        self._stop.set()
        self.requestInterruption()
        self._requests.put(None)
        self.wait()

    def run(self) -> None:
        store = ProfileRepository(self._path, stop=self._stop)
        migrate_downloads = True
        try:
            while (request := self._requests.get()) is not None:
                if isinstance(request, CatalogCommand):
                    try:
                        playlists = store.playlists(request)
                    except Exception:
                        getLogger(__name__).exception("Playlist operation failed")
                        playlists = CatalogResult(request, error="storage")
                    self.catalogCompleted.emit(playlists)
                    del playlists, request
                    continue
                if isinstance(request, GroupCommand):
                    try:
                        groups = store.panel_groups(request)
                    except Exception:
                        # The panel falls back to the state of the tree.
                        getLogger(__name__).exception("Media panel operation failed")
                        store.reset_connection()
                        groups = GroupResult(request)
                    self.panelGroupsCompleted.emit(groups)
                    del groups, request
                    continue
                if isinstance(request, TimerRequest):
                    try:
                        timer = store.timer(request)
                    except TimerOperationError as exc:
                        timer = TimerResult(request, error=exc.code)
                    except Exception:
                        getLogger(__name__).exception("Timer operation failed")
                        store.reset_connection()
                        timer = TimerResult(request, error="storage")
                    self.timerCompleted.emit(timer)
                    del timer, request
                    continue
                if isinstance(request, MeetingCommand):
                    try:
                        if migrate_downloads and request.action == "catalog":
                            # Preserve source names and URLs before expiring older trees.
                            try:
                                migrate_media(self._path, self.isInterruptionRequested)
                                migrate_downloads = self.isInterruptionRequested()
                            except (OSError, sqlite3.Error):
                                # Keep the source rows for a retry without blocking saved meetings.
                                getLogger(__name__).warning("Shared media upgrade deferred", exc_info=True)
                            if migrate_downloads:
                                request = replace(request, oldest=None)
                        meeting = store.meeting(request)
                    except Exception:
                        getLogger(__name__).exception("Meeting operation failed")
                        store.reset_connection()
                        meeting = MeetingResult(request, error=True)
                    finally:
                        if request.lease:
                            request.lease.close()
                    self.meetingCompleted.emit(meeting)
                    del meeting, request
                    continue
                if isinstance(request, Request):
                    try:
                        tree = perform(request, store.tree)
                    except Exception:
                        getLogger(__name__).exception("Media tree operation failed")
                        store.reset_connection()
                        tree = Receipt(request, error="storage")
                    self.treeCompleted.emit(tree)
                    del tree, request
                    continue
                command, receipt = request
                importing = False
                try:
                    if (
                        command.action == "start"
                        and not command.skip_import
                        and self._legacy is not None
                        and (self._legacy.force or store.needs_profile_import())
                    ):
                        importing = True
                        store.import_profiles(self._legacy.read())
                        importing = False
                    result = execute(store, command)
                    if command.action == "start" and not result.error:
                        try:
                            collect_imports(self._path)
                        except (OSError, sqlite3.Error):
                            getLogger(__name__).warning("Import cleanup deferred", exc_info=True)
                except DuplicateName:
                    result = Result(command, error="duplicate")
                except Exception:
                    # Complete every receipt even if a storage adapter fails unexpectedly.
                    getLogger(__name__).exception("Profile operation failed: %s", command.action)
                    store.reset_connection()
                    reason = "import" if importing else "storage"
                    if command.action in ("profileRead", "profileWrite", "profileImport"):
                        reason = command.action
                    result = Result(command, error=reason)
                receipt.set_result(result)
                self.completed.emit(result)
        finally:
            store.close()
