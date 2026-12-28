"""Coordinate one user-initiated transfer per session, independently of navigation."""

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from shutil import rmtree
from threading import Event
from typing import Literal
from uuid import uuid4

from PySide6.QtCore import Property, QObject, Qt, QUrl, Signal, SignalInstance, Slot

from solin.core.documents import office_available
from solin.core.media.downloads import DownloadService
from solin.core.media.pages import ImagePages
from solin.core.tasks import Tasks

from ..bible.video import VideoRequest
from ..library.matching import search_key
from ..media_tree.controller import MediaTree
from ..media_tree.domain import Node, Tree
from ..media_tree.domain import Slot as Position
from ..meetings.presenter import Meetings
from ..playlists.presenter import Playlists
from ..playlists.repository import Entry
from ..profiles.preferences import Preferences
from . import pipeline
from .publication import PublicationController
from .resolve import resolve

type Lookup = Callable[[str], tuple[Node, ...]]
type VideoLookup = Callable[[str], VideoRequest | None]
type Recipient = Callable[[tuple[Node, ...]], None]


def single_item(lookup: Callable[[str], Node | None]) -> Lookup:
    def selection(key: str) -> tuple[Node, ...]:
        return (item,) if (item := lookup(key)) else ()

    return selection


@dataclass(frozen=True, slots=True)
class _PlacementChoice:
    """Resolve a picker choice against the tree that will receive the prepared media."""

    section: str
    at_end: bool

    def resolve(self, tree: Tree) -> Position | None:
        if self.section:
            group = tree.by_id.get(self.section)
            if not group or group.kind != "section":
                return None
        return Position(self.section, tree.count(self.section) if self.at_end else 0)


@dataclass(slots=True)
class Import:
    stage: Path
    tree: MediaTree | None = None
    position: Position | _PlacementChoice | None = None
    paths: tuple[str, ...] = ()
    pages: ImagePages | None = None
    awaiting: Literal["destination", "meeting", "position"] | None = None
    selections: dict[int, tuple[dict, ...]] = field(default_factory=dict)
    nodes: tuple[Node, ...] = ()
    external: bool = False
    talk: bool = False
    lookup: Lookup | VideoLookup | None = None  # The catalog that owns the requested selection
    video: VideoRequest | None = None
    download_owner: str = ""
    recipient: Recipient | None = None  # Takes the prepared media instead of a destination
    delivered: Callable[[], None] | None = None  # Runs after the destination saves the media
    destination: str = ""
    origin: str = ""
    name: str = ""
    stop: Event | None = None
    waiting: int = -1


