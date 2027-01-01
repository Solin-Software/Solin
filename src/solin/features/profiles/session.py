"""In-memory state owned by one activation, independent of the window."""

import sys
from functools import partial
from hashlib import sha256
from pathlib import Path
from typing import cast

from PySide6.QtCore import Property, QObject, Signal, Slot

from solin.core.jw.language_catalog import LanguageCatalog
from solin.core.media.assets.service import MediaAssetService
from solin.core.media.catalog import MediaCatalog
from solin.core.media.downloads import DownloadService
from solin.core.media.pages import SingleImage
from solin.core.projection import ProjectionGeometry

from ..automations.commands import MediaCommands
from ..automations.editor import AutomationEditor
from ..automations.screen_share import ScreenShare
from ..automations.service import Automations
from ..automations.targets import ControlTargets
from ..background_songs.service import BackgroundSongs
from ..bible.presenter import BiblePicker
from ..bible.projection.library import ThemeLibrary
from ..bible.projection.presenter import BibleProjection
from ..bible.service import BibleLibrary
from ..browser.presenter import Browser
from ..compositions.presenter import Compositions
from ..ingest.controller import Ingest, single_item
from ..library.catalog import LibraryCatalog
from ..library.downloads import SharedDownloads
from ..library.offline import OfflineLibrary
from ..linked_folders.presenter import LinkedFolders
from ..media_panel.presenter import MediaPanel
from ..media_tree.controller import MediaTree
from ..media_tree.domain import Node, Policy
from ..media_tree.rows import TreeRows
from ..media_tree.trim import TrimEditor
from ..meetings.policy import DEFAULT_POLICY
from ..meetings.presenter import Meetings
from ..meetings.weeks import MeetingWeeks
from ..monitors.idle import IdleScreen
from ..monitors.presenter import Monitors
from ..music.service import MusicLibrary
from ..obs.presenter import ObsStudio
from ..playback.presenter import Playback
from ..playback.queue import Order
from ..playback.tree import tree_tracks
from ..playlists.presenter import Playlists
from ..receive.presenter import Receive
from ..remote.presenter import RemoteAccess
from ..room.presenter import Room
from ..scenes.presenter import Scenes
from ..timer.clock_output import ClockOutput
from ..timer.service import Timers
from ..timer.workspace import TimerWorkspace
from ..videos.presenter import VideoPicker
from ..videos.service import VideoLibrary
from ..yeartext.presenter import YearText
from ..zoom.presenter import ZoomAutomation
from .admissions import AdmissionRepository
from .model import ProfileData
from .preferences import Preferences
from .worker import StorageWorker

_MEETING_POLICY = Policy(move_markers=True)


