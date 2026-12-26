"""Profile-owned camera control for manual input and prepared program takes."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future
from typing import TYPE_CHECKING
from uuid import uuid4

from PySide6.QtCore import Property, QObject, Qt, Signal, Slot

from solin.core.cameras.ptz import binding_from_record, create_executor, preset_from_record
from solin.core.cameras.ptz.engine import PtzControlResult, PtzRecallResult, PtzRecallStatus
from solin.core.tasks import Tasks

from .commands import find
from .composition import ptz_cameras
from .ptz_take import ProgramTake
from .validation import MAX_PRESETS, name, require, text

if TYPE_CHECKING:
    from solin.core.cameras.ptz.engine import PtzExecutor

type _Request = Future[PtzControlResult] | Future[PtzRecallResult]

_ERRORS = {
    PtzRecallStatus.CANCELLED: "ptz_cancelled",
    PtzRecallStatus.BUSY: "ptz_busy",
    PtzRecallStatus.TIMED_OUT: "ptz_timeout",
}
# Transport text may contain user information. Only expose actionable, known codes.
_PUBLIC_FAILURES = frozenset(
    {
        "ptz_authentication_failed",
        "ptz_authorization_failed",
        "ptz_credentials_not_found",
        "ptz_credentials_unavailable",
        "ptz_tls_failed",
        "ptz_tls_verification_failed",
        "ptz_network_unavailable",
        "ptz_visca_network_unavailable",
        "ptz_visca_host_not_found",
        "ptz_serial_unavailable",
        "ptz_serial_runtime_unavailable",
        "ptz_onvif_preset_token_missing",
        "ptz_preset_token_missing",
        "ptz_move_status_unavailable",
        "ptz_move_status_invalid",
    }
)


def _free_slot(camera: dict) -> str:
    """VISCA uses numbered slots first, with zero as a last resort."""
    if not camera or camera["ptz"]["protocol"] == "onvif":
        return ""
    used = {int(p["remoteToken"]) for p in camera.get("presets", [])}
    return next((str(i) for i in (*range(1, 128), 0) if i not in used), "")


def entry_cameras(document: dict, scene: dict) -> list[dict]:
    """Only reachable cameras accept assignments. Keep detached actions removable."""
    if not scene:
        return []
    reachable = {c["id"] for c in ptz_cameras(document["scenes"], document["cameras"], scene["layers"])}
    assigned = {a["presetId"] for a in scene.get("entryActions", [])}
    choices = []
    for camera in document["cameras"]:
        detached = camera["id"] not in reachable
        presets = [
            {"id": p["id"], "name": p["name"]}
            for p in camera.get("presets", [])
            if not detached or p["id"] in assigned
        ]
        if presets:
            choices.append(dict(id=camera["id"], name=camera["name"], presets=presets, detached=detached))
    return choices


class PtzCoordinator(QObject):
    """Own the executor, program take and on-air permissions for a profile."""

    stored = Signal(dict)

    def __init__(self, profile: str, tasks: Tasks, parent: QObject):
        super().__init__(parent)
        self._profile = profile
        self._tasks = tasks
        self.executor: PtzExecutor | None = None
        self.loading = self.frozen = self._closed = False
        self.document: dict = {}
        self.live: dict[str, dict] = {}
        self.unlocked: set[str] = set()
        self.speeds: dict[str, int] = {}
        self.presets_full = False
        self._views: set[PtzControls] = set()
        self._take: ProgramTake | None = None

    @Slot(QObject, result=QObject)
    def create(self, parent: QObject) -> PtzControls:
        view = PtzControls(self, parent)
        self._views.add(view)
        parent.destroyed.connect(view.close)
        return view

    def update(self, document: dict, live_ids: list[str]) -> bool:
        """Return whether the scene or camera inputs invalidated a pending take."""
        if self._closed:
            return False
        changed = any(
            self.document.get(key) != document.get(key) for key in ("collectionId", "scenes", "cameras")
        )
        was_full = self.presets_full
        if changed:
            self.cancel_take()
            self.presets_full = (
                sum(len(c.get("presets", [])) for c in document.get("cameras", [])) >= MAX_PRESETS
            )
        self.document = document
        layers = [dict(kind="scene", sourceId=key) for key in live_ids]
        cameras = ptz_cameras(document.get("scenes", []), document.get("cameras", []), layers)
        live = {camera["id"]: camera["ptz"] for camera in cameras}
        self.unlocked.intersection_update(key for key in live if live[key] == self.live.get(key))
        self.live = live
        for view in tuple(self._views):
            view.refresh(changed)
            if self.presets_full != was_full:
                view.stateChanged.emit()
        return changed

    def ensure_executor(self) -> None:
        if not self.executor and not self.loading and not self._closed:
            self.loading = True
            self._tasks.start(lambda _: create_executor(self._profile), self._ready)

    def _ready(self, executor: PtzExecutor | None) -> None:
        self.loading = False
        if self._closed:
            if executor:
                self._tasks.start(lambda _: executor.close(), lambda _: None)
            return
        self.executor = executor
        if self._take:
            self._take.start(executor)
        for view in tuple(self._views):
            view.ready()

    def occupied(self, view: PtzControls) -> bool:
        key = view.camera_id
        if self._take and key in self._take.targets:
            return True
        return any(other is not view and other.camera_id == key and other.active for other in self._views)

    def notify(self, key: str) -> None:
        for view in tuple(self._views):
            if view.camera_id == key:
                view.stateChanged.emit()

    def set_speed(self, key: str, speed: int) -> None:
        self.speeds[key] = speed
        for view in tuple(self._views):
            if view.camera_id == key:
                view.speedChanged.emit()

    def take(self, scene_id: str, done: Callable[[bool], None]) -> None:
        """Recall entry actions for a prepared Program or an explicit off-air take."""
        self.cancel_take()
        scene = next((s for s in self.document.get("scenes", []) if s["id"] == scene_id), None)
        if not scene or self.frozen or self._closed:
            done(False)
            return
        if not scene.get("entryActions"):
            done(True)
            return

        def finish(allowed: bool) -> None:
            if self._take is batch:
                self.cancel_take()
                done(allowed)

        self._take = batch = ProgramTake(self.document, scene, finish, self)
        for key in batch.targets:
            for view in tuple(self._views):
                if view.camera_id == key:
                    view.interrupt()
            self.notify(key)
        if batch.targets:
            self.ensure_executor()
        if self._take is batch and (not self.loading or not batch.targets):
            batch.start(self.executor)

    def cancel_take(self) -> None:
        batch, self._take = self._take, None
        if batch:
            batch.cancel()
            for key in batch.targets:
                self.notify(key)

    def freeze(self, frozen: bool) -> None:
        if self._closed:
            return
        self.frozen = frozen
        if frozen:
            self.cancel_take()
            self.unlocked.clear()
        for view in tuple(self._views):
            if frozen:
                view.interrupt()
            view.changed.emit()
            view.stateChanged.emit()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = self.frozen = True
        self.cancel_take()
        for view in tuple(self._views):
            view.close()
        if executor := self.executor:
            self._tasks.start(lambda _: executor.close(), lambda _: None)


class PtzControls(QObject):
    """One selection per editor, dock or detached scene window."""

    changed = Signal()
    stateChanged = Signal()
    speedChanged = Signal()
    _completed = Signal(object)

    def __init__(self, service: PtzCoordinator, parent: QObject):
        super().__init__(parent)
        self.service = service
        self._closed = self._live = False
        self._confirmation: dict = {}
        self._scene: str | None = None
        self._layer: dict = {}
        self._scope = ""
        self._cameras: list[dict] = []
        self._camera: dict = {}
        self._current: _Request | None = None
        self._draft: dict | None = None
        self._moving = self._busy = False
        self._error = ""
        # Synchronously completed futures must follow the same ordering as worker results.
        self._completed.connect(self._finish, Qt.ConnectionType.QueuedConnection)

    @property
    def camera_id(self) -> str:
        return self._camera.get("id", "")

    @property
    def active(self) -> bool:
        return self._moving or self._busy

    @Property(bool, notify=stateChanged)
    def live(self) -> bool:
        return self._live

    @Property(bool, notify=stateChanged)
    def unlocked(self) -> bool:
        return self.camera_id in self.service.unlocked

    @Property(dict, notify=stateChanged)
    def confirmation(self) -> dict:
        return self._confirmation

    @Slot(bool)
    def confirm(self, accepted: bool) -> None:
        pending, self._confirmation = self._confirmation, {}
        if accepted and pending and self._live and self.available and not self.busy:
            if preset_id := pending.get("id"):
                self._recall(preset_id, confirmed=True)
            else:
                # The initial press may already have been released while the dialog was open.
                self.service.unlocked.add(self.camera_id)
                self.service.notify(self.camera_id)
        self.stateChanged.emit()

    @Property(list, notify=changed)
    def cameras(self) -> list[dict]:
        return self._cameras

    @Property(dict, notify=changed)
    def camera(self) -> dict:
        return self._camera

    @Property(int, notify=speedChanged)
    def speed(self) -> int:
        return self.service.speeds.get(self.camera_id, 50)

    @Slot(int)
    def setSpeed(self, value: int) -> None:
        if self.available and 5 <= value <= 100 and value % 5 == 0 and value != self.speed:
            self.service.set_speed(self.camera_id, value)

    @Property(bool, notify=changed)
    def available(self) -> bool:
        return bool(self._camera) and not self._closed and not self.service.frozen

    @Property(bool, notify=stateChanged)
    def busy(self) -> bool:
        return self.service.loading or self._busy or self.service.occupied(self)

    @Property(bool, notify=stateChanged)
    def moving(self) -> bool:
        return self._moving

    @Property(str, notify=stateChanged)
    def error(self) -> str:
        return self._error

    def conflict(self) -> None:
        self._error = "ptz_conflict"
        self.stateChanged.emit()

    @Slot()
    def dismissError(self) -> None:
        self._error = ""
        self.stateChanged.emit()

    def bind(self, document: dict, layer: dict) -> None:
        self._layer = layer
        self._bind(document, layer.get("id", ""), [layer] if layer else [])

    @Slot(str)
    def bindScene(self, scene_id: str) -> None:
        self._scene = scene_id
        self._bind(self.service.document, scene_id, [dict(kind="scene", sourceId=scene_id)])

    def refresh(self, changed: bool) -> None:
        if changed:
            if self._scene is not None:
                self.bindScene(self._scene)
            else:
                self.bind(self.service.document, self._layer)
        live = self.camera_id in self.service.live
        if live != self._live:
            self._live = live
            self._confirmation = {}
            if live and self._moving:
                self.interrupt()
            self.stateChanged.emit()

    def _bind(self, document: dict, scope: str, layers: list[dict]) -> None:
        cameras = ptz_cameras(document.get("scenes", []), document.get("cameras", []), layers)
        if self._scope == scope and self._cameras == cameras:
            return
        previous = self.camera_id if self._scope == scope else ""
        self._scope, self._cameras = scope, cameras
        selected = next((c for c in cameras if c["id"] == previous), None)
        self._select(selected or (cameras[0] if cameras else {}))

    @Property(list, notify=stateChanged)
    def availableCommands(self) -> list[str]:
        return self._commands()

    def _commands(self) -> list[str]:
        if self._moving:
            return ["ptz.stop"]
        if not self.available or self.busy or self._confirmation:
            return []
        commands = ["ptz.previousCamera", "ptz.nextCamera"] if len(self._cameras) > 1 else []
        if self.service.executor:
            count = min(9, len(self._camera.get("presets", [])))
            commands.extend(f"ptz.preset.{n}" for n in range(1, count + 1))
        return commands

    @Slot(str, result=bool)
    def execute(self, key: str) -> bool:
        """Resolve commands against this client's selection, never another window's."""
        if key not in self._commands():
            return False
        if key == "ptz.stop":
            self.stop()
        elif key.startswith("ptz.preset."):
            self.recall(self._camera["presets"][int(key.removeprefix("ptz.preset.")) - 1]["id"])
        else:
            step = 1 if key == "ptz.nextCamera" else -1
            index = (self._cameras.index(self._camera) + step) % len(self._cameras)
            self.selectCamera(self._cameras[index]["id"])
        return True

    @Slot(str)
    def selectCamera(self, key: str) -> None:
        if self.available and key != self.camera_id:
            camera = next((c for c in self._cameras if c["id"] == key), None)
            if camera:
                self._select(camera)

    def _select(self, camera: dict) -> None:
        self.interrupt()
        previous_speed = self.speed
        self._camera = camera
        if self.speed != previous_speed:
            self.speedChanged.emit()
        self._live = self.camera_id in self.service.live
        self._error = ""
        if camera:
            self.service.ensure_executor()
        self.changed.emit()
        self.stateChanged.emit()

    def ready(self) -> None:
        if self._camera and not self.service.executor:
            self._error = "ptz_failed"
        self.stateChanged.emit()

    def _watch(self, future: _Request, *, error: str = "") -> None:
        self._current = future
        future.add_done_callback(self._deliver)
        self._error = error
        self.service.notify(self.camera_id)

    def _deliver(self, future: _Request) -> None:
        if not self._closed:
            self._completed.emit(future)

    @Slot(float, float, float)
    def move(self, pan: float, tilt: float, zoom: float) -> None:
        if not self.available or self.busy or not self.service.executor:
            return
        if not (pan or tilt or zoom):
            self.stop()
            return
        if self._live and not self.unlocked:
            self._confirmation = {"motion": True}
            self.stateChanged.emit()
            return
        try:
            request = self.service.executor.move(
                camera_source_id=self._camera["id"],
                binding=binding_from_record(self._camera["ptz"]),
                pan=pan,
                tilt=tilt,
                zoom=zoom,
            )
        except (ValueError, RuntimeError, TypeError):
            self._stop("ptz_invalid")
            return
        self._moving = True
        self._watch(request)

    @Slot()
    def stop(self) -> None:
        self._stop("")

    def _stop(self, error: str) -> None:
        # A missing acknowledgement leaves the physical state unknown. An
        # explicit stop can always be retried on the selected camera.
        if not self.service.executor or not self._moving and (not self.available or self.busy):
            return
        self._moving = False
        try:
            self._watch(
                self.service.executor.stop(
                    camera_source_id=self._camera["id"],
                    binding=binding_from_record(self._camera["ptz"]),
                ),
                error=error,
            )
        except (ValueError, RuntimeError, TypeError):
            self._error = "ptz_failed"
            self.service.notify(self.camera_id)

    @Slot(str)
    def recall(self, preset_id: str) -> None:
        self._recall(preset_id, confirmed=False)

    def _recall(self, preset_id: str, *, confirmed: bool) -> None:
        if not self.available or self.busy or self._moving or not self.service.executor:
            return
        camera_id = self._camera["id"]
        try:
            preset = find(self._camera.get("presets", []), preset_id)
            if self._live and not confirmed:
                self._confirmation = {"id": preset_id, "name": preset["name"]}
                self.stateChanged.emit()
                return
            request = self.service.executor.recall(
                camera_source_id=camera_id,
                binding=binding_from_record(self._camera["ptz"]),
                preset=preset_from_record(camera_id, preset),
                timeout_ms=4000,
            )
        except (ValueError, TypeError, RuntimeError):
            self._error = "ptz_invalid"
            self.service.notify(self.camera_id)
            return
        self._busy = True
        self._watch(request)

    @Property(bool, notify=stateChanged)
    def presetsFull(self) -> bool:
        return self.service.presets_full

    @Property(str, notify=changed)
    def freeSlot(self) -> str:
        return _free_slot(self._camera)

    @Slot(str)
    def storeCurrent(self, pattern: str) -> None:
        """Allocate a camera-local name using the current interface language."""
        if "%1" not in pattern:
            return
        names = {p["name"] for p in self._camera.get("presets", [])}
        number = len(names) + 1
        while (label := pattern.replace("%1", str(number))) in names:
            number += 1
        self.store(label, _free_slot(self._camera), "")

    @Slot(str, str, str)
    def store(self, label: str, token: str, preset_id: str) -> None:
        """Commit the local reference only after a camera acknowledges storage."""
        if not self.available or self.busy or self._moving or not self.service.executor:
            return
        camera_id = self._camera["id"]
        try:
            binding = binding_from_record(self._camera["ptz"])
            label, token = name(label), text(token, 512).strip()
            if preset_id:
                find(self._camera.get("presets", []), preset_id)
            else:
                require(not self.service.presets_full)
            draft = dict(id=preset_id or uuid4().hex, name=label, remoteToken=token, position=None)
            if binding.protocol == "onvif" and not token:
                request = self.service.executor.create_preset(
                    camera_source_id=camera_id, binding=binding, name=label
                )
            else:
                if binding.protocol != "onvif":
                    require(token.isascii() and token.isdecimal() and len(token) <= 3 and int(token) <= 127)
                    draft["remoteToken"] = str(int(token))
                request = self.service.executor.store_preset(
                    camera_source_id=camera_id,
                    binding=binding,
                    preset=preset_from_record(camera_id, draft),
                )
        except (ValueError, TypeError, RuntimeError):
            self._error = "ptz_invalid"
            self.service.notify(self.camera_id)
            return
        draft["id"] = preset_id
        self._draft = draft
        self._busy = True
        self._watch(request)

    @Slot(object)
    def _finish(self, future: _Request) -> None:
        if self._closed or future is not self._current:
            return
        self._current = None
        self._busy = False
        draft, self._draft = self._draft, None
        try:
            result = future.result()
        except Exception:  # noqa: BLE001 - transport exceptions can include sensitive endpoints.
            self._error = "ptz_failed"
        else:
            # A successful protective stop must not erase the movement failure.
            if not result.succeeded:
                code = result.error_code
                if (
                    result.status is PtzRecallStatus.FAILED
                    and isinstance(code, str)
                    and code in _PUBLIC_FAILURES
                ):
                    self._error = code
                else:
                    self._error = _ERRORS.get(result.status, "ptz_failed")
            if result.succeeded and draft is not None and isinstance(result, PtzControlResult):
                draft["remoteToken"] = result.preset_token or draft["remoteToken"]
                if draft["remoteToken"]:
                    self.service.stored.emit(dict(cameraId=self._camera["id"], preset=draft))
                else:
                    self._error = "ptz_failed"
        if self._moving and self._error:
            self._stop(self._error)
            return
        self.service.notify(self.camera_id)

    def interrupt(self) -> None:
        self._confirmation = {}
        if self._busy and self._current and self.service.executor:
            self.service.executor.cancel(self._current)
        if self._moving:
            self.stop()
        self._current = self._draft = None
        self._busy = False
        self.service.notify(self.camera_id)

    @Slot()
    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.service._views.discard(self)
        self.interrupt()
