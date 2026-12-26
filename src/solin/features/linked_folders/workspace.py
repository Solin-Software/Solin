"""Serialized filesystem work for one profile's linked documents."""

import shutil
import sqlite3
from dataclasses import dataclass, field, replace
from datetime import timedelta
from logging import getLogger
from pathlib import Path
from threading import Event

from solin.core.linked_sync.activation import ActivationStore
from solin.core.linked_sync.journal import JournalReplica, JournalUnavailable
from solin.core.media.deletion import MediaDeletionError, deletion_guard

from ..meetings.model import Schedule
from ..meetings.records import MeetingKey
from ..playlists.repository import Entry
from . import scanner, storage
from .files import detach_cache, reconcile_files, safe_directory
from .migration import finish_migration, legacy_seed
from .reconcile import ScanOptions, discover, synchronize
from .storage import Document, StaleDocument

log = getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Action:
    operation: str = ""
    key: str = ""
    name: str = ""
    path: str = ""
    revision: int = 0
    generation: str = ""
    identity: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class State:
    path: str = ""
    exists: bool = False
    active: bool = False
    status: str = ""
    revision: int = 0
    generation: str = ""
    managed: tuple[str, ...] = ()
    identity: tuple[int, ...] = ()

    @property
    def version(self) -> str:
        return f"{self.revision}:{self.generation}:{self.identity}"


@dataclass(slots=True)
class Report:
    entries: list[Entry] = field(default_factory=list)
    states: dict[str, State] = field(default_factory=dict)
    watched: set[str] = field(default_factory=set)
    changed: set[str] = field(default_factory=set)
    detached: set[str] = field(default_factory=set)
    error: str = ""
    available: bool = True
    created: str = ""


def subject(key: MeetingKey, issue: str) -> dict[str, str]:
    return dict(
        tree_key=f"{key.context.removeprefix('meeting:')}:{issue}",
        pub_type=key.kind,
        monday=key.day.isoformat(),
        meeting_tag="MW" if key.kind == "mwb" else "WE",
    )


def meeting_path(
    root: Path, key: MeetingKey, folders: tuple[scanner.Folder, ...], schedule: Schedule | None
) -> Path:
    midweek = key.kind == "mwb"
    slot = (schedule.midweek if midweek else schedule.weekend) if schedule else None
    day = key.day + timedelta(days=(slot.day - 1) % 7 if slot else 0)
    tag = "MW" if midweek else "WE"
    found = [f.path for f in folders if f.monday == key.day and f.meeting_tag == tag]
    if len(found) > 1:
        raise ValueError("Ambiguous meeting folders")
    return found[0] if found else root / f"{day.isoformat()} {tag}"


def _identity(folder: Path) -> tuple[int, ...]:
    info = folder.stat(follow_symlinks=False)
    return info.st_dev, info.st_ino, info.st_mtime_ns


def _observe(folder: Path, report: Report) -> None:
    report.watched.add(str(folder))
    for part in (".solin_sync", ".solin_cache", ".solin_cache/assets"):
        directory = folder / part
        if directory.is_dir():
            safe_directory(directory)
            report.watched.add(str(directory))
    for namespace in ("meeting", "playlist", "resources"):
        directory = folder / ".solin_sync" / namespace
        for candidate in (directory, directory / "documents", directory / "operations"):
            if candidate.is_dir():
                safe_directory(candidate)
                report.watched.add(str(candidate))


def _status(exc: Exception) -> str:
    if isinstance(exc, MediaDeletionError):
        return exc.reason.value
    if isinstance(exc, (JournalUnavailable, StaleDocument)):
        return "pending"
    if isinstance(exc, FileExistsError):
        return "duplicate"
    return "error"


