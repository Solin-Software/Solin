"""Profile-owned editing session. Only committed snapshots can reach the audience."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import cast
from uuid import uuid4

from PySide6.QtCore import Property, QCoreApplication, QObject, Signal, Slot
from PySide6.QtGui import QImage

from solin.core.media.image_adjustments import RANGES, normalize_image
from solin.core.media.protocol import FEED_PREFIX, MAX_FEEDS, THUMBNAIL_PREFIX
from solin.core.media.sidecar.scene_previews import PREFIX as PREVIEW_PREFIX
from solin.core.scenes.framing import fitted_frame
from solin.core.scenes.room import PROGRAM_FEED, ROOM_PREFIX, ROOM_SCENE_PREFIX, RoomLayout
from solin.core.tasks import Tasks

from ..playback.presenter import Playback
from .camera import CameraSettings
from .channel import SceneChannel
from .composition import camera_bindings, camera_diagnostics, camera_usage
from .devices import DeviceWatch
from .onvif import OnvifDiscovery
from .operator_state import OperatorState
from .program import ProgramGate
from .ptz import PtzControls, PtzCoordinator, entry_cameras
from .recording import ProgramRecording
from .room import RoomPreview, combined_document, room_layer
from .routing import BUSES, SceneRoutes, Selection
from .store import SceneStore
from .windows import WindowPicker


def _find(rows: list[dict], key: str) -> dict:
    return next((row for row in rows if row["id"] == key), {})


def render_document(document: dict) -> dict:
    """Only composition inputs belong on the media channel. Camera control stays local."""
    return {
        "transition": document["transition"],
        "scenes": [{key: row[key] for key in ("id", "layers", "transition")} for row in document["scenes"]],
        "cameras": [
            {
                key: row[key]
                for key in ("id", "kind", "deviceId", "uri", "transport", "latency", "mode", "credentialRef")
            }
            | ({"image": row["image"]} if row.get("image") else {})
            for row in document["cameras"]
        ],
    }


@dataclass(frozen=True, slots=True)
class SceneSnapshot:
    app: dict
    room: dict
    controls: dict
    render: dict
    usage: dict
    room_usage: dict
    undo: bool
    redo: bool
    room_undo: bool
    room_redo: bool


class SceneEditor(QObject):
    """One editing context, with independent selection, history and routing."""

    documentChanged = Signal()
    selectionChanged = Signal()
    statusChanged = Signal()
    surfaceChanged = Signal()
    cameraSaved = Signal()
    cameraDiagnosticsChanged = Signal()
    activityChanged = Signal()
    saved = Signal(bool)
    captureRequested = Signal(str, str)
    picturesChanged = Signal()
    feedFailed = Signal(str)
    thumbnailCapacityChanged = Signal()
    roomChanged = Signal()

    def __init__(self, owner: Scenes, parent: QObject):
        super().__init__(parent)
        self._owner = owner
        self._routes = SceneRoutes(linked=self is not owner)
        self._diagnostics: dict[str, dict] = {}
        self._doc: dict = {}
        self._scene: dict = {}
        self._layer: dict = {}
        self._full = ""
        self._undo = self._redo = False
        self.selectionChanged.connect(self._sync_ptz)
        if self is not owner:
            self._ptz = owner._ptz_service.create(self)
            owner.roomChanged.connect(self.roomChanged)
            owner.statusChanged.connect(self.statusChanged)
            owner.picturesChanged.connect(self.picturesChanged)
            owner.surfaceChanged.connect(self.surfaceChanged)
            owner.thumbnailCapacityChanged.connect(self.thumbnailCapacityChanged)
            owner.feedFailed.connect(self.feedFailed)

    @Property(bool, constant=True)
    def isRoomEditor(self) -> bool:
        return self is not self._owner

    @Slot(str, result=str)
    def renderId(self, key: str) -> str:
        return ROOM_SCENE_PREFIX + key if self.isRoomEditor and key else key

    def _local_id(self, key: str) -> str:
        if not self.isRoomEditor:
            return key
        return key.removeprefix(ROOM_SCENE_PREFIX) if key.startswith(ROOM_SCENE_PREFIX) else ""

    @Property(bool, notify=roomChanged)
    def routesLocked(self) -> bool:
        room = self._owner._room
        if self.isRoomEditor:
            return not room or room.phase != "live"
        return bool(room and room.locked)

    @Property(str, notify=roomChanged)
    def roomPreviewId(self) -> str:
        return self._owner._room.layout.id if self._owner._room else ""

    @Property(bool, notify=roomChanged)
    def roomReady(self) -> bool:
        return bool(self._owner._room and self._owner._room.ready)

    @Property(bool, notify=roomChanged)
    def roomLive(self) -> bool:
        return bool(self._owner._room and self._owner._room.live)

    @Slot()
    def ensureLoaded(self) -> None:
        owner = self._owner
        if owner._store and not owner._closed and not owner._doc and not owner._busy:
            owner._submit("load", {})

    @property
    def accepts_commands(self) -> bool:
        return bool(self._doc) and not (
            self._owner._closed
            or self._owner.frozen
            or self._owner._busy
            or self.routesLocked
            or self._owner._error == "conflict"
        )

    @Property(QObject, constant=True)
    def operator(self) -> OperatorState:
        return self._owner._operator

    @Property(QObject, constant=True)
    def ptzService(self) -> PtzCoordinator:
        return self._owner._ptz_service

    @Property(dict, notify=picturesChanged)
    def pictures(self) -> dict:
        return self._owner._operator.pictures

    def _has_preset(self, camera: str, key: str) -> bool:
        row = _find(self._doc.get("cameras", []), camera)
        return bool(key and _find(row.get("presets", []), key))

    @Slot(str, str)
    def capturePreset(self, camera: str, key: str) -> None:
        if not self._owner._closed and not self._owner.frozen and self._has_preset(camera, key):
            self.captureRequested.emit(camera, key)

    @Slot(str, str, QImage)
    def savePicture(self, camera: str, key: str, image: QImage) -> None:
        if not self._owner._closed and not image.isNull() and self._has_preset(camera, key):
            self._owner._operator.picture(key, image)

    @Property(int, notify=thumbnailCapacityChanged)
    def thumbnailCapacity(self) -> int:
        # Full-size surfaces take precedence. While both grids are visible, the
        # active room takes the first thumbnail slots and the app uses the rest.
        slots = self._owner._thumbnail_slots
        return slots if self.isRoomEditor else max(0, slots - self._owner._room_thumbnails)

    @Property(dict, constant=True)
    def imageRanges(self) -> dict:
        return {key: list(bounds) for key, bounds in RANGES.items()}

    @Property(dict, constant=True)
    def imageDefaults(self) -> dict:
        return normalize_image({})

    @Property(bool, notify=statusChanged)
    def imageAdjustmentsAvailable(self) -> bool:
        return self._owner._image_available

    @Slot(str, result="QVariantMap")
    def imageSource(self, key: str) -> dict:
        """Project only the edited camera across the Qt boundary on document changes."""
        camera = _find(self._doc.get("cameras", []), key)
        if not camera:
            return {}
        return {
            "collectionId": self._doc["collectionId"],
            "name": camera["name"],
            "image": normalize_image(camera.get("image", {})),
        }

    @Slot(str, "QVariantMap")
    def previewImage(self, target: str, image: dict) -> None:
        drafts = self._owner._image_drafts
        if target not in drafts or self._owner._closed or not self._owner._image_available:
            return
        try:
            settings = normalize_image(image)
        except ValueError:
            return
        if drafts[target] != settings:
            drafts[target] = settings
            self._owner._channel.image_draft(drafts.copy())

    @Slot(str, str, int, int, bool, result=str)
    def bindFeed(self, key: str, endpoint: str, width: int, height: int, thumbnail: bool) -> str:
        if self._owner._closed or not endpoint or not key:
            return ""
        preview = key.startswith("@image:")
        if preview:
            key = "@camera:" + key.removeprefix("@image:")
        draft = None
        if key.startswith("@camera:"):
            camera = _find(self._doc.get("cameras", []), key.removeprefix("@camera:"))
            if not camera:
                return ""
            if preview:
                draft = normalize_image(camera.get("image", {}))
        elif key not in (PROGRAM_FEED, self._owner.roomPreviewId) and not _find(
            self._doc.get("scenes", []), key
        ):
            return ""
        if thumbnail:
            # Admit room thumbnails ahead of application cards, below full-size feeds.
            taken = sum(
                target.startswith(THUMBNAIL_PREFIX)
                and value.startswith(ROOM_SCENE_PREFIX) == self.isRoomEditor
                for target, value in self._owner._feeds.items()
            )
            if taken >= cast(int, self.thumbnailCapacity):
                return ""
        elif not self._owner._thumbnail_slots:
            return ""
        target = (THUMBNAIL_PREFIX if thumbnail else FEED_PREFIX) + uuid4().hex
        if draft is not None:
            self._owner._image_drafts[target] = draft
        self._owner._feeds[target] = key if key.startswith("@") else self.renderId(key)
        if not thumbnail or self.isRoomEditor:
            # Free lower-priority slots before the binding reaches the sidecar.
            self._owner.thumbnailCapacityChanged.emit()
        self._owner._player.engine.command(
            0, "feed", target=target, endpoint=endpoint, width=width, height=height
        )
        self._owner.surfaceChanged.emit()
        self._owner._sync()
        return target

    @Slot(str)
    def detachFeed(self, target: str) -> None:
        if self._owner._closed:
            return
        key = self._owner._feeds.pop(target, None)
        if key:
            self._owner._image_drafts.pop(target, None)
            self._owner._player.engine.command(0, "feed", target=target, endpoint="")
            if key.startswith(ROOM_SCENE_PREFIX) or not target.startswith(THUMBNAIL_PREFIX):
                self._owner.thumbnailCapacityChanged.emit()
            self._owner.surfaceChanged.emit()
            self._owner._sync()

    @Property(QObject, constant=True)
    def cameras(self) -> CameraSettings:
        return self._owner._camera

    @Property(QObject, constant=True)
    def windows(self) -> WindowPicker:
        return self._owner._windows

    @Property(QObject, constant=True)
    def onvif(self) -> OnvifDiscovery:
        return self._owner._onvif

    @Property(QObject, constant=True)
    def ptz(self) -> PtzControls:
        return self._ptz

    @Slot()
    def _sync_ptz(self) -> None:
        self._ptz.bind(
            self._owner._controls,
            room_layer(self._layer) if self.isRoomEditor and self._layer else self._layer,
        )

    @Property(dict, notify=documentChanged)
    def document(self) -> dict:
        return self._doc

    @Property(str, notify=selectionChanged)
    def sceneId(self) -> str:
        return self._scene.get("id", "")

    @Property(str, notify=selectionChanged)
    def layerId(self) -> str:
        return self._layer.get("id", "")

    @Property(dict, notify=selectionChanged)
    def scene(self) -> dict:
        return self._scene

    @Property(list, notify=selectionChanged)
    def entryCameras(self) -> list[dict]:
        return entry_cameras(self._doc, self._scene)

    @Property(dict, notify=selectionChanged)
    def layer(self) -> dict:
        return self._layer

    @Property(bool, notify=documentChanged)
    def ready(self) -> bool:
        return bool(self._doc)

    @Property(bool, notify=documentChanged)
    def canUndo(self) -> bool:
        return self._undo

    @Property(bool, notify=documentChanged)
    def canRedo(self) -> bool:
        return self._redo

    @Property(bool, notify=statusChanged)
    def busy(self) -> bool:
        return self._owner._busy

    @Property(str, notify=statusChanged)
    def liveId(self) -> str:
        return self._local_id(self._owner._live)

    @Property(bool, notify=statusChanged)
    def projecting(self) -> bool:
        return self._owner._player.projecting

    @Property(bool, notify=statusChanged)
    def online(self) -> bool:
        return self._owner._online

    @Property(str, notify=statusChanged)
    def error(self) -> str:
        return self._owner._error

    @Property(bool, notify=surfaceChanged)
    def surfaceError(self) -> bool:
        return self._owner._surface_error

    @Property(QObject, constant=True)
    def surfaceSession(self) -> QObject:
        return self._owner._player.engine.surfaces

    @Property(dict, notify=statusChanged)
    def sourceSizes(self) -> dict:
        return (
            {self._local_id(k): v for k, v in self._owner._sizes.items() if self._local_id(k)}
            if self.isRoomEditor
            else self._owner._sizes
        )

    @Slot(float, result="QVariantMap")
    def sourceFrame(self, aspect: float) -> dict:
        """Sample the selected picture at gesture start, in unmirrored canvas fractions."""
        if not self._layer or not self._owner._online or aspect <= 0:
            return {}
        size = self._owner._sizes.get(self.renderId(self._layer["id"]))
        if not size or not size["width"] or not size["height"]:
            return {}
        sw, sh = size["width"], size["height"]
        width, height = self._layer["width"] * aspect, self._layer["height"]
        frame = fitted_frame(self._layer, (sw, sh), width, height)
        if not frame:
            return {}
        left, top, right, bottom = frame.crop
        dx, dy = (width - frame.width) / 2, (height - frame.height) / 2
        return dict(
            crop=dict(left=left / sw, top=top / sh, right=right / sw, bottom=bottom / sh),
            width=frame.width / aspect,
            height=frame.height,
            left=(dx + frame.dx) / aspect,
            right=(dx - frame.dx) / aspect,
            top=dy + frame.dy,
            bottom=dy - frame.dy,
        )

    @Property("QStringList", notify=statusChanged)  # pyright: ignore[reportArgumentType] -- Qt metatype
    def failedSceneIds(self) -> list[str]:
        return [self._local_id(k) for k in self._owner._failed_scenes if self._local_id(k)]

    @Property("QStringList", notify=statusChanged)  # pyright: ignore[reportArgumentType] -- Qt metatype
    def missingWindowLayerIds(self) -> list[str]:
        return [self._local_id(k) for k in self._owner._missing_windows if self._local_id(k)]

    @Property(dict, notify=cameraDiagnosticsChanged)
    def cameraDiagnostics(self) -> dict:
        return self._diagnostics

    @Slot()
    def dismissError(self) -> None:
        self._owner._error = ""
        self._owner.statusChanged.emit()

    @Slot(str)
    def selectScene(self, key: str) -> None:
        if self._owner._busy or self._owner._closed or not self._doc or key == self.sceneId:
            return
        if scene := _find(self._doc["scenes"], key):
            self._scene, self._layer, self._full = scene, {}, ""
            self.selectionChanged.emit()
            self._owner._sync()

    @Slot(str)
    def selectLayer(self, key: str) -> None:
        if not self._owner._busy and not self._owner._closed and key != self.layerId:
            self._layer = _find(self._scene.get("layers", []), key)
            self.frameSource("")
            self.selectionChanged.emit()

    @Property(bool, notify=documentChanged)
    def programEnabled(self) -> bool:
        return self._doc.get("programEnabled", False)

    @Property(str, notify=statusChanged)
    def programId(self) -> str:
        return self._local_id(self._owner._program)

    @Property(str, notify=statusChanged)
    def programState(self) -> str:
        if not self.programEnabled:
            return "off"
        return self._owner._health if self._owner._health != "off" else "starting"

    @Property(str, notify=statusChanged)
    def programError(self) -> str:
        return self._owner._reason if self.programEnabled else ""

    @Property(str, notify=statusChanged)
    def desiredProjection(self) -> str:
        if self.isRoomEditor:
            return cast(str, self.desiredProgram)
        if self._owner._room and self._owner._room.controls_outputs:
            return self._owner._gate.desired
        return self._routes.resolve(self._doc, "projection") if self._doc else ""

    @Property(str, notify=statusChanged)
    def desiredProgram(self) -> str:
        if self.isRoomEditor and self.routesLocked:
            return self._routes.resolve(self._doc, "program") if self._doc else ""
        return self._local_id(self._owner._gate.desired)

    @Property(QObject, constant=True)
    def recording(self) -> ProgramRecording:
        return self._owner.recorder

    @Slot(bool)
    def enableProgram(self, enabled: bool) -> None:
        if enabled != self.programEnabled:
            self.execute("setProgramEnabled", {"enabled": enabled})

    @Property(bool, notify=statusChanged)
    def canReturnProgram(self) -> bool:
        return self._can_return("program")

    @Property(bool, notify=statusChanged)
    def canReturnProjection(self) -> bool:
        return self._can_return("projection")

    def _can_return(self, bus: str) -> bool:
        return bool(
            not self.routesLocked and self._doc and bus in BUSES and self._routes.can_return(self._doc, bus)
        )

    @Slot(str, str)
    def setReturn(self, bus: str, key: str) -> None:
        if self._can_return(bus):
            self._choose(bus, key, True)

    @Slot(str, str, result=bool)
    def take(self, bus: str, key: str) -> bool:
        """Report admission through the same route and PTZ policy for every local client."""
        return self._choose(bus, key, False)

    def _choose(self, bus: str, key: str, return_only: bool) -> bool:
        if not self.accepts_commands or bus not in BUSES:
            return False
        if not _find(self._doc.get("scenes", []), key):
            return False
        selection = self._routes.select(self._doc, bus, key, return_only=return_only)
        if all(self._doc[k] == v for k, v in selection.routes.items()):
            self._routes.commit(selection)
            self._owner._error = ""
            self._owner._sync(operate=bool(selection.program_take), retry=True)
            self._owner.statusChanged.emit()
        else:
            self._submit("setRoutes", selection.routes, selection=selection)
        return True

    @Slot(str, "QVariantMap", result=bool)
    def execute(self, action: str, args: dict) -> bool:
        """Return whether this editor accepted a command and will emit saved."""
        if (
            self._owner._busy
            or self._owner.frozen
            or self._owner._closed
            or not self._doc
            or action in ("load", "saveCamera")
        ):
            return False
        if (
            not self.isRoomEditor
            and self.routesLocked
            and action
            in (
                "setAutomatic",
                "setRoutes",
                "setProgramEnabled",
                "setMedia",
                "activateCollection",
                "deleteCollection",
                "deleteScene",
                "undo",
                "redo",
            )
        ):
            return False
        if action == "setAutomatic":
            enabled = args.get("enabled")
            if not isinstance(enabled, bool) or enabled == self._doc["automatic"]:
                return False
            selection = self._routes.automation(self._doc, enabled, cast(str, self.desiredProgram))
            self._submit(action, selection.routes | {"enabled": enabled}, selection=selection)
            return True
        if self._owner.recorder.busy and action in (
            "setProgramEnabled",
            "createCollection",
            "deleteCollection",
            "activateCollection",
        ):
            return False
        self._submit(action, args | {"sceneId": self.sceneId})
        return True

    def _submit(
        self,
        action: str,
        args: dict,
        *,
        selection: Selection | None = None,
        capture: bool = False,
        retry_output: bool = False,
    ) -> None:
        self._owner._submit_edit(self, action, args, selection, capture=capture, retry_output=retry_output)

    def _select_document(self, action: str, doc: dict, refresh: bool) -> None:
        scenes = doc["scenes"]
        key = self._scene.get("id", "")
        layer = self._layer.get("id", "")
        if self._doc.get("collectionId") != doc["collectionId"]:
            key, layer = scenes[0]["id"], ""
        elif action in ("createScene", "duplicateScene"):
            previous = {item["id"] for item in self._doc["scenes"]}
            key = next(row["id"] for row in scenes if row["id"] not in previous)
            layer = ""
        self._scene = _find(scenes, key) or scenes[0]
        layers = self._scene["layers"]
        if action in ("addLayer", "saveCamera"):
            previous = {item["id"] for item in _find(self._doc["scenes"], key).get("layers", [])}
            layer = next((row["id"] for row in layers if row["id"] not in previous), layer)
        self._layer = _find(layers, layer)

        self._doc = doc
        self._routes.reconcile(doc)
        if refresh:
            self._full = ""

    @Slot()
    def retry(self) -> None:
        self._owner._retry()

    @Slot(str, int, int)
    def bindSurface(self, endpoint: str, width: int, height: int) -> None:
        owner = self._owner
        if owner._closed or (not endpoint and owner._canvas is not self):
            return
        owner._player.engine.command(0, "editor", endpoint=endpoint, width=width, height=height)
        owner._canvas = self if endpoint else None
        owner._surface_error = False
        self._full = ""
        owner.surfaceChanged.emit()
        owner._sync()

    @Slot("QVariantMap")
    def draft(self, layer: dict) -> None:
        if (
            self._owner._canvas is self
            and not self.busy
            and layer.get("id") == self.layerId
            and not self._full
        ):
            self._owner._channel.draft(room_layer(layer) if self.isRoomEditor else layer)

    @Slot()
    def cancelDraft(self) -> None:
        if self._owner._canvas is self:
            self._owner._channel.draft({})

    @Slot(str)
    def frameSource(self, key: str) -> None:
        if self._full != key and (not key or key == self.layerId):
            self._full = key
            self._owner._sync()


class Scenes(SceneEditor):
    """Single profile owner of physical outputs, camera controls and storage."""

    roomTakeRejected = Signal()
    started = Signal()
    previewReady = Signal(dict)
    roomReturned = Signal()
    roomFailed = Signal(str)

    def __init__(
        self, database: Path, profile: str, player: Playback, parent: QObject, *, cache: Path | None = None
    ):
        super().__init__(self, parent)
        self.tasks = Tasks(self)
        self._database = database
        self._profile = profile
        self._store: SceneStore | None = None
        self._player = player
        self._camera = CameraSettings(profile, self.tasks, self)
        self._camera.saved.connect(self._save_camera)
        self._onvif = OnvifDiscovery(self, self.tasks)
        self.recorder = ProgramRecording(database, profile, player.engine, self)
        self.recorder.tasks.idle.connect(self.activityChanged)
        self.statusChanged.connect(self._update_recording)
        self._operator = OperatorState(database, profile, cache, self)
        self.tasks.idle.connect(self.activityChanged)
        self._operator.tasks.idle.connect(self.activityChanged)
        self._operator.loaded.connect(self._resume)
        self._operator.failed.connect(self._storage_failed)
        self._operator.changed.connect(self.picturesChanged)
        self._ptz_service = PtzCoordinator(profile, self.tasks, self)
        self._ptz = self._ptz_service.create(self)
        self._ptz_service.stored.connect(self._save_preset)
        self._gate = ProgramGate(self._ptz_service, self)
        self._gate.changed.connect(self._sync)
        self._gate.rejected.connect(self._rejected)
        self._feeds: dict[str, str] = {}
        self._image_drafts: dict[str, dict] = {}
        self._image_available = True
        self._preview_token = ""
        self._preview_ids: tuple[str, ...] = ()
        self._program = ""
        self._outgoing: list[str] = []
        self._health = "off"
        self._reason = ""
        self._devices = DeviceWatch(self.tasks, self)
        self._devices.changed.connect(self._device_change)
        self._room: RoomPreview | None = None
        self._room_output = False
        self._channel = SceneChannel(player.engine, self)
        self._windows = WindowPicker(self._channel, self)
        self._channel.applied.connect(self._applied)
        self._channel.previewReady.connect(self.previewReady)
        self._channel.program.connect(self._program_status)
        self._channel.feedFailed.connect(self._feed_failed)
        self._channel.offline.connect(self._offline)
        player.engine.surfaces.stateChanged.connect(self._renderer_changed)
        player.engine.editorFailed.connect(self._lost)
        player.outputsChanged.connect(self._sync)
        player.outputsChanged.connect(self.statusChanged)
        player.stateChanged.connect(self._media_changed)
        self._render: dict = {}
        self._sizes: dict = {}
        self._live = ""
        self._submitted = False

        self._controls: dict = {}
        self._canvas: SceneEditor | None = None
        self._room_editor = SceneEditor(self, self)
        self._visual_epoch: int | None = cast(int, player.epoch) if player.visual_state is True else None
        self._routes.presentation(self._visual_epoch)
        self._surface_error = False
        self._failed_scenes: list[str] = []
        self._missing_windows: list[str] = []
        self._online = False
        self._error = ""
        self._busy = self._undo = self._redo = False
        self._closed = self.frozen = False

    @Slot(str, str, str)
    def start(self, default: str, media: str, camera: str) -> None:
        if self._store is None and not self._closed:
            self.recorder.load()
            self._store = SceneStore(
                self._database,
                self._profile,
                (default, media, camera),
                room_names=(
                    QCoreApplication.translate("RoomPanel", "Participants"),
                    media,
                    QCoreApplication.translate("RoomPanel", "Media with participants"),
                ),
                # The same labels the editor gives these sources when they are added.
                source_names=(
                    QCoreApplication.translate("ScenesPage", "Solin content"),
                    QCoreApplication.translate("ScenesPage", "Part participants"),
                ),
            )
            self._operator.load()
            self.started.emit()
            if self._player.projecting or self._room_output:
                self.ensureLoaded()

    @Slot(bool)
    def _resume(self, enabled: bool) -> None:
        if enabled:
            self.ensureLoaded()

    @Slot()
    def _storage_failed(self) -> None:
        self._error = "storage"
        self.statusChanged.emit()

    @Slot()
    def _rejected(self) -> None:
        self._error = "entry"

        room = self._room
        if room and room.locked:
            if room.phase == "taking":
                room.phase = "preview"
                self._room_editor._routes.presentation(None)
                self._routes.presentation(self._visual_epoch)
            elif room.phase == "returning":
                room.phase = "live"
                self._room_editor._routes.presentation(self._visual_epoch)
            self.roomTakeRejected.emit()
            self.roomChanged.emit()
        self.statusChanged.emit()

    @Property(QObject, constant=True)
    def roomEditor(self) -> SceneEditor:
        return self._room_editor

    @property
    def _active_editor(self) -> SceneEditor:
        return self._room_editor if self._room and self._room.controls_outputs else self

    @property
    def running(self) -> bool:
        return (
            self.tasks.running
            or self._operator.tasks.running
            or self.recorder.tasks.running
            or bool(self.recorder.busy)
        )

    @property
    def _has_consumers(self) -> bool:
        return self._player.projecting or self.needs_idle

    @property
    def needs_idle(self) -> bool:
        return (
            self._canvas is not None
            or bool(self._feeds or self._preview_ids or self._room)
            or self._program_needed
        )

    @property
    def _thumbnail_slots(self) -> int:
        return MAX_FEEDS - sum(not target.startswith(THUMBNAIL_PREFIX) for target in self._feeds)

    @property
    def _room_thumbnails(self) -> int:
        return sum(
            target.startswith(THUMBNAIL_PREFIX) and key.startswith(ROOM_SCENE_PREFIX)
            for target, key in self._feeds.items()
        )

    @property
    def _program_needed(self) -> bool:
        return bool(self.programEnabled or self._room_output or self.routesLocked)

    def set_room_output(self, enabled: bool) -> None:
        """Request Program independently of the persisted virtual camera preference."""
        if self._closed:
            return
        if not enabled and self._room:
            self._room_output = False
            self.clear_room()
            return
        if self._room_output == enabled:
            return
        self._room_output = enabled
        if enabled:
            self.ensureLoaded()
        self.surfaceChanged.emit()
        self._sync(retry=enabled)

    def preview_room(self, slots: tuple[int, ...], *, video_slots: frozenset[int] = frozenset()) -> bool:
        if self._room or not self.accepts_commands:
            return False
        try:
            layout = RoomLayout(ROOM_PREFIX + uuid4().hex, tuple(slots))
        except ValueError:
            return False
        self._room = RoomPreview(layout)
        for slot in layout.slots:
            if slot in video_slots:
                self._room.set_video(slot, True)
        self._sync(retry=True)
        self.surfaceChanged.emit()
        self.roomChanged.emit()
        return True

    def retain_room_slots(self, slots: tuple[int, ...]) -> None:
        room = self._room
        if not room or not room.live:
            return
        layout = RoomLayout(room.layout.id, slots)
        if not layout.can_follow(room.layout):
            raise ValueError("Invalid live room lineup")
        for slot in room.layout.slots:
            if slot not in slots:
                room.set_video(slot, False)
        room.layout = layout
        self._sync()

    def set_slot_ready(self, slot: int, ready: bool) -> None:
        if self._room and self._room.set_video(slot, ready):
            self._sync()

    def take_room(self) -> bool:
        room = self._room
        if not room or not room.ready or not self.accepts_commands or self._gate.pending:
            return False
        room.phase = "taking"
        self._room_editor._routes.presentation(self._visual_epoch, entering=True)
        self._sync(operate=True)
        self.roomChanged.emit()
        self.statusChanged.emit()
        return True

    def return_room(self) -> None:
        """Release slots only after the outgoing composition has finished."""
        if self._room and self._room.phase == "live":
            self._room.phase = "returning"
            self._routes.presentation(self._visual_epoch, entering=True)
            self._sync(operate=True)
            self.roomChanged.emit()
            self.statusChanged.emit()

    def clear_room(self) -> None:
        if not self._room:
            return
        self._release_room()
        self._sync()
        self.roomChanged.emit()
        self.surfaceChanged.emit()
        self.statusChanged.emit()

    def _release_room(self) -> None:
        """End the room's presentation scope even if the player remains paused."""
        if not self._room:
            return
        self._room_editor._routes.presentation(None)
        if self._room.controls_outputs:
            self._routes.presentation(self._visual_epoch, entering=True)
        # Cancelling a private preview must not interrupt an independent app take.
        if self._room.locked and (self._gate.selected.startswith(ROOM_SCENE_PREFIX) or self._gate.pending):
            self._gate.reset()
        self._room = None

    def _room_failure(self, reason: str) -> None:
        self.clear_room()
        self.roomFailed.emit(reason)

    def _room_applied(self, result: dict) -> None:
        room = self._room
        if not room or result.get("roomId") != room.layout.id:
            return
        was_ready, was_live = room.ready, room.live
        room.ready = result.get("roomReady", False)
        if room.locked:
            if not room.ready:
                self._room_failure("composition")
                return
            if self._gate.pending or (self._error == "composition" and self._still_on_air(result)):
                return
            if self._program != self._gate.selected or (
                self.projecting and self._live != self.desiredProjection
            ):
                self._room_failure("delivery")
                return
            if room.phase == "returning":
                if not any(key.startswith(ROOM_SCENE_PREFIX) for key in self._outgoing):
                    self.roomReturned.emit()
                return
            room.phase = "live"
        elif was_ready and not room.ready:
            self._room_failure("composition")
            return
        if was_ready != room.ready or was_live != room.live:
            self.roomChanged.emit()

    def set_previews(self, token: str, scene_ids: tuple[str, ...]) -> None:
        """Request committed scenes independently of local GPU surfaces."""
        if self._closed or token == self._preview_token:
            return
        self._preview_token, self._preview_ids = token, scene_ids
        self.surfaceChanged.emit()
        self._sync(retry=bool(scene_ids))

    @Slot(str)
    def _feed_failed(self, target: str) -> None:
        self.detachFeed(target)
        self.feedFailed.emit(target)

    @Slot(dict)
    def _save_preset(self, args: dict) -> None:
        if self._closed or self.frozen:
            return
        if self._busy or self._error == "conflict":
            self._ptz.conflict()
            return
        self._submit("savePreset", args, capture=True)

    def _update_diagnostics(self, status: dict, snapshot: SceneSnapshot | None = None) -> None:
        """Share renderer health and output state, scope authored references to each editor."""
        for view, usage in (
            (self, snapshot.usage if snapshot else None),
            (self._room_editor, snapshot.room_usage if snapshot else None),
        ):
            updated = camera_diagnostics(view._diagnostics, status, usage)
            if updated != view._diagnostics:
                view._diagnostics = updated
                view.cameraDiagnosticsChanged.emit()

    @Slot(str, str)
    def _program_status(self, state: str, reason: str) -> None:
        self._health, self._reason = state, reason
        # A virtual camera outage cannot cancel a take for the independent room output.
        if (
            self.programEnabled
            and not self._room_output
            and not self.routesLocked
            and state in ("off", "failed", "recovering")
            and self._gate.pending
        ):
            self._gate.cancel()
            self._sync()
        self.statusChanged.emit()

    @Slot()
    def _update_recording(self) -> None:
        self.recorder.available(
            self.programState == "ready" and bool(self._program) and not self._busy and not self.frozen
        )

    @Slot(dict)
    def _save_camera(self, args: dict) -> None:
        editor = (
            self._room_editor
            if args.get("collectionId") == self._room_editor._doc.get("collectionId")
            else self
        )
        if (
            self._busy
            or self.frozen
            or self._closed
            or args.get("collectionId") != editor._doc.get("collectionId")
            or args.get("sceneId") != editor.sceneId
        ):
            self._camera.completed(False)
            return
        editor._submit("saveCamera", args)

    def _submit_edit(
        self,
        editor: SceneEditor,
        action: str,
        args: dict,
        selection: Selection | None,
        *,
        capture: bool,
        retry_output: bool,
    ) -> None:
        store = self._store
        assert store is not None
        # Control metadata cannot change any placement, capture or projection route.
        control_only = action in ("createCollection", "savePreset", "deletePreset", "setEntryActions")
        previous_render = self._render
        self._busy = True
        self._error = ""
        self.statusChanged.emit()

        is_room = editor is self._room_editor

        def run(_) -> SceneSnapshot | str:
            try:
                if action == "load":
                    store.load()
                else:
                    store.execute(action, args, room=is_room)
            except ValueError as error:
                return str(error)
            app, room = store.app_document, store.room_document
            combined = combined_document(app, room)
            render = previous_render if control_only else render_document(combined)
            return SceneSnapshot(
                app,
                room,
                combined | {"cameras": camera_bindings(combined["cameras"])},
                render,
                camera_usage(app),
                camera_usage(room),
                store.can_undo,
                store.can_redo,
                store.room_can_undo,
                store.room_can_redo,
            )

        def done(result: SceneSnapshot | str | None) -> None:
            self._busy = False
            success = isinstance(result, SceneSnapshot)
            if isinstance(result, SceneSnapshot):
                doc = result.room if is_room else result.app
                operate = False
                if selection:
                    editor._routes.commit(selection)
                    operate = (
                        editor is self._active_editor
                        and selection.program_take == editor._routes.resolve(doc, "program")
                    )
                if action == "deleteScene":
                    editor._routes.replace(args["id"], args.get("replacementId", ""))
                refresh = self._accept(result, editor, action, refresh=not control_only)
                if retry_output:
                    self._retry_output()
                elif refresh:
                    self._sync(
                        operate=operate,
                        retry=action == "setRoutes"
                        or (action == "setProgramEnabled" and bool(self.programEnabled)),
                    )
                if action == "deletePreset":
                    self._operator.picture(args["presetId"], None)
                elif capture:
                    camera = _find(doc["cameras"], args["cameraId"])
                    key = args["preset"]["id"] or camera["presets"][-1]["id"]
                    self.capturePreset(camera["id"], key)
            else:
                self._error = result or "storage"
                if self._error == "conflict" and self._gate.pending:
                    self._gate.cancel()
                    if self.programEnabled:
                        self._sync()
                editor.cancelDraft()
            if action == "saveCamera":
                self._camera.completed(success)
                if success:
                    editor.cameraSaved.emit()
            self.statusChanged.emit()
            editor.saved.emit(success or action == "load")

        self.tasks.start(run, done)

    def _accept(self, result: SceneSnapshot, source: SceneEditor, action: str, *, refresh: bool) -> bool:
        """Publish both snapshots together and report whether the composition needs a refresh."""
        disabling = self.programEnabled and not result.app["programEnabled"]
        if self._doc.get("collectionId") != result.app["collectionId"]:
            self._preview_token, self._preview_ids = "", ()
        self._controls = result.controls
        self._render = result.render
        self._undo, self._redo = result.undo, result.redo
        self._room_editor._undo, self._room_editor._redo = result.room_undo, result.room_redo
        changed = []
        for view, snapshot in ((self, result.app), (self._room_editor, result.room)):
            if view is source or action == "load" or view._doc.get("cameras") != snapshot["cameras"]:
                changed.append(view)
                view._select_document(action if view is source else "", snapshot, refresh)
            else:
                view._doc = snapshot
        self._update_diagnostics({}, result)
        inputs_changed = self._update_ptz()
        if (inputs_changed or disabling) and self._gate.pending:
            self._gate.cancel()
            self._rejected()
            refresh = True
        for view in changed:
            view.documentChanged.emit()
            view.selectionChanged.emit()
        if refresh:
            self.surfaceChanged.emit()
        return refresh

    def _update_ptz(self) -> bool:
        active = [key for key in (self._live, self._program, *self._outgoing) if key]
        return self._ptz_service.update(self._controls, active)

    @Slot()
    def _media_changed(self) -> None:
        state = self._player.visual_state
        if state is None:
            return
        self._visual_epoch = cast(int, self._player.epoch) if state else None
        if self._active_editor._routes.presentation(self._visual_epoch):
            self._sync(operate=self._program_needed)
            self.statusChanged.emit()

    @Slot()
    def _device_change(self) -> None:
        if not self._closed:
            self._camera.invalidate()
            if self._submitted:
                self._channel.reconcile()

    @Slot()
    def _renderer_changed(self) -> None:
        if self._closed:
            return
        state = self._player.engine.surfaces.state
        if state == "failed":
            self._submitted = False
        elif state == "starting" and self._error == "offline":
            self._error = ""
            self.statusChanged.emit()
        elif state == "ready" and not self._submitted and self._has_consumers:
            # A different consumer may have restarted the renderer. Rebuild only
            # current demand, even if the first composition was never acknowledged.
            self._sync()

    @Slot()
    def _sync(self, *, operate: bool = False, retry: bool = False) -> None:
        if self._closed:
            return
        # Retiring a surface or cancelling an edit must not relaunch a failed process.
        if self._player.engine.surfaces.state == "failed" and not (retry or self._submitted):
            return
        if not self._doc:
            if self._player.projecting:
                self.ensureLoaded()
            return
        enabled = self._program_needed

        editor = self._active_editor
        target = editor.renderId(editor._routes.resolve(editor._doc, "program"))
        if self._error == "entry" and target != self._gate.target:
            self._error = ""
        self._gate.request(
            target,
            self._program if enabled and self._program else self._gate.selected,
            self._controls["scenes"],
            operate=operate and not self.frozen,
            retry=operate and not self._gate.pending,
            prepare=enabled,
        )
        active = self._has_consumers
        if not active and not self._submitted:
            return
        self._submitted = active
        if active and (self._canvas or self._doc["cameras"]):
            self._devices.start()
        program = self._gate.selected if enabled else ""
        projection = self._routes.resolve(self._doc, "projection")
        if program.startswith(ROOM_SCENE_PREFIX):
            projection = program
        elif self._room and self._room.phase == "taking" and self._gate.pending:
            projection = self._live or projection
        live_id = projection if self.projecting else ""
        room = self._room
        canvas = self._canvas
        feeds = self._feeds.copy()
        if self._preview_ids:
            available = {scene["id"] for scene in self._doc["scenes"]}
            feeds.update({PREVIEW_PREFIX + key: key for key in self._preview_ids if key in available})
        self._channel.configure(
            document=self._render,
            profileId=self._profile,
            automaticModes=self._camera.automatic_modes(),
            liveId=live_id,
            visualRoute=None
            if self.routesLocked
            else self._routes.visual_route(self._doc, "projection", live_id),
            programId=program,
            virtualCamera=bool(self.programEnabled),
            roomOutput=self._room_output,
            roomId=room.layout.id if room else "",
            roomSlots=room.layout.slots if room else (),
            roomVideoSlots=room.video_slots if room else (),
            roomVideoGenerations={str(k): v for k, v in room.video_generations.items()} if room else {},
            programVisual=None
            if self.routesLocked
            else self._routes.visual_route(self._doc, "program", program),
            prepareId=self._gate.pending if enabled else "",
            feeds=feeds,
            imageDrafts=self._image_drafts.copy(),
            previewToken=self._preview_token,
            sceneId=canvas.renderId(cast(str, canvas.sceneId)) if canvas else "",
            layerId=canvas.renderId(canvas._full) if canvas else "",
        )

    def _still_on_air(self, result: dict) -> bool:
        """Only a confirmed rollback in the same authorized session is recoverable."""
        room = self._room
        return bool(
            room
            and room.phase == "live"
            and room.ready
            and result.get("roomReady")
            and result.get("roomId") == room.layout.id
            and self._program.startswith(ROOM_SCENE_PREFIX)
            and result.get("programId") == self._program
            and (not self.projecting or result.get("liveId") == self._program)
        )

    @Slot(dict)
    def _applied(self, result: dict) -> None:
        if result.get("error"):
            if self._program_needed:
                self._gate.cancel()
            self._error = "composition"
            if self._room:
                if not self._still_on_air(result):
                    self._room_failure("composition")
            elif any(key.startswith(ROOM_SCENE_PREFIX) for key in (self._live, self._program)):
                self._live = result.get("liveId", "")
                self._program = result.get("programId", "")
                self._outgoing = result.get("outgoingIds", [])
                self._update_ptz()
                self.roomFailed.emit("restore")
        else:
            self._online = True
            if "imageAdjustmentsAvailable" in result:
                self._image_available = result["imageAdjustmentsAvailable"]
            if "liveId" in result:
                self._live = result["liveId"]
            if "programId" in result:
                self._program = result["programId"]
                self._outgoing = result.get("outgoingIds", [])
                self._update_ptz()
                self._gate.prepared(result.get("preparedId", ""))
            if "sizes" in result:
                self._sizes = result["sizes"]
            if "failedSceneIds" in result:
                self._failed_scenes = result["failedSceneIds"]
            if "missingWindowLayerIds" in result:
                self._missing_windows = result["missingWindowLayerIds"]
            self._update_diagnostics(result)
            self._room_applied(result)
            if result.get("errors") and self._error in ("", "offline", "composition", "camera"):
                self._error = "camera"
            elif (
                self._error == "offline"
                or (self._error == "composition" and self._program == self._gate.selected)
                or (self._error == "camera" and "errors" in result)
            ):
                self._error = ""
        self.statusChanged.emit()

    @Slot()
    def _offline(self) -> None:
        self._failed_scenes = []
        self._missing_windows = []
        self._update_diagnostics(dict(errors={}, projectionCameras=[], programCameras=[]))
        self._live = ""
        self._program = ""
        if self.routesLocked:
            self._gate.reset()
        elif self._program_needed:
            # Cancel preparation and motion, but keep the authorized scene on
            # hold. The persisted route may still require an explicit take.
            self._gate.cancel()
        if self._room or self._room_output:
            self._release_room()
            self._room_output = False
            self.roomChanged.emit()
            self.surfaceChanged.emit()
            self.roomFailed.emit("offline")
        self._outgoing = []
        self._update_ptz()
        self._health, self._reason = "failed", "offline"
        self._online = False
        self._error = "offline"
        self.statusChanged.emit()

    @Slot()
    def _retry(self) -> None:
        if self._closed or self._busy:
            return
        if self._error == "entry":
            self._error = ""
            self._sync(operate=True, retry=True)
            self.statusChanged.emit()
        elif self._error == "camera":
            self._channel.reconcile()
        elif not self._operator.ready:
            self._operator.load()
        elif self._store and (not self._doc or self._error == "conflict"):
            self._submit("load", {}, retry_output=True)
        else:
            self._retry_output()

    def _retry_output(self) -> None:
        if self._player.engine.surfaces.state == "failed" and not self._has_consumers:
            # The last receiver may have disconnected before the supervisor saw
            # the exit. Only a still-visible surface can recreate that demand.
            self._player.engine.surfaces.retryRequested.emit()
        else:
            self._sync(retry=True)

    @Slot(str)
    def _lost(self, _: str) -> None:
        self._canvas = None
        self._surface_error = True
        self.surfaceChanged.emit()
        self._sync()

    def freeze(self, frozen: bool) -> None:
        self.frozen = frozen
        self.statusChanged.emit()
        self._ptz_service.freeze(frozen)
        if frozen:
            self._gate.cancel()
            self._onvif.reset()
            self._windows.clear()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._room = None
        self._room_output = False
        self.recorder.close()
        self._onvif.close()
        self._gate.cancel()
        self._ptz_service.close()
        self._windows.clear()
        self._channel.close()
        self._devices.close()
        self._camera.close()

    def shutdown(self) -> None:
        self.close()
        # Retiring the session queues a final stop on the worker pool.
        self.tasks.shutdown(cancel_pending=False)
        self._operator.tasks.shutdown(cancel_pending=False)
        self.recorder.tasks.shutdown(cancel_pending=False)
        self._camera.shutdown()