class Ingest(QObject):
    idle = Signal()
    changed = Signal()
    failed = Signal(str)
    chooseDestination = Signal()
    choosePosition = Signal()
    browse = Signal()
    musicRequested = Signal()
    videosRequested = Signal()
    bibleRequested = Signal(bool)
    present = Signal(object)
    officeChanged = Signal()

    def __init__(
        self,
        database: Path,
        settings: Preferences,
        playlists: Playlists,
        meetings: Meetings,
        downloads: DownloadService,
        parent: QObject,
    ):
        super().__init__(parent)
        self.database = database
        self.settings = settings
        self.playlists = playlists
        self.meetings = meetings
        self.downloads = downloads
        downloads.itemChanged.connect(self._download_changed)
        self.tasks = Tasks(self, concurrency=1)
        self._publication = PublicationController(self)
        self._publication.idle.connect(self.idle)
        self.tasks.idle.connect(self.idle)
        self._publication.confirmed.connect(self._confirmed)
        self._publication.cancelled.connect(self.cancel)
        self._publication.browseRequested.connect(self.browse)
        self._publication.loaded.connect(self._remember)
        self._job: Import | None = None
        self._office = False
        self._closed = False
        self._music: Lookup | None = None
        self._videos: Lookup | None = None
        self._bible: Lookup | None = None
        self._bible_video: VideoLookup | None = None
        playlists.importing.connect(self._catalog)
        playlists.exporting.connect(self._export)
        if playlists.folders:
            playlists.folders.exporting.connect(self._export)
            playlists.folders.changed.connect(self.changed)
        meetings.cardsChanged.connect(self._prepared)

    @property
    def running(self) -> bool:
        return self.tasks.running or self._publication.running

    def start(self) -> None:
        def detected(value: bool | None) -> None:
            self._office = bool(value)
            self.officeChanged.emit()

        self.tasks.start(lambda _: office_available(), detected)

    @Property(bool, notify=officeChanged)
    def office(self) -> bool:
        return self._office

    def bind(self, tree: MediaTree) -> None:
        tree.importRequested.connect(partial(self._files, tree))
        tree.copyRequested.connect(partial(self._copy, tree))
        tree.resolveRequested.connect(partial(self._retry, tree))
        tree.stateChanged.connect(self._loaded)

    @Property(QObject, constant=True)
    def publication(self) -> PublicationController:
        return self._publication

    @Property(bool, notify=changed)
    def busy(self) -> bool:
        return self._job is not None

    @Property(bool, notify=changed)
    def working(self) -> bool:
        return bool(self._job and (self._job.stop or self._job.destination or self._job.download_owner))

    def _new(self, tree: MediaTree | None = None) -> Import | None:
        if self._closed or self.settings.frozen or self._job or (tree and not tree.ready):
            self.failed.emit("busy")
            return None
        job = self._job = Import(self.database.parent / "playlist_media" / uuid4().hex, tree)
        return job if self._notify(job) else None

    def _notify(self, job: Import) -> bool:
        """A synchronous observer may cancel or replace the current transfer."""
        self.changed.emit()
        return job is self._job

    def _files(self, tree: MediaTree, paths: tuple[str, ...], where: Position | None) -> None:
        if paths and (job := self._new(tree)):
            job.position = where
            job.paths = paths
            self._next(job)

    def _catalog(self, paths: tuple[str, ...]) -> bool:
        if paths and (job := self._new()):
            job.paths = paths
            quality = self.settings.data.options.video_quality

            def read(stop: Event) -> tuple[tuple[str, tuple[Node, ...]], ...]:
                records = []
                for path in paths:
                    if not path.lower().endswith((".jwlplaylist", ".solinplaylist")):
                        raise ValueError("Not a playlist")
                    batch = pipeline.prepare((path,), {}, job.stage, quality, stop)
                    records.append((batch.name, batch.nodes))
                return tuple(records)

            def ready(records: tuple[tuple[str, tuple[Node, ...]], ...] | None) -> None:
                self._finish("" if records else "files")
                if records:
                    self.playlists.import_lists(records)

            job.stop = self.tasks.start(read, ready)
            self.changed.emit()

            return True
        return False

    def external(self, paths: tuple[str, ...]) -> bool:
        if paths and all(path.lower().endswith((".jwlplaylist", ".solinplaylist")) for path in paths):
            return self._catalog(paths)
        if not paths or not (job := self._new()):
            return False
        job.external = True
        job.paths = paths
        self._next(job)
        return True

    @Slot(QObject)
    def talk(self, tree: MediaTree) -> None:
        if job := self._new(tree):
            job.talk = True
            if path := self.settings.data.options.public_talk_path:
                job.paths = (path,)
                self._next(job)
            else:
                self.browse.emit()

    @Slot(QUrl)
    def selectPublication(self, url: QUrl) -> None:
        if not (job := self._job) or job.stop or not url.isLocalFile():
            return
        if not job.talk and job.waiting < 0:
            return
        paths = list(job.paths or ("",))
        index = max(0, job.waiting)
        paths[index] = url.toLocalFile()
        job.paths = tuple(paths)
        self._next(job)

    def _remember(self, path: str) -> None:
        if self._job and self._job.talk:
            self.settings.remember_publication(path)

    def _confirmed(self, items: tuple[dict, ...]) -> None:
        if (job := self._job) and job.waiting >= 0:
            job.selections[job.waiting] = items
            self._next(job)

    def _next(self, job: Import) -> None:
        if self.settings.frozen:
            self._finish("busy")
            return
        for i, path in enumerate(job.paths):
            if path.lower().endswith(".jwpub") and i not in job.selections:
                job.waiting = i
                self._publication.open(path, job.stage, self.settings.media_code, job.talk)
                return
        if job.pages is not None:
            prepare = partial(
                pipeline.prepare_images, job.pages, job.stage.parent, new_playlist=job.tree is None
            )
            job.pages = None
        else:
            quality = self.settings.data.options.video_quality
            prepare = partial(pipeline.prepare, job.paths, job.selections, job.stage, quality)
        job.stop = self.tasks.start(prepare, partial(self._prepared_files, job))
        self.changed.emit()

    def _prepared_files(self, job: Import, batch: pipeline.Batch | None) -> None:
        if job is not self._job:
            return
        if not batch or self.settings.frozen:
            self._finish("video" if job.video else "files")
            return
        job.stop = None
        if not self._notify(job):
            return
        if job.recipient:
            self._finish()
            job.recipient(batch.nodes)
        elif job.tree:
            job.nodes = batch.nodes if not job.paths else tuple(n for n in batch.nodes if n.kind == "media")
            self._place(job)
        elif job.external:
            self._finish()
            if batch.standalone:
                self.present.emit(batch.nodes[0])
            else:
                self.playlists.create(batch.name, batch.nodes, temporary=True)
        else:
            self._create_playlist(job, job.name or batch.name, batch.nodes)

    def _export(self, entry: Entry, path: str) -> None:
        if job := self._new():
            db, profile = self.database, self.playlists.profile
            job.stop = self.tasks.start(
                lambda stop: pipeline.export(db, profile, entry.context, entry.name, Path(path), stop),
                lambda ok: self._finish("" if ok else "export"),
            )
            self.changed.emit()

    def _retry(self, tree: MediaTree, key: str) -> None:
        node = tree.tree.by_id.get(key)
        if not node or not node.pending or self.meetings.retry_source(tree, key):
            return
        if job := self._new(tree):
            quality = self.settings.data.options.video_quality

            def done(result: Node | None) -> None:
                self._finish("" if result and tree.resolved(node, result) else "unavailable")

            job.stop = self.tasks.start(lambda _: resolve(node, quality), done)
            self.changed.emit()

    def _copy(self, tree: MediaTree, key: str) -> None:
        if node := tree.tree.by_id.get(key):
            self.offer((node,), tree.context)

    def offer_file(self, path: Path) -> None:
        if job := self._new():
            job.paths = (str(path),)
            self._choose_destination(job)

    def offer_images(self, pages: ImagePages) -> None:
        """Defer rendering the immutable sequence until placement is confirmed."""
        if pages.count < 1:
            self.failed.emit("files")
            return
        if job := self._new():
            job.pages = pages
            self._choose_destination(job)

    def _choose_destination(self, job: Import) -> None:
        job.awaiting = "destination"
        self.chooseDestination.emit()

    def offer(
        self, nodes: tuple[Node, ...], origin: str = "", delivered: Callable[[], None] | None = None
    ) -> None:
        """Copy media to the destination chosen by the operator."""
        copies = tuple(
            replace(node, id=uuid4().hex, parent="")
            for node in nodes
            if node.kind == "media" and not node.unsupported
        )
        if copies and (job := self._new()):
            job.nodes = copies
            job.origin = origin
            job.delivered = delivered
            self._choose_destination(job)

    def choose_publication(self, path: Path, recipient: Recipient) -> None:
        """Open the publication selector and return the confirmed media without placing them."""
        if job := self._new():
            job.paths = (str(path),)
            job.recipient = recipient
            self._next(job)

    @Slot(QObject)
    def music(self, tree: MediaTree) -> None:
        if job := self._new(tree):
            job.lookup = self._music
            self.musicRequested.emit()

    @Slot(QObject)
    def videos(self, tree: MediaTree) -> None:
        if job := self._new(tree):
            job.lookup = self._videos
            self.videosRequested.emit()

    @Slot(QObject)
    def bible(self, tree: MediaTree) -> None:
        if job := self._new(tree):
            job.lookup = self._bible
            self.bibleRequested.emit(False)

    @Slot(QObject)
    def bibleVideo(self, tree: MediaTree) -> None:
        if job := self._new(tree):
            job.lookup = self._bible_video
            self.bibleRequested.emit(True)

    def bind_catalogs(self, music: Lookup, videos: Lookup, bible: Lookup, bible_video: VideoLookup) -> None:
        self._music = music
        self._videos = videos
        self._bible = bible
        self._bible_video = bible_video

    @Slot(str)
    def chooseMedia(self, key: str) -> None:
        """Consume a selection once, even if the destination still needs a position."""
        if not (job := self._job) or not job.lookup:
            return
        lookup, job.lookup = job.lookup, None
        result = lookup(key)
        if job is not self._job:
            return
        if not result:
            self._finish("files")
            return
        if isinstance(result, VideoRequest):
            job.video = result
        else:
            job.nodes = result
        self._place(job)

    @Slot(str, result="QVariantList")
    def playlistDestinations(self, query: str) -> list[dict]:
        origin = self._job.origin if self._job else ""
        needle = search_key(query)
        return [
            dict(key=e.context, name=e.name)
            for e in self.playlists.items.values()
            if e.context != origin and (not needle or needle in search_key(e.name))
        ]

    @Property(bool, notify=changed)
    def linkedConfigured(self) -> bool:
        return bool(self.settings.linkedFolderPath)

    @Slot(str, result="QVariantList")
    def linkedDestinations(self, query: str) -> list[dict]:
        folders = self.playlists.folders
        if not folders or not self.linkedConfigured:
            return []
        origin = self._job.origin if self._job else ""
        needle = search_key(query)
        return [
            dict(key=e.context, name=e.name)
            for e in folders.items.values()
            if e.context != origin and needle in search_key(e.name)
        ]

    @Slot(result="QVariantList")
    def meetingDestinations(self) -> list[dict]:
        origin = self._job.origin if self._job else ""
        return [
            dict(
                monday=day.isoformat(),
                meetings=[
                    dict(key=k.context, kind=k.kind, day=k.day.isoformat())
                    for k in keys
                    if k.context != origin
                ],
            )
            for day, keys in self.meetings.destination_weeks().items()
        ]

    @Slot(str, str)
    def send(self, key: str, name: str) -> None:
        if not (job := self._job) or job.awaiting != "destination":
            return
        job.awaiting = None
        if not key:
            if job.paths or job.pages is not None:
                job.name = name.strip()
                self._next(job)
            else:
                self._create_playlist(job, name, job.nodes)
            return
        job.destination = key
        if self._notify(job):
            self._resolve_destination(job)

    def _create_playlist(self, job: Import, name: str, nodes: tuple[Node, ...]) -> None:
        if self.playlists.create(name, nodes):
            self._watch(self.playlists.saved, job)
        if job is self._job:
            self._finish()

    def _resolve_destination(self, job: Import) -> None:
        key = job.destination
        try:
            job.tree = (
                self.playlists.destination(key)
                if key in self.playlists.items
                else self.playlists.folders.destination(key)
                if self.playlists.folders and key in self.playlists.folders.items
                else self.meetings.destination(key)
            )
        except ValueError:
            if job is self._job:
                self._finish("files")
            return
        if job is not self._job:
            return
        if job.tree:
            self._loaded()
        elif self.meetings.preparing(key):
            job.awaiting = "meeting"
        else:
            self._finish("files")

    def _prepared(self) -> None:
        if (job := self._job) and job.awaiting == "meeting" and not self.meetings.preparing(job.destination):
            job.awaiting = None
            if not self.meetings.prepared(job.destination):
                self._finish("files")
            else:
                self._resolve_destination(job)

    def _loaded(self) -> None:
        if (job := self._job) and job.destination and job.tree and not job.tree.loading:
            job.destination = ""
            if not self._notify(job):
                return
            if not job.tree.ready:
                self._finish("files")
            elif job.position is not None:
                self._insert(job, job.position)
            elif job.paths:
                self._next(job)
            else:
                self._place(job)

    @Slot(result="QVariantList")
    def sections(self) -> list[dict]:
        if (job := self._job) and (store := job.tree):
            return [
                dict(key=node.id, name=node.title, titleKey=store.title_key(node.id))
                for node in store.tree.nodes
                if node.kind == "section"
            ]
        return []

    def _place(self, job: Import) -> None:
        store = job.tree
        assert store
        tree = store.tree
        if job.talk and (key := store.section_for("public_talk")):
            job.position = Position(key, tree.count(key))
        if not job.position and (
            job.talk or len(self.sections()) >= 2 or sum(n.kind == "media" for n in tree.nodes) > 13
        ):
            self._choose_position(job)
            return
        self._insert(job, job.position or _PlacementChoice("", True))

    def _choose_position(self, job: Import) -> None:
        job.position = None
        job.awaiting = "position"
        self.choosePosition.emit()

    @Slot(str, bool)
    def insert(self, key: str, end: bool) -> None:
        if not (job := self._job) or job.awaiting != "position":
            return
        job.awaiting = None
        self._insert(job, _PlacementChoice(key, end))

    def _insert(self, job: Import, placement: Position | _PlacementChoice) -> None:
        tree = job.tree
        assert tree
        job.position = placement
        if tree.loading:
            # Resume through the existing destination notification after a background refresh.
            job.destination = tree.context
            self.changed.emit()
            return
        if job.video and not job.nodes:
            if self.settings.frozen or not tree.ready:
                self._finish("busy")
                return
            job.download_owner = f"bible-video:{job.stage.name}"
            chapter = job.video.chapter
            if self._notify(job):
                self.downloads.request(
                    chapter.url,
                    owner=job.download_owner,
                    checksum=chapter.checksum,
                    title=f"{chapter.title} {chapter.number}",
                )
            return
        if job.pages is not None:
            self._next(job)
            return
        position = placement.resolve(tree.tree) if isinstance(placement, _PlacementChoice) else placement
        if position is None:
            # The chosen section disappeared. Keep the rendered nodes for the next choice.
            self._choose_position(job)
            return
        accepted = tree.insert(job.nodes, position)
        if accepted:
            self._watch(tree.saved, job)
        if job is self._job:
            self._finish("" if accepted else "busy")

    @Slot(str, str, str, float, str)
    def _download_changed(self, owner: str, url: str, state: str, _progress: float, path: str) -> None:
        job = self._job
        if (
            not job
            or not job.video
            or not owner
            or job.download_owner != owner
            or job.video.chapter.url != url
        ):
            return
        if state not in ("ready", "error", "cancelled"):
            return
        job.download_owner = ""
        if state != "ready" or not path or self.settings.frozen:
            self._finish("unavailable")
            return
        prepare = partial(pipeline.prepare_video, job.video, Path(path), job.stage.parent)
        job.stop = self.tasks.start(prepare, partial(self._prepared_files, job))
        self.changed.emit()

    def _watch(self, saved: SignalInstance, job: Import) -> None:
        """A destination accepts one write at a time, so its next result belongs to this job."""
        if delivered := job.delivered:
            saved.connect(
                lambda success: delivered() if success else None, Qt.ConnectionType.SingleShotConnection
            )

    @Slot()
    def cancel(self) -> None:
        if self._job:
            self._finish()
        self._publication.cancel()

    def _finish(self, error: str = "") -> None:
        job, self._job = self._job, None
        if job:
            if job.download_owner:
                self.downloads.cancel(job.download_owner)
            if job.stop:
                job.stop.set()
            if job.paths:
                self.tasks.start(lambda _: rmtree(job.stage, ignore_errors=True), lambda _: None)
        self.changed.emit()
        if error:
            self.failed.emit(error)

    def close(self) -> None:
        self._closed = True
        self.cancel()

    def shutdown(self) -> None:
        self.close()
        self._publication.shutdown()
        self.tasks.shutdown(cancel_pending=False)
