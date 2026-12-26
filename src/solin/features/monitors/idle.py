"""Session-only selection of the background shared by all audience outputs."""

from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from PySide6.QtCore import Property, QObject, QUrl, Signal, Slot

from solin.core.media.assets.service import MediaAssetService
from solin.core.media.cache import PlaybackLease
from solin.core.media.catalog import MediaCatalog
from solin.core.media.publication_assets import PublicationAssetStore
from solin.core.tasks import Tasks

from ..playback.presenter import Playback
from ..yeartext.presenter import YearText

_IMAGES = (".jpg", ".jpeg", ".png", ".bmp", ".gif", ".webp", ".tiff", ".tif")
_VIDEOS = (".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".wmv", ".flv")


@dataclass(slots=True)
class _Selection:
    revision: int
    path: str = ""
    kind: str = ""  # Empty for the generated annual frame.
    title: str = ""
    pins: ExitStack = field(default_factory=ExitStack)

    def resolve(self, database: Path) -> str:
        lease = PlaybackLease()
        self.pins.callback(lease.release)
        local = lease.acquire(MediaCatalog(database), self.path)
        path = Path(local)
        if not path.is_absolute():
            return ""
        if self.kind == "image":
            self.pins.enter_context(PublicationAssetStore(database).lease([local]))
        return local if path.is_file() else ""


class IdleScreen(QObject):
    """Keep the confirmed selection and its cache pins until a replacement is live."""

    changed = Signal()
    activityChanged = Signal()

    def __init__(
        self, database: Path, assets: MediaAssetService, annual: YearText, player: Playback, parent: QObject
    ):
        super().__init__(parent)
        self._database = database
        self._assets = assets
        self._annual = annual
        self._player = player
        self._tasks = Tasks(self)
        self._tasks.idle.connect(self.activityChanged)
        self._revision = 0
        self._active = _Selection(0)
        self._pending: _Selection | None = None
        self._fail: Callable[[], None] | None = None
        self._releasing: dict[int, ExitStack] = {}
        self._closed = False
        self._scene_demand = False
        self._resolving = False
        self._error = ""
        player.engine.idleApplied.connect(self._applied)
        player.engine.idleFailed.connect(self._lost)
        player.outputsChanged.connect(self._sync)
        annual.previewChanged.connect(self._sync)

    @property
    def running(self) -> bool:
        return self._tasks.running

    @Property(str, constant=True)
    def imagePatterns(self) -> str:
        return " ".join(f"*{ext}" for ext in _IMAGES)

    @Property(str, constant=True)
    def videoPatterns(self) -> str:
        return " ".join(f"*{ext}" for ext in _VIDEOS)

    @Property(bool, notify=changed)
    def busy(self) -> bool:
        return self._pending is not None

    @Property(str, notify=changed)
    def path(self) -> str:
        return self._active.path if self._active.kind else ""

    @Property(str, notify=changed)
    def kind(self) -> str:
        return self._active.kind

    @Property(str, notify=changed)
    def title(self) -> str:
        return self._active.title

    @Property(str, notify=changed)
    def error(self) -> str:
        return self._error

    @property
    def _frame(self) -> QUrl:
        # Qt's Property descriptor erases the getter's return type in the stubs.
        return cast(QUrl, self._annual.preview)

    @Property(QUrl, notify=changed)
    def preview(self) -> QUrl:
        item = self._active
        if not item.kind:
            return self._frame
        return self._assets.url(item.path, item.kind, current=True, generation=item.revision)

    @Slot(QUrl)
    def choose(self, url: QUrl) -> None:
        path = Path(url.toLocalFile())
        suffix = path.suffix.lower()
        kind = "image" if suffix in _IMAGES else "video" if suffix in _VIDEOS else ""
        self.select(str(path), kind, path.stem)

    def select(self, path: str, kind: str, title: str, failed: Callable[[], None] | None = None) -> None:
        if self._closed or self._pending:
            return
        self._error = ""
        self._revision += 1
        item = _Selection(self._revision, path, kind, title)
        self._pending = item
        self._fail = failed
        if kind not in ("image", "video"):
            self._applied(item.revision, "invalid_source")
            return
        self._resolving = True
        self._tasks.start(lambda _: item.resolve(self._database), self._resolved)
        self.changed.emit()

    def _resolved(self, local: str | None) -> None:
        self._resolving = False
        item = self._pending
        if not item:
            return
        if self._closed:
            self._release(item)
            self._pending = None
        elif not local:
            self._applied(item.revision, "unavailable")
        else:
            item.path = local
            self._player.engine.set_idle(item.revision, local, item.kind)

    @Slot()
    def clear(self) -> None:
        if self._closed or self._pending:
            return
        self._revision += 1
        path = self._frame.toLocalFile()
        self._pending = _Selection(self._revision, path)
        self._error = ""
        self.changed.emit()
        self._player.engine.set_idle(self._revision, path, "image" if path else "")

    def set_scene_demand(self, visible: bool) -> None:
        self._scene_demand = visible
        self._sync()

    @Slot()
    def _sync(self) -> None:
        if self._closed or self._active.kind:
            return
        if (
            (self._player.projecting or self._scene_demand)
            and not self._pending
            and self._active.path != self._frame.toLocalFile()
        ):
            self.clear()
        else:
            self.changed.emit()

    @Slot(int, str)
    def _lost(self, revision: int, error: str) -> None:
        if self._closed or revision != self._active.revision:
            return
        failed, self._active = self._active, _Selection(0)
        self._release(failed)
        self._error = error
        if failed.kind:
            self._sync()
        else:
            self.changed.emit()

    @Slot(int, str)
    def _applied(self, revision: int, error: str) -> None:
        if self._closed:
            return
        item = self._pending
        if not item or revision != item.revision:
            return
        self._pending = None
        failed, self._fail = self._fail, None
        self._error = error
        if error:
            self._release(item)
            if failed:
                failed()
        else:
            self._release(self._active)
            self._active = item
        # A newer font or edition may have completed while this request was in flight.
        # Never auto-retry the same failed annual frame.
        if self._active.kind or (error and not item.kind and item.path == self._frame.toLocalFile()):
            self.changed.emit()
        else:
            self._sync()

    def _release(self, item: _Selection) -> None:
        if item.kind:
            self._releasing[item.revision] = item.pins

            def released(_: object) -> None:
                self._releasing.pop(item.revision, None)

            self._tasks.start(lambda _: item.pins.close(), released)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._fail = None
        self._release(self._active)
        if self._pending and not self._resolving:
            self._release(self._pending)
            self._pending = None

    def shutdown(self) -> None:
        self.close()
        self._tasks.shutdown()
        # The application event loop may already have stopped before delivery.
        if self._pending:
            self._pending.pins.close()
        for pins in self._releasing.values():
            pins.close()
        self._releasing.clear()