class ProfileSession(QObject):
    expandRequested = Signal()
    editSaved = Signal(bool)
    activityChanged = Signal()
    resumed = Signal()

    def __init__(
        self,
        profile_id: str,
        values: ProfileData,
        worker: StorageWorker,
        parent: QObject,
        languages: LanguageCatalog,
        *,
        cache: Path | None = None,
        profile_name: str = "",
    ):
        super().__init__(parent)
        self.profile_id = profile_id
        self.profile_name = profile_name
        directory = cache / "artwork" / sha256(profile_id.encode()).hexdigest() if cache else None
        self.assets = MediaAssetService(directory)
        self.settings = Preferences(values, self)
        self.storage = worker
        self._monitors = Monitors(self.settings, self)
        self._geometry = ProjectionGeometry(self._monitors.output_size)
        self._trees: list[MediaTree] = []
        root = worker.database.parent
        self.downloads = DownloadService(worker.database, self)
        self._catalog = MediaCatalog(worker.database)
        self._playlists = Playlists(
            profile_id,
            worker.submit_catalog,
            self._create_tree,
            self.assets,
            self.downloads,
            self._catalog,
            self,
        )
        self._playlists.tasks.idle.connect(self.activityChanged)
        worker.catalogCompleted.connect(self._playlists.completed)
        self._playlists.saved.connect(self.editSaved)
        self.language_catalog = languages
        self.music = MusicLibrary(worker.database, self.settings, self.language_catalog, self.downloads, self)
        self.music.tasks.idle.connect(self.activityChanged)
        self.videos = VideoLibrary(worker.database, self.settings, self)
        self.videos.tasks.idle.connect(self.activityChanged)
        self._video_picker = VideoPicker(self.videos, self.settings, self.assets, self)
        self._bible_library = BibleLibrary(worker.database, self.settings, self)
        self._bible_library.tasks.idle.connect(self.activityChanged)
        self._bible_themes = ThemeLibrary(worker.database, profile_id, self.settings, self)
        self.resumed.connect(self._bible_themes.reconcile_preferences)
        self._bible_themes.tasks.idle.connect(self.activityChanged)
        self._bible_themes.saved.connect(self.editSaved)
        self._bible_picker = BiblePicker(self._bible_library, self._bible_themes, self.settings, self)
        self._weeks = MeetingWeeks(self)
        self.timers = Timers(profile_id, self.settings, self._weeks, worker.submit_timer, self)
        worker.timerCompleted.connect(self.timers.completed)
        self.timers.saved.connect(self.editSaved)
        self.timers.idle.connect(self.activityChanged)
        self.shared = SharedDownloads(
            worker.database, self, include_images=DEFAULT_POLICY.keep_images_for_manual_cleanup
        )
        self.shared.batchRemoved.connect(self._playlists.removed)
        self.shared.tasks.idle.connect(self.activityChanged)
        self.coordinator = Meetings(
            profile_id,
            self.settings,
            self._weeks,
            worker.database,
            cache or root / "cache",
            self.downloads,
            self.language_catalog,
            worker.submit_meeting,
            self._create_tree,
            self,
            shared_downloads=self.shared,
        )
        worker.meetingCompleted.connect(self.coordinator.completed)
        self.coordinator.tasks.idle.connect(self.activityChanged)
        self.downloads.idle.connect(self.activityChanged)
        self.player = Playback(
            self.settings,
            self,
            self.assets,
            downloads=self._catalog,
            geometry=self._geometry,
            composed_outputs=True,
        )
        self.player.activityChanged.connect(self.activityChanged)
        self._share = ScreenShare(self.settings, self.player.service, self)
        self._share.tasks.idle.connect(self.activityChanged)
        self.commands = MediaCommands(self.player, self)
        self._scenes = Scenes(worker.database, profile_id, self.player, self, cache=cache)
        self._scenes.saved.connect(self.editSaved)
        self._scenes.recorder.drained.connect(self.editSaved)
        self._scenes.activityChanged.connect(self.activityChanged)
        self._trim = TrimEditor(self, self.player.engine.trim, downloads=self._catalog)
        self._trim.saveRequested.connect(self._save_trim)
        self._editing: tuple[MediaTree, Node] | None = None
        self._folders = LinkedFolders(
            profile_id,
            worker.database,
            self.settings,
            self.coordinator,
            self._create_tree,
            self.assets,
            self.downloads,
            self._catalog,
            self,
        )
        self._playlists.folders = self._folders
        self._folders.tasks.idle.connect(self.activityChanged)
        self.shared.batchRemoved.connect(self._folders.removed)
        self._media_panel = MediaPanel(
            profile_id,
            self.coordinator,
            self._playlists,
            self._folders,
            worker.submit_panel_groups,
            self,
        )
        worker.panelGroupsCompleted.connect(self._media_panel.completed)
        self._ingest = Ingest(
            worker.database, self.settings, self._playlists, self.coordinator, self.downloads, self
        )
        self._ingest.idle.connect(self.activityChanged)
        self._ingest.present.connect(self._present_file)
        # The music picker is created on first use, after the request that needs it.
        self._ingest.bind_catalogs(
            music=single_item(lambda key: cast(LibraryCatalog, self.musicPicker).node(key)),
            videos=single_item(self._video_picker.node),
            bible=self._bible_picker.nodes,
            bible_video=self._bible_picker.video,
        )
        self._receive = Receive(worker.database, self.settings, self._ingest, self.assets, self)
        self._receive.idle.connect(self.activityChanged)
        self._receive.presented.connect(self._present)
        self._bible_projection = BibleProjection(
            self._bible_library, self._bible_themes, self.settings, self._geometry, self
        )
        self._bible_projection.tasks.idle.connect(self.activityChanged)
        self._bible_projection.projectRequested.connect(self.player.request_images)
        self._bible_projection.imagesOffered.connect(self._ingest.offer_images)
        self._monitors.changed.connect(self._bible_projection.refreshSize)
        self._compositions = Compositions(worker.database, profile_id, self._monitors.output_size, self)
        self._compositions.tasks.idle.connect(self.activityChanged)
        self._compositions.saved.connect(self.editSaved)
        self._compositions.projectRequested.connect(self.player.request_image)
        self._compositions.imageOffered.connect(
            lambda image, name: self._ingest.offer_images(SingleImage(image, name))
        )
        self._monitors.changed.connect(self._compositions.refreshSize)
        self._expand_key = ""
        self.player.trackChanged.connect(self._expand)
        self._picker: LibraryCatalog | None = None
        self._library: LibraryCatalog | None = None
        self._offline: OfflineLibrary | None = None
        self._browser: Browser | None = None
        self._year_text = YearText(profile_id, self.settings, worker.database, cache or root / "cache", self)
        self._year_text.activityChanged.connect(self.activityChanged)
        self._idle = IdleScreen(worker.database, self.assets, self._year_text, self.player, self)
        self._idle.activityChanged.connect(self.activityChanged)
        self._timer = TimerWorkspace(
            self.timers, self._weeks, self._monitors, self.settings, self.player, self._year_text, self
        )
        self._timer.activityChanged.connect(self.activityChanged)
        self._scenes.surfaceChanged.connect(self._sync_scene_idle)
        self._songs = BackgroundSongs(
            self.settings, self.music, self._catalog, self.player, self._weeks, self
        )
        self._songs.tasks.idle.connect(self.activityChanged)
        self._zoom = (
            ZoomAutomation(
                self.settings,
                self.player.audio,
                cast(ClockOutput, self._timer.clock),
                self,
                songs=self._songs,
            )
            if sys.platform == "win32"
            else None
        )
        if self._zoom:
            self._zoom.activityChanged.connect(self.activityChanged)
        self._obs = ObsStudio(self, settings=values.obs)
        self._obs.settingsChanged.connect(self._save_obs)
        self._empty_schedule = False
        targets = ControlTargets(
            self,
            media=self.commands,
            timer=self.timers,
            scenes=self._scenes,
            monitors=self._monitors,
            timer_start_allowed=lambda: not self._empty_schedule,
        )
        self._automation = Automations(
            self,
            preferences=self.settings,
            targets=targets,
            player=self.player.service,
            zoom=self._zoom,
            obs=self._obs,
        )
        self._automation.tasks.idle.connect(self.activityChanged)

        self._room = Room(
            self.settings,
            root / "rooms" / sha256(profile_id.encode()).hexdigest(),
            AdmissionRepository(worker.database, profile_id),
            cast(ClockOutput, self._timer.clock),
            self._scenes,
            self.player.engine,
            self,
        )
        self._room.idle.connect(self.activityChanged)
        self._remote = RemoteAccess(self, root / "remote_control" / "tls")
        self._remote.idle.connect(self.activityChanged)

    def rename(self, name: str) -> None:
        self.profile_name = name
        self._remote.profile_changed()

    @Property(QObject, constant=True)
    def remote(self) -> RemoteAccess:
        return self._remote

    @Property(QObject, constant=True)
    def backgroundSongs(self) -> BackgroundSongs:
        return self._songs

    @Property(QObject, constant=True)
    def screenShare(self) -> ScreenShare:
        return self._share

    @Property(QObject, constant=True)
    def room(self) -> Room:
        return self._room

    @Property(QObject, constant=True)
    def zoom(self) -> ZoomAutomation | None:
        return self._zoom

    @Property(QObject, constant=True)
    def timer(self) -> TimerWorkspace:
        return self._timer

    @Slot()
    def _sync_scene_idle(self) -> None:
        self._idle.set_scene_demand(self._scenes.needs_idle)

    @Property(QObject, constant=True)
    def scenes(self) -> Scenes:
        return self._scenes

    @Property(QObject, constant=True)
    def compositions(self) -> Compositions:
        return self._compositions

    def start(self) -> None:
        self.coordinator.start()
        self._playlists.start()
        self._folders.start()
        self._ingest.officeChanged.connect(lambda: self._folders.office_changed(bool(self._ingest.office)))
        self._ingest.start()
        self._year_text.start()
        self.music.start()
        self._obs.start()
        self._automation.start()
        if self._zoom:
            self._zoom.start()
        self._songs.start()
        self._remote.start()

    def _create_tree(self, context: str, policy: Policy = _MEETING_POLICY) -> MediaTree:
        tree = MediaTree(
            self.profile_id, context, policy, self.storage.submit_tree, self, self.assets, self._geometry
        )
        self.storage.treeCompleted.connect(tree.completed)
        tree.saved.connect(self.editSaved)
        tree.scanChanged.connect(self.activityChanged)
        tree.trimRequested.connect(partial(self._edit_trim, tree))
        self._folders.bind(tree)
        self._ingest.bind(tree)
        self._trees.append(tree)
        return tree

    @Slot(result="QStringList")
    def interruptionReasons(self) -> list[str]:
        """Snapshot the consequences of ending this session for any desktop action."""
        reasons = []
        if self._playlists.hasTemporary:
            reasons.append("playlists")
        if self._ingest.busy or any(tree.importing for tree in self._trees):
            reasons.append("import")
        if self._receive.transferring:
            reasons.append("receive")
        if self._bible_projection.theme_editor.dirty:
            reasons.append("bibleTheme")
        if self._compositions.confirm and self._compositions.dirty:
            reasons.append("composition")
        if self._room.active:
            reasons.append("room")
        if self.player.hasSession:
            reasons.append("playback")
        return reasons

    @property
    def saving(self) -> bool:
        return (
            self.timers.busy
            or bool(self._playlists.busy)
            or self._bible_themes.saving
            or self._compositions.saving
            or self._scenes.recorder.draining
            or bool(self._scenes.busy)
            or any(tree.saving for tree in self._trees)
        )

    @property
    def running(self) -> bool:
        return (
            (self._zoom is not None and self._zoom.running)
            or self._automation.tasks.running
            or self._room.running
            or self._remote.running
            or self._remote.serving
            or self._share.tasks.running
            or self.assets.running
            or self._ingest.running
            or self._receive.running
            or self._compositions.tasks.running
            or self._folders.running
            or self._playlists.tasks.running
            or (self._picker is not None and self._picker.tasks.running)
            or self.player.running
            or self.timers.running
            or self._timer.running
            or self._scenes.running
            or self._year_text.running
            or self._idle.running
            or (self._browser is not None and self._browser.tasks.running)
            or self.shared.tasks.running
            or (self._library is not None and self._library.tasks.running)
            or self._songs.tasks.running
            or self.music.tasks.running
            or self.videos.tasks.running
            or self._bible_themes.tasks.running
            or self._bible_projection.tasks.running
            or self._bible_library.tasks.running
            or self.downloads.running
            or self.coordinator.tasks.running
            or any(tree.scanning for tree in self._trees)
        )

    def freeze(self, frozen: bool, retire: bool = False) -> None:
        self.settings.frozen = frozen
        self._playlists.frozen = frozen
        self._folders.freeze(frozen)
        self.commands.freeze(frozen)
        self._obs.freeze(frozen)
        self._automation.freeze(frozen)
        if self._zoom:
            self._zoom.freeze(frozen)
        self._songs.freeze(frozen)
        self.timers.freeze(frozen)
        self._timer.freeze(frozen)
        self._scenes.freeze(frozen)
        self._bible_projection.theme_editor.frozen = frozen
        self._compositions.freeze(frozen)
        self._scenes.recorder.retire(retire)
        for tree in self._trees:
            tree.freeze(frozen, retire)

    def retire(self) -> None:
        self.commands.freeze(True)
        self._automation.close()
        self._obs.close()
        self._room.close()
        self._remote.close()
        self._share.close()
        if self._zoom:
            self._zoom.close()
        self._trim.shutdown()
        self._folders.close()
        self._playlists.tasks.close()
        self._compositions.close()
        self._receive.close()
        self._ingest.close()
        if self._picker is not None:
            self._picker.close()
        self._songs.close()
        self._timer.close()
        self.timers.close()
        if self._browser is not None:
            self._browser.close()
        self._scenes.close()
        self._idle.close()
        self._year_text.close()
        self.coordinator.close()
        if self._library is not None:
            self._library.close()
        if self._offline is not None:
            self._offline.close()
        self.shared.close()
        self.music.close()
        self._video_picker.close()
        self._bible_projection.close()
        self._bible_themes.tasks.close()
        self._bible_picker.close()
        self._bible_library.tasks.close()
        self.videos.close()
        self.downloads.close()
        self.assets.close(self.activityChanged.emit)
        self.player.shutdown()

    def shutdown(self) -> None:
        self.retire()
        self._automation.shutdown()
        self._obs.shutdown()
        self._room.shutdown()
        self._remote.shutdown()
        self._share.shutdown()
        if self._zoom:
            self._zoom.shutdown()
        if self._browser is not None:
            self._browser.tasks.shutdown()
        self._timer.shutdown()
        self.timers.shutdown()
        self.coordinator.tasks.shutdown()
        if self._library is not None:
            self._library.tasks.shutdown()
        self.shared.tasks.shutdown()
        self._songs.tasks.shutdown()
        self.music.tasks.shutdown()
        self.videos.tasks.shutdown()
        self._bible_projection.tasks.shutdown()
        self._bible_themes.tasks.shutdown()
        self._bible_library.tasks.shutdown()
        self.downloads.shutdown()
        for tree in self._trees:
            tree.shutdown()
        self._folders.shutdown()
        self._playlists.tasks.shutdown()
        self._compositions.tasks.shutdown()
        self._receive.shutdown()
        self._ingest.shutdown()
        self.assets.shutdown()
        if self._picker is not None:
            self._picker.tasks.shutdown()
        self.player.wait_for_shutdown()
        self._scenes.shutdown()
        self._idle.shutdown()
        self._year_text.shutdown()

    @Property(QObject, constant=True)
    def yearText(self) -> YearText:
        return self._year_text

    @Property(QObject, constant=True)
    def idle(self) -> IdleScreen:
        return self._idle

    @Slot(QObject, str)
    def idleFrom(self, store: MediaTree, key: str) -> None:
        if store not in self._trees or not store.canPresent:
            return
        rows = cast(TreeRows, store.rows)
        node = store.tree.by_id.get(key)
        if (
            rows.drag
            or not node
            or node.pending
            or node.kind != "media"
            or node.media_type not in ("image", "video")
        ):
            return
        self._idle.select(node.path, node.media_type, node.title, lambda: store.failed.emit("idle"))

    @Property(QObject, constant=True)
    def monitors(self) -> Monitors:
        return self._monitors

    @Property(QObject, constant=True)
    def browser(self) -> Browser:
        if self._browser is None:
            self._browser = Browser(self, self.storage.database.parent / "browser", self._geometry)
            self.commands.bind_browser(self._browser)
            self._browser.tasks.idle.connect(self.activityChanged)
        return self._browser

    @Property(QObject, constant=True)
    def library(self) -> LibraryCatalog:
        if self._library is None:
            self._library = self._new_library()
            self._library.sendRequested.connect(self._ingest.offer)
        return self._library

    def _new_library(self) -> LibraryCatalog:
        catalog = LibraryCatalog(
            self.music,
            self.downloads,
            self._catalog,
            self.player,
            self.settings,
            self.assets,
            self,
        )
        catalog.tasks.idle.connect(self.activityChanged)
        self.shared.batchRemoved.connect(catalog.invalidate)
        return catalog

    @Property(QObject, constant=True)
    def musicPicker(self) -> LibraryCatalog:
        if self._picker is None:
            self._picker = self._new_library()
        return self._picker

    @Property(QObject, constant=True)
    def videoPicker(self) -> VideoPicker:
        return self._video_picker

    @Property(QObject, constant=True)
    def bibleProjection(self) -> BibleProjection:
        return self._bible_projection

    @Property(QObject, constant=True)
    def biblePicker(self) -> BiblePicker:
        return self._bible_picker

    def open_files(self, paths: tuple[str, ...]) -> None:
        models, themes, media = [], [], []
        for path in paths:
            match Path(path).suffix.lower():
                case ".solincomposition":
                    models.append(path)
                case ".solinbibletheme":
                    themes.append(path)
                case _:
                    media.append(path)
        if models:
            self._compositions.open_files(tuple(models))
        if themes:
            self._bible_projection.theme_editor.open_files(tuple(themes))
        if media:
            self._ingest.external(tuple(media))

    def _present_file(self, node: Node) -> None:
        if self.player.allow_manual_projection_change():
            self._expand_key = node.id
            self._present(node)

    def _present(self, node: Node) -> None:
        self.player.request(tree_tracks((node,), frozenset(), "", {}), node.id)

    def _expand(self) -> None:
        current = self.player.service.current
        if current and current.key == self._expand_key:
            self._expand_key = ""
            self.expandRequested.emit()

    @Property(QObject, constant=True)
    def receive(self) -> Receive:
        return self._receive

    @Property(QObject, constant=True)
    def ingest(self) -> Ingest:
        return self._ingest

    @Property(QObject, constant=True)
    def trimEditor(self) -> TrimEditor:
        return self._trim

    def _edit_trim(self, tree: MediaTree, key: str) -> None:
        node = tree.tree.by_id.get(key)
        if not node or not tree.ready or node.pending or node.media_type not in ("audio", "video"):
            return
        self._editing = (tree, node)
        d = node.details
        self._trim.open(
            node.id,
            node.title,
            node.path,
            node.media_type,
            d.base_duration_ticks or node.duration * 10000,
            d.start_trim_ticks,
            d.end_trim_ticks,
            checksum=d.checksum,
        )

    def _save_trim(self, key: str, start: int, end: int, base: int) -> None:
        if self._editing:
            store, node = self._editing
            self._editing = None
            if not store.save_trim(key, start, end, base, expected=node):
                store.failed.emit("conflict")

    @Property(QObject, constant=True)
    def offline(self) -> OfflineLibrary:
        if self._offline is None:
            self._offline = OfflineLibrary(
                self.shared, self.downloads, self.assets, self.player, self.settings, self
            )
            self._offline.sendRequested.connect(self._ingest.offer)
        return self._offline

    @Property(QObject, constant=True)
    def languageCatalog(self) -> LanguageCatalog:
        return self.language_catalog

    @Property(QObject, constant=True)
    def meetings(self) -> Meetings:
        return self.coordinator

    @Property(QObject, constant=True)
    def mediaCommands(self) -> MediaCommands:
        return self.commands

    @Property(QObject, constant=True)
    def playback(self) -> Playback:
        return self.player

    @Slot(QObject, bool)
    def playAll(self, store: MediaTree, shuffle: bool) -> None:
        if store in self._trees and store.canPresent:
            rows = cast(TreeRows, store.rows)
            tracks = tree_tracks(store.tree.nodes, frozenset(rows.missing), store.context, rows.drafts.copy())
            key = (
                ""
                if shuffle
                else next(
                    (
                        n.id
                        for n in store.tree.nodes
                        if n.kind == "media"
                        and not n.pending
                        and not n.unsupported
                        and n.path not in rows.missing
                    ),
                    "",
                )
            )
            self.player.request(tracks, key, order=Order.RANDOM if shuffle else Order.NEXT)

    @Slot(QObject, str)
    def playFrom(self, store: MediaTree, key: str) -> None:
        if store not in self._trees:
            return
        # PySide's Property descriptor erases the concrete row model type.
        rows = cast(TreeRows, store.rows)
        if not store.canPresent or rows.drag:
            return
        snapshot = store.tree
        if (selected := snapshot.by_id.get(key)) and not selected.unsupported:
            self.player.request(
                tree_tracks(snapshot.nodes, frozenset(rows.missing), store.context, rows.drafts.copy()), key
            )

    @Property(QObject, constant=True)
    def playlists(self) -> Playlists:
        return self._playlists

    @Property(QObject, constant=True)
    def mediaPanel(self) -> MediaPanel:
        return self._media_panel

    @Slot()
    def _save_obs(self) -> None:
        self.settings.set_obs(self._obs.snapshot())

    @Slot(bool)
    def setEmptyScheduleVisible(self, empty: bool) -> None:
        self._empty_schedule = empty

    @Property(QObject, constant=True)
    def obs(self) -> ObsStudio:
        return self._obs

    @Property(QObject, constant=True)
    def preferences(self) -> Preferences:
        return self.settings

    @Property(QObject, constant=True)
    def meetingWeeks(self) -> MeetingWeeks:
        return self._weeks

    @Property(QObject, constant=True)
    def automation(self) -> AutomationEditor:
        return self._automation.editor