class FolderWorker:
    """Each instance runs on a single serial task lane. No live Qt objects cross this boundary."""

    def __init__(self, database: Path, profile: str):
        self.database = database
        self.profile = profile
        self._replicas: dict[Path, JournalReplica] = {}
        self._activating: set[Path] = set()

    def _guard(self, folder: Path, document_id: str) -> None:
        active = ActivationStore(folder, "meeting").read()
        if active is None and folder in self._activating:
            return
        if not active or active.document_id != document_id:
            raise JournalUnavailable("Meeting activation changed")

    def _replica(self, folder: Path, meeting: bool = False) -> JournalReplica:
        if folder not in self._replicas:
            self._replicas[folder] = JournalReplica(
                folder,
                "meeting" if meeting else "playlist",
                database=self.database,
                publication_guard=(lambda generation: self._guard(folder, generation)) if meeting else None,
            )
        return self._replicas[folder]

    def scan(
        self,
        root: Path,
        keys: tuple[MeetingKey, ...],
        schedule: Schedule | None,
        options: ScanOptions,
        action: Action,
        stop: Event,
        only: frozenset[Path] = frozenset(),
    ) -> Report:
        report = Report()
        try:
            folders = scanner.scan_root(root)
            report.watched.add(str(root))
        except (ValueError, OSError):
            return Report(available=False, error="unavailable")
        if stop.is_set():
            raise InterruptedError
        created = None
        if action.operation == "create" and not action.key:
            try:
                created = scanner.create_folder(root, action.name)
                folders = scanner.scan_root(root)
            except (ValueError, OSError) as exc:
                report.error = "duplicate" if isinstance(exc, ValueError) else _status(exc)
        with storage.connect(self.database) as db:
            jobs: list[tuple[Path, MeetingKey | None]] = [
                (f.path, None) for f in folders if f.kind == "playlist"
            ]
            for key in keys:
                try:
                    folder = meeting_path(root, key, folders, schedule)
                    if action.key == key.context and action.operation in ("create", "enable"):
                        if action.path != str(folder):
                            raise StaleDocument
                        if not folder.is_dir():
                            # Check the observed tree before creating a new directory. The
                            # regular check below also covers edits racing with mkdir.
                            if (
                                storage.load(db, self.profile, folder, key.context).revision
                                != action.revision
                            ):
                                raise StaleDocument
                            folder.mkdir(exist_ok=True)
                    if folder.is_dir():
                        jobs.append((folder, key))
                    else:
                        report.states[key.context] = State(
                            str(folder), revision=storage.load(db, self.profile, folder, key.context).revision
                        )
                except (ValueError, OSError, StaleDocument) as exc:
                    if action.key == key.context:
                        report.error = _status(exc)
                    report.states[key.context] = State(status=_status(exc))
            for folder, meeting in jobs:
                if stop.is_set():
                    raise InterruptedError
                doc = None
                was_shared = False
                before = 0
                context = meeting.context if meeting else ""
                try:
                    safe_directory(folder)
                    if only and folder not in only:
                        continue
                    doc = storage.load(db, self.profile, folder, context)
                    context = doc.context
                    request = action if action.key == context else Action()
                    before = doc.revision
                    was_shared = doc.shared
                    if (
                        request.operation
                        and request.operation not in ("create", "refresh")
                        and (
                            request.path != str(folder)
                            or request.revision != before
                            or request.generation != doc.generation
                            or (request.identity and request.identity != _identity(folder))
                        )
                    ):
                        raise StaleDocument
                    if doc.removing:
                        doc.removing = False
                        storage.save(db, doc)
                        if request.operation:
                            raise StaleDocument
                    if request.operation == "remove":
                        self._remove(db, doc)
                        report.changed.add(context)
                        if meeting:
                            report.states[context] = State(str(folder), revision=doc.revision)
                        continue
                    if request.operation == "rename" and not meeting:
                        if doc.dirty:
                            raise StaleDocument
                        old = folder
                        replica = self._replica(old)
                        with deletion_guard(old):
                            folder = scanner.rename_folder(old, request.name)
                            try:
                                replica.rebind_folder(folder)
                            except Exception:
                                folder.rename(old)
                                raise
                        self._replicas.pop(old, None)
                        self._replicas[folder] = replica
                        doc.folder = folder
                        doc.nodes = tuple(
                            replace(
                                n, path=_rebase(n.path, old, folder), artwork=_rebase(n.artwork, old, folder)
                            )
                            for n in doc.nodes
                        )
                        storage.save(db, doc)
                    try:
                        status = self._update(db, doc, meeting, options, request.operation, stop)
                    finally:
                        self._activating.discard(folder)
                    if created == folder:
                        report.created = context
                    if not meeting:
                        report.entries.append(doc.entry())
                    report.states[context] = State(
                        str(folder),
                        True,
                        doc.shared,
                        status,
                        doc.revision,
                        doc.generation,
                        tuple(str(folder / name) for name, r in doc.sources.items() if r["kind"] == "media"),
                        _identity(folder),
                    )
                    _observe(folder, report)
                    if doc.failed_sources:
                        # Staging a conversion creates temporary directories inside the cache.
                        # Retry on source changes or backoff, never on our own failed attempt.
                        report.watched.discard(str(folder / ".solin_cache"))
                    report.watched.update(
                        str(child)
                        for name in doc.sources.keys() | doc.failed_sources
                        if (child := folder / name).parent == folder
                        and child.is_file()
                        and not child.is_symlink()
                    )
                except InterruptedError:
                    raise
                except Exception as exc:
                    reason = _status(exc)
                    if reason == "pending":
                        log.debug("Linked document reconciliation deferred", exc_info=True)
                    else:
                        log.warning("Linked document update failed", exc_info=True)
                    if action.key == context and action.operation == "rename" and isinstance(exc, ValueError):
                        reason = "duplicate"
                    if action.key == context or not action.operation and not meeting:
                        report.error = reason
                    if doc and doc.revision:
                        doc = storage.load(db, self.profile, doc.folder, context)
                        if not meeting:
                            report.entries.append(doc.entry())
                    report.states[context] = State(
                        str(folder),
                        True,
                        bool(doc and doc.shared),
                        reason,
                        doc.revision if doc else 0,
                        doc.generation if doc else "",
                    )
                    report.watched.add(str(folder))
                # Report committed changes even if a later discovery or cleanup failed.
                # Remote deactivation can leave every path and the revision unchanged.
                if doc and was_shared and not doc.shared:
                    report.detached.add(context)
                if doc and before != doc.revision:
                    report.changed.add(context)
        if action.key and action.key not in report.states and action.key not in report.changed:
            report.error = "conflict"
        live = {Path(state.path) for state in report.states.values() if state.exists}
        if only:
            live.update(path for path, _ in jobs if path not in only)
        self._replicas = {path: r for path, r in self._replicas.items() if path in live}
        return report

    def _update(
        self,
        db: sqlite3.Connection,
        doc: Document,
        meeting: MeetingKey | None,
        options: ScanOptions,
        operation: str,
        stop: Event,
    ) -> str:
        marker = ActivationStore(doc.folder, "meeting")
        active = marker.read() if meeting else None
        metadata = subject(meeting, doc.issue) if meeting else {}
        if meeting and operation == "disable" and (not active or active.document_id != doc.generation):
            raise StaleDocument
        if active and active.subject != metadata:
            raise ValueError("Meeting identity mismatch")
        replica = self._replica(doc.folder, doc.meeting)
        seed = (
            legacy_seed(doc.folder, "meeting", metadata, self.database)
            if meeting and not doc.shared
            else None
        )
        starting = bool(meeting and (operation == "enable" or seed is not None) and not active)
        if starting:
            self._activating.add(doc.folder)
        resetting = not meeting and operation == "reset"
        if meeting and not active and not starting:
            if doc.shared:
                self._detach(db, doc, replica, marker)
            before = doc.sources.copy()
            nodes = doc.nodes
            discover(doc, options, stop, {})
            if (
                doc.dirty
                or before != doc.sources
                or nodes != doc.nodes
                or not db.execute(
                    "SELECT 1 FROM linked_documents WHERE profile_id=? AND context=?", doc.key
                ).fetchone()
            ):
                doc.dirty = doc.restore = False
                storage.save(db, doc)
            return "pending" if doc.failed_sources else ""
        if active:
            replica.require_document(active.document_id)
            if active.document_id != doc.generation and not doc.shared:
                doc.dirty = doc.restore = False
        if seed is not None:
            if seed["$meeting"].get("tree_key") not in (None, metadata["tree_key"]):
                raise ValueError("Incompatible legacy meeting")
            if active:
                replica.read_verified_seed(seed)
            else:
                replica.read(seed)
        if (starting and seed is None) or resetting:
            replica.reset_document()
            doc.base = {}
            doc.generation = ""
        if meeting:
            metadata["folder_date"] = doc.folder.name.split()[0]
        previous = (doc.shared, doc.generation, doc.base.get("token"), doc.sources.copy(), doc.dirty)
        doc.shared = True
        snapshot = synchronize(
            doc, replica, options, stop, metadata, initialize=(starting and seed is None) or resetting
        )
        if not replica.waiting_count and not replica.pending_count:
            if starting and meeting:
                marker.publish(doc.generation, subject(meeting, doc.issue))
            if seed is not None:
                finish_migration(doc.folder, "meeting")
            if meeting and (not (confirmed := marker.read()) or confirmed.document_id != doc.generation):
                raise StaleDocument
        elif starting:
            raise JournalUnavailable("Meeting publication pending")
        if (
            previous != (doc.shared, doc.generation, snapshot.token, doc.sources, doc.dirty)
            or not doc.revision
        ):
            storage.save(db, doc)
        if replica.waiting_count or replica.document_id and replica.pending_count:
            return "pending"
        if operation == "disable" and active:
            self._detach(db, doc, replica, marker, cleanup=True)
            return ""
        reconcile_files(doc, snapshot.entities)
        return "pending" if doc.failed_sources else ""

    def _detach(
        self,
        db: sqlite3.Connection,
        doc: Document,
        replica: JournalReplica,
        marker: ActivationStore,
        *,
        cleanup: bool = False,
    ) -> None:
        detach_cache(doc, self.database.parent / "linked_media" / self.profile, remote=not cleanup)
        if cleanup:
            # Publish durable local copies before authorizing removal of shared bytes.
            storage.save(db, doc)
            marker.remove(doc.generation)
        elif marker.read():
            raise StaleDocument
        replica.retire_binding(doc.generation)
        self._replicas.pop(doc.folder, None)
        doc.shared = False
        doc.generation = ""
        doc.base = {}
        doc.dirty = doc.restore = False
        storage.save(db, doc)
        if not cleanup:
            return
        for name in (".solin_cache", ".solin_sync"):
            path = doc.folder / name
            if path.exists() and not marker.read():
                safe_directory(path)
                with deletion_guard(path):
                    shutil.rmtree(path)

    def _remove(self, db: sqlite3.Connection, doc: Document) -> None:
        replica = self._replica(doc.folder, doc.meeting)
        if doc.dirty or replica.waiting_count or (replica.document_id and replica.pending_count):
            raise StaleDocument
        if doc.meeting and (doc.shared or ActivationStore(doc.folder, "meeting").read()):
            raise ValueError("Disable meeting synchronization before deletion")
        with deletion_guard(doc.folder):
            safe_directory(doc.folder)
            doc.removing = True
            storage.save(db, doc)
            try:
                with replica.retiring_binding():
                    shutil.rmtree(doc.folder)
            finally:
                self._replicas.pop(doc.folder, None)
                doc.removing = False
                if doc.meeting:
                    doc.nodes = tuple(
                        n
                        for n in doc.nodes
                        if doc.origins.get(n.id, {}).get("meeting_generated")
                        or not n.path
                        or not Path(n.path).is_relative_to(doc.folder)
                        or Path(n.path).exists()
                    )
                storage.save(db, doc)
            storage.forget(db, doc)


def _rebase(value: str, old: Path, new: Path) -> str:
    if value and Path(value).is_relative_to(old):
        return str(new / Path(value).relative_to(old))
    return value
