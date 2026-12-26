"""One editable tree per destination. Keep asynchronous results scoped to this activation."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from math import isfinite
from os.path import normcase, normpath
from uuid import uuid4

from PySide6.QtCore import Property, QAbstractItemModel, QObject, QTimer, QUrl, Signal, Slot

from solin.core.documents.office import EXTENSIONS as OFFICE_EXTENSIONS
from solin.core.media.assets.service import MediaAssetService
from solin.core.media.framing import IDENTITY_IMAGE_TRANSFORM, ImageTransform
from solin.core.projection import ProjectionGeometry

from .domain import Node, Policy, Tree
from .domain import Slot as Destination
from .operations import Change, Receipt, Request
from .rows import TreeRows
from .scanner import FileRevision, ScannedFile, TreeScanner

CONFIRM_CONTAINER_MEDIA_DELETION = True
_IMPORT_SUFFIXES = (".jwpub", ".jwlplaylist", ".pdf", *OFFICE_EXTENSIONS)


@dataclass(frozen=True, slots=True)
class _Removal:
    revision: int
    key: str
    additional: frozenset[str] | None
    paths: frozenset[str]
    keep_only: bool


def _last_references(tree: Tree, keys: frozenset[str], managed: list[str]) -> frozenset[str]:
    """Use the scan snapshot only. File identity and admission belong to the worker."""
    if not managed:
        return frozenset()
    kept = {item.path for item in tree.nodes if item.id not in keys and item.path}
    # Most snapshots already use the scan's spelling. Normalize only for aliases.
    owned = set(managed)
    if owned.issuperset(tree.paths):
        return frozenset(tree.paths).difference(kept)

    def canonical(path: str) -> str:
        return normcase(normpath(path))

    removed = set(map(canonical, tree.paths)) - set(map(canonical, kept))
    return frozenset(path for path in owned if canonical(path) in removed)


class MediaTree(QObject):
    linkedFolderChanged = Signal()
    stateChanged = Signal()
    titleKeysChanged = Signal()
    restoreChanged = Signal()
    resolvingChanged = Signal()
    scanChanged = Signal()
    filesChecked = Signal(object)
    saved = Signal(bool)
    hasAdditionalMediaChanged = Signal()
    failed = Signal(str, arguments=["reason"])
    reveal = Signal(str, arguments=["key"])
    trimRequested = Signal(str, arguments=["key"])
    importRequested = Signal(object, object)
    copyRequested = Signal(str)
    resolveRequested = Signal(str)
    downloadRequested = Signal(str, arguments=["url"])
    imported = Signal(int, int, int, arguments=["added", "duplicates", "rejected"])

    def __init__(
        self,
        profile: str,
        context: str,
        policy: Policy,
        submit: Callable[[Request], None],
        parent: QObject,
        assets: MediaAssetService,
        geometry: ProjectionGeometry | None = None,
    ):
        super().__init__(parent)
        self._linked_folder: QObject | None = None
        self._confirmation: tuple[str, _Removal] | None = None
        self._profile = profile
        self._context = context
        self._geometry = geometry or ProjectionGeometry()
        self._frame_timer = QTimer(self, singleShot=True, interval=180)
        self._frame_timer.timeout.connect(self._flush_frames)
        self._restore_after_frames = False
        self._submit = submit
        self._additional: dict[str, frozenset[str]] = {}
        self._additional_revision = 0
        self._rows = TreeRows(Tree(policy=policy), self, assets)
        self._title_keys: dict[str, str] = {}
        self._revision = 0
        self._restore_revision: int | None = None
        self._loaded = False
        self._check_requested = False
        self._resolving = False
        self._refresh_requested = False
        self._pending: Request | None = None
        self._scanner = TreeScanner(self)
        self._scanner.finished.connect(self._scanned)
        self._scanner.checked.connect(self._checked)
        self._scanner.busyChanged.connect(self.scanChanged)
        self._batch: tuple[Destination, str, int] | None = None
        self._frozen = False

    def attach_folder(self, folder: QObject) -> None:
        self._confirmation = None
        self._linked_folder = folder
        self.linkedFolderChanged.emit()

    @Property(QObject, notify=linkedFolderChanged)
    def linkedFolder(self) -> QObject | None:
        return self._linked_folder

    @Property(int, notify=stateChanged)
    def revision(self) -> int:
        return self._revision

    @property
    def context(self) -> str:
        return self._context

    @Property(float, constant=True)
    def projectionAspect(self) -> float:
        return self._geometry.aspect_ratio()

    @property
    def tree(self) -> Tree:
        return self._rows.tree

    @Property(QAbstractItemModel, constant=True)
    def rows(self) -> TreeRows:
        return self._rows

    @Property(dict, notify=titleKeysChanged)
    def titleKeys(self) -> dict[str, str]:
        return self._title_keys

    def title_key(self, key: str) -> str:
        return self._title_keys.get(key, "")

    def section_for(self, code: str) -> str:
        return next(
            (key for key, value in self._title_keys.items() if value == code and key in self.tree.by_id), ""
        )

    def set_title_keys(self, keys: dict[str, str]) -> None:
        if keys != self._title_keys:
            self._title_keys = keys
            self.titleKeysChanged.emit()

    @Property(bool, notify=resolvingChanged)
    def resolving(self) -> bool:
        return self._resolving

    def set_resolving(self, value: bool) -> None:
        if value != self._resolving:
            self._resolving = value
            self.resolvingChanged.emit()

    @Property(bool, notify=stateChanged)
    def ready(self) -> bool:
        return self._loaded and not (self._pending or self._frozen or self._batch)

    @Property(bool, notify=stateChanged)
    def loading(self) -> bool:
        return self._pending is not None

    @Property(bool, notify=stateChanged)
    def importing(self) -> bool:
        return self._batch is not None

    @property
    def saving(self) -> bool:
        return bool(self._rows.drafts or (self._pending and self._pending.writing))

    @Property(bool, notify=stateChanged)
    def canPresent(self) -> bool:
        # Framing-only writes never invalidate the visible occurrence or its playback snapshot.
        pending = self._pending
        return bool(self.ready) or bool(pending and pending.framing and not pending.edit and not self._frozen)

    def _editable_frame(self, key: str) -> ImageTransform | None:
        if not self.canPresent or self._rows.drag:
            return None
        node = self.tree.by_id.get(key)
        if not node or node.media_type != "image" or node.pending or node.path in self._rows.missing:
            return None
        return self._rows.drafts.get(key, node.framing)

    @Slot(int, str)
    def resetFraming(self, index: int, key: str) -> None:
        current = self._editable_frame(key)
        if current and not current.equivalent(IDENTITY_IMAGE_TRANSFORM):
            self._rows.stage(index, key, IDENTITY_IMAGE_TRANSFORM)
            self._frame_timer.start()

    @Slot(int, str, int, int, float, float, float)
    def adjustFraming(
        self, index: int, key: str, width: int, height: int, factor: float, dx: float, dy: float
    ) -> None:
        if width <= 0 or height <= 0 or factor <= 0 or not all(map(isfinite, (factor, dx, dy))):
            return
        current = self._editable_frame(key)
        if current is None:
            return
        target = current.adjusted(
            (width, height), self._geometry.aspect_ratio(), factor=factor, dx=dx, dy=dy, constrain=True
        )
        if not current.equivalent(target):
            self._rows.stage(index, key, target)
            self._frame_timer.start()

    @Slot()
    def _flush_frames(self) -> None:
        if self._rows.drafts and not (self._pending or self._rows.drag or self._batch):
            self._request()

    @Property(bool, notify=restoreChanged)
    def canRestore(self) -> bool:
        return self._restore_revision is not None

    def set_restore_revision(self, revision: int | None) -> None:
        if revision != self._restore_revision:
            self._restore_revision = revision
            self.restoreChanged.emit()

    @Slot()
    def restore(self) -> None:
        if self.ready and not self._rows.drag and self._restore_revision == self._revision:
            if self._rows.drafts:
                self._restore_after_frames = True
                self._flush_frames()
            else:
                self._request(restore=True)

    @property
    def scanning(self) -> bool:
        return bool(self._scanner.busy)

    def freeze(self, frozen: bool, retire: bool = False) -> None:
        self._frozen = frozen
        if frozen:
            self._confirmation = None
            self.cancelDrag()
        if retire:
            self._check_requested = False
            self._refresh_requested = False
            self._batch = None
            self._scanner.cancel()
        if frozen:
            self._flush_frames()
        else:
            self._flush_refresh()
        self.stateChanged.emit()

    def shutdown(self) -> None:
        self.freeze(True, True)
        self._scanner.shutdown()

    @Slot()
    def load(self) -> None:
        if not self._pending and not self._loaded and not self._frozen:
            self._request()

    @Slot()
    def refresh(self) -> None:
        """Coalesce invalidations without replacing the model or interrupting an edit."""
        self._refresh_requested = True
        self._flush_refresh()

    def _flush_refresh(self) -> None:
        if self._rows.drafts:
            if self._frozen or self._refresh_requested or not self._frame_timer.isActive():
                self._flush_frames()
            return
        if self._refresh_requested and not (
            self._frozen or self._pending or self._batch or self._rows.drag or self.scanning
        ):
            self._request()
        elif self._check_requested and not self._refresh_requested:
            self.checkFiles()

    def _request(self, edit: Callable[[Tree], Change] | None = None, *, restore: bool = False) -> None:
        self._frame_timer.stop()
        if edit is None and not self._rows.drafts:
            self._refresh_requested = False
        command = Request(
            self._profile,
            self._context,
            self._revision,
            self.tree,
            self._rows.snapshot(),
            edit,
            restore,
            self._rows.drafts.copy(),
        )
        self._pending = command
        self.stateChanged.emit()
        self._submit(command)

    @Slot(object)
    def completed(self, receipt: Receipt) -> None:
        if self._pending is not receipt.request:
            return
        writing = receipt.request.writing
        self._rows.settle(receipt.request.framing, failed=bool(receipt.error))
        if receipt.error:
            self._rows.cancel()
            self._pending = None
            if receipt.error == "conflict":
                self._loaded = False
                self.refresh()
            self.failed.emit(receipt.error)
        else:
            assert receipt.tree is not None and receipt.rows is not None
            self._loaded = True
            self._revision = receipt.revision
            self._rows.publish(receipt.tree, receipt.rows)
            self._pending = None
            if receipt.request.restore:
                self.set_restore_revision(None)
            if not self._refresh_requested and (not writing or receipt.report or receipt.request.restore):
                self.checkFiles()
            if receipt.focus:
                self.reveal.emit(receipt.focus)
            if receipt.report:
                self.imported.emit(*receipt.report)
        if self._restore_after_frames and (receipt.error or not self._rows.drafts):
            self._restore_after_frames = False
            if not receipt.error:
                self._request(restore=True)
        self._flush_refresh()
        self.stateChanged.emit()
        if writing:
            self.saved.emit(not receipt.error)

    @Slot(str)
    def requestDownload(self, key: str) -> None:
        if self.ready and not self._rows.drag and (url := self._rows.downloadable(key)):
            self.downloadRequested.emit(url)

    def save_trim(self, key: str, start: int, end: int, base: int, *, expected: Node | None = None) -> bool:
        """Submit one occurrence edit. Pass the original node to reject a stale draft."""
        node = self.tree.by_id.get(key)
        if (
            not self.ready
            or self._rows.drag
            or not node
            or (expected is not None and node != expected)
            or node.kind != "media"
            or node.media_type not in ("audio", "video")
            or node.pending
            or node.path in self._rows.missing
            or any(type(value) is not int for value in (start, end, base))
        ):
            return False
        try:
            details = node.details.cut(start, end, base)
        except ValueError:
            return False

        def edit(tree: Tree) -> Change:
            index = tree.start[key]
            updated = replace(tree.by_id[key], details=details, duration=base // 10_000)
            return Change((*tree.nodes[:index], updated, *tree.nodes[index + 1 :]), key)

        self._request(edit)
        return True

    @Slot(str, str, float, str)
    def transfer(self, url: str, state: str, progress: float, local_path: str) -> None:
        # The playback service owns the cached file. The occurrence keeps its source URL.
        self._rows.transfer(url, state, progress)

    @Slot(str, str, str, str, str)
    def saveName(self, key: str, kind: str, parent: str, title: str, color: str) -> None:
        if not self.ready or self._rows.drag:
            return
        if key:
            self._request(lambda tree: Change(tree.edit(key, title, color), key))
        else:
            self._request(lambda tree: Change(tree.create(kind, parent, title, color)))

    @Slot(str)
    def toggle(self, key: str) -> None:
        if self.ready and not self._rows.drag and key in self.tree.children and key:
            self._request(lambda tree: Change(tree.toggle(key), key))

    def set_additional_media(self, revision: int, scopes: dict[str, frozenset[str]]) -> None:
        changed = bool(self._additional) != bool(scopes)
        self._additional_revision = revision
        self._additional = scopes
        if changed:
            self.hasAdditionalMediaChanged.emit()
        self.stateChanged.emit()

    @Property(bool, notify=hasAdditionalMediaChanged)
    def hasAdditionalMedia(self) -> bool:
        # Keep the header stable while a fresh index is in flight.
        return bool(self._additional)

    @Property(int, notify=stateChanged)
    def additionalRevision(self) -> int:
        # Provenance arrives separately from the editable rows. Never mix revisions.
        return self._revision if self._additional and self._revision == self._additional_revision else 0

    @Slot(str, int, result=int)
    def additionalCount(self, scope: str, revision: int) -> int:
        if not revision or revision != self.additionalRevision:
            return 0
        return len(self._additional.get(scope, ()))

    def _removal(self, key: str, additional: bool) -> _Removal | None:
        if not self.ready or self._rows.drag:
            return None
        folder = self._linked_folder
        if folder and folder.property("busy"):
            self.failed.emit("folder_busy")
            return None
        managed = folder.property("managedPaths") if folder else []
        if not isinstance(managed, list) or (
            folder
            and folder.property("configured")
            and (not folder.property("available") or folder.property("status"))
        ):
            self.failed.emit("folder_unavailable")
            return None
        scope = None
        if additional:
            if not self.additionalCount(key, self._revision):
                return None
            scope = self._additional[key]
            keys = scope
        elif key in self.tree.by_id:
            keys = frozenset(n.id for n in self.tree.nodes[self.tree.start[key] : self.tree.end[key]])
        else:
            return None
        keep_only = (
            not additional
            and not CONFIRM_CONTAINER_MEDIA_DELETION
            and self.tree.by_id[key].kind in {"section", "subsection"}
        )
        paths = frozenset() if keep_only else _last_references(self.tree, keys, managed)
        return _Removal(self._revision, key, scope, paths, keep_only)

    @Slot(str, bool, result="QVariantMap")
    def prepareRemoval(self, key: str, additional: bool) -> dict[str, str | int]:
        self._confirmation = None
        plan = self._removal(key, additional)
        if plan is None:
            return {}
        token = uuid4().hex
        self._confirmation = token, plan
        return dict(
            token=token,
            revision=plan.revision,
            files=len(plan.paths),
            count=len(plan.additional or ()),
            keepOnly=plan.keep_only,
        )

    @Slot(str)
    def cancelRemoval(self, token: str) -> None:
        if self._confirmation and self._confirmation[0] == token:
            self._confirmation = None

    def _confirmed(self, key: str, additional: bool, token: str) -> _Removal | None:
        confirmation, self._confirmation = self._confirmation, None
        plan = self._removal(key, additional)
        if plan is None:
            return None
        if token:
            if confirmation == (token, plan):
                return plan
        elif not plan.paths:
            # Direct logical edits cannot authorize physical deletion.
            return plan
        self.failed.emit("conflict")
        return None

    @Slot(str, int, str)
    def removeAdditionalMedia(self, scope: str, revision: int, token: str = "") -> None:
        if not self.additionalCount(scope, revision):
            return
        plan = self._confirmed(scope, True, token)
        if plan and (keys := plan.additional):
            self._request(lambda tree: Change(tree.remove_media(keys), removals=plan.paths))

    @Slot(str, bool, str)
    def remove(self, key: str, keep: bool, token: str = "") -> None:
        if plan := self._confirmed(key, False, token):
            keep_media = (keep or plan.keep_only) and self.tree.by_id[key].kind in ("section", "subsection")
            paths = frozenset() if keep_media else plan.paths
            self._request(lambda tree: Change(tree.remove(key, keep_media), removals=paths))

    @Slot(str, "QVariantMap", result="QVariantList")
    def destinations(self, key: str, titles: dict[str, str]) -> list[dict]:
        tree = self.tree
        if key not in tree.by_id:
            return []
        item = tree.by_id[key]
        result = []
        for parent in tree.children:
            if tree.accepts(item.kind, parent, key):
                group = tree.by_id.get(parent)
                label = titles.get(parent, group.title) if group else ""
                if group and group.parent:
                    label = titles.get(group.parent, tree.by_id[group.parent].title) + "  /  " + label
                result.append(
                    dict(
                        key=parent,
                        title=label,
                        size=tree.count(parent, key),
                        position=tree.ordinal[key] if parent == item.parent else -1,
                    )
                )
        return result

    @Slot(str, str, int)
    def move(self, key: str, parent: str, index: int) -> None:
        if self.ready and not self._rows.drag:
            self._request(lambda tree: Change(tree.move(key, Destination(parent, index)), key))

    @Slot(str, result=int)
    def beginDrag(self, key: str) -> int:
        if not self.ready or self._rows.drag or (key and self._rows.position(key) < 0):
            return 0
        return self._rows.begin(key)

    @Slot(str, float, int, result=bool)
    def aim(self, key: str, fraction: float, depth: int) -> bool:
        """Return whether the hovered group accepted the drop inside its body."""
        drag = self._rows.drag
        if not drag or self._pending:
            return False
        target = drag.locate(key, fraction, depth)
        self._rows.place(target)
        return bool(key and target and target.slot.parent == key)

    @Slot(int, int, bool)
    def hoverGap(self, advance: int, depth: int, leave_group: bool) -> None:
        drag = self._rows.drag
        if not drag or not drag.target or self._pending:
            return
        row = drag.target.row
        # A tall placeholder may hide the next sibling below the viewport.
        if advance > 0 and row < len(drag.keys):
            self.aim(drag.keys[min(row + advance, len(drag.keys)) - 1], 0.6, depth)
        elif leave_group:
            self._rows.place(drag.boundary(row, depth))
        else:
            # The pointer returned from an invalid area to the last visible slot.
            drag.valid = True

    @Slot()
    def cancelDrag(self) -> None:
        if not self._pending:
            self._rows.cancel()
            self._flush_refresh()

    @Slot()
    def drop(self) -> None:
        drag = self._rows.drag
        if drag and drag.valid and drag.target and drag.source and self.ready:
            source, where = drag.source, drag.target.slot
            self._request(lambda tree: Change(tree.move(source, where), source))
        else:
            self.cancelDrag()

    def invalidate_files(self) -> None:
        """A change during a scan or edit needs one fresh check once it settles."""
        if self._loaded:
            self._check_requested = True
            self._flush_refresh()

    @Slot()
    def checkFiles(self) -> None:
        if self.ready and not self._scanner.busy:
            self._check_requested = False
            if paths := self.tree.paths:
                self._scanner.check(paths, self._rows.versions)
            else:
                self.filesChecked.emit(set())

    @Slot(object, object)
    def _checked(self, missing: set[str], versions: dict[str, FileRevision] | None) -> None:
        if not self._check_requested and not self._refresh_requested:
            self._rows.check_paths(missing, versions)
            self.filesChecked.emit(missing)
        self._flush_refresh()

    @Slot("QList<QUrl>", str, str, result=bool)
    def addFiles(self, urls: list[QUrl], parent: str, relink: str) -> bool:
        drag = self._rows.drag
        if not self.ready or (drag and (drag.source or not drag.target)):
            self.cancelDrag()
            return False
        where = drag.target.slot if drag and drag.target else Destination(parent, self.tree.count(parent))
        paths = tuple(url.toLocalFile() for url in urls if url.isLocalFile())
        if not paths or self._scanner.busy:
            self.cancelDrag()
            self.failed.emit("busy" if self._scanner.busy else "files")
            return False
        if not relink and any(path.lower().endswith(_IMPORT_SUFFIXES) for path in paths):
            self.cancelDrag()
            self.importRequested.emit(paths, where if drag or parent else None)
            return True
        self._batch = where, relink, len(urls) - len(paths)
        self.cancelDrag()
        self.stateChanged.emit()
        self._scanner.start(paths)
        return True

    def insert(self, items: tuple[Node, ...], where: Destination) -> bool:
        if not self.ready or self._rows.drag or not items:
            return False

        def apply(tree: Tree) -> Change:
            nodes, duplicates = tree.insert_media(items, where)
            return Change(nodes, "", (len(items) - duplicates, duplicates, 0))

        self._request(apply)
        return True

    def resolved(self, before: Node, after: Node) -> bool:
        if not self.ready or self._rows.drag or self.tree.by_id.get(before.id) != before or after.pending:
            return False
        self._request(lambda tree: Change(tuple(after if n.id == before.id else n for n in tree.nodes)))
        return True

    @Slot(object, int)
    def _scanned(self, files: tuple[ScannedFile, ...], rejected: int) -> None:
        if not self._batch:
            return
        (where, relink, skipped), self._batch = self._batch, None
        if not files:
            self._flush_refresh()
            self.failed.emit("files")
            self.stateChanged.emit()
            return

        def insert(tree: Tree) -> Change:
            items = tuple(
                Node(uuid4().hex, "media", f.title, path=f.path, media_type=f.media_type, duration=f.duration)
                for f in files
            )
            nodes, duplicates = tree.import_files(items, where, relink)
            return Change(nodes, relink, (len(files) - duplicates, duplicates, rejected + skipped))

        self._request(insert)
