"""Camera drafts, on-demand discovery and the credential handoff to scene storage."""

import sys
from concurrent.futures import CancelledError, ThreadPoolExecutor
from threading import Event
from urllib.parse import unquote, urlsplit
from uuid import uuid4

from PySide6.QtCore import (
    Property,
    QCameraPermission,
    QCoreApplication,
    QObject,
    QPermission,
    Qt,
    Signal,
    Slot,
)

from solin.core.cameras import vault
from solin.core.cameras.discovery import discover
from solin.core.cameras.identity import device_key
from solin.core.cameras.modes import automatic
from solin.core.cameras.ptz.engine import PtzCredentials
from solin.core.tasks import Tasks

from .capture import CaptureModes
from .validation import camera_references, name, require, text, validate_binding_change, validate_catalog

type _Logins = dict[str, tuple[str, str]]

type _Inventory = tuple[list[dict], dict[str, dict]]


def _discover(stop: Event) -> _Inventory | None:
    try:
        devices = discover(cancel=stop)
        selected = {}
        for device in devices:
            if stop.is_set():
                return None
            if mode := automatic(device["modes"]):
                selected[device_key(device["id"])] = mode
        return devices, selected
    except (CancelledError, TimeoutError, RuntimeError):
        return None


def _address(uri: str, username: str, password: str) -> tuple[str, str, str]:
    parsed = urlsplit(text(uri, 4096).strip())
    if parsed.username is not None:
        require(not username and not password and bool(parsed.username))
        username = unquote(parsed.username, errors="strict")
        password = unquote(parsed.password or "", errors="strict")
        parsed = parsed._replace(netloc=parsed.netloc.rsplit("@", 1)[1])
    require(not password or bool(username))
    return parsed.geturl(), username, password


def _stream_key(uri: str) -> tuple:
    parsed = urlsplit(uri)
    port = parsed.port or (554 if parsed.scheme == "rtsp" else None)
    return parsed.scheme, parsed.hostname, port, parsed.path, parsed.query


def _label(value: str, suffix: str = "") -> str:
    # Qt's text limit counts UTF-16 units. Leave room for the suffix even with non-BMP names.
    room = 120 - len(suffix)
    prefix = value.strip().encode("utf-16-le")[: 2 * room].decode("utf-16-le", errors="ignore")
    return prefix.rstrip() + suffix


def _new_login(logins: _Logins, username: str, password: str) -> str:
    reference = uuid4().hex
    logins[reference] = username, password
    return reference


def _prepare_ptz(camera: dict, existing: dict, draft: dict, logins: _Logins) -> None:
    previous = existing.get("ptz", {})
    binding = draft.get("ptz", previous)
    validate_binding_change(existing, binding)
    username = draft.get("ptzUsername", "")
    password = draft.get("ptzPassword", "")
    clear = draft.get("ptzClearCredentials", False)
    reuse = draft.get("ptzUseStreamCredentials", False)
    require(isinstance(username, str) and isinstance(password, str))
    require(isinstance(clear, bool) and isinstance(reuse, bool))
    supplied = bool(username or password)
    require(sum((supplied, clear, reuse)) <= 1)

    if binding.get("protocol") == "onvif":
        # The draft cannot select arbitrary vault entries.
        reference = previous.get("credentialRef", "")
        require(binding.get("credentialRef", "") in ("", reference))
        if supplied:
            PtzCredentials(username, password)
            reference = _new_login(logins, username, password)
        elif reuse:
            reference = camera["credentialRef"]
            require(bool(reference), "login")
            if reference in logins:
                PtzCredentials(*logins[reference])
        elif clear:
            reference = ""
        elif reference:
            require(binding["endpoint"] == previous["endpoint"], "login")
        binding = binding | {"credentialRef": reference}
    else:
        require(not (supplied or clear or reuse))
    if binding or "ptz" in existing or "ptz" in draft:
        camera["ptz"] = binding
    if "presets" in existing:
        camera["presets"] = existing["presets"]


class CameraSettings(QObject):
    saved = Signal(dict)
    inventoryChanged = Signal()
    stateChanged = Signal()
    _stored = Signal(bool)

    def __init__(self, profile_id: str, tasks: Tasks, parent: QObject):
        super().__init__(parent)
        self._profile = profile_id
        self._tasks = tasks
        self._scan: Event | None = None
        self._watching = False
        self._fresh = False
        self._failed = False
        self._devices: list[dict] = []
        self._automatic: dict[str, dict] = {}
        self._device = ""
        self._capture = CaptureModes(tasks, self)
        self._catalog: dict = {}
        self._layer_names: set[str] = set()
        self._scene = ""
        self._editing: dict = {}
        self._adding = False
        self._closed = False
        self._error = ""
        self._pending: dict | None = None
        self._submitted = False
        self._new: set[str] = set()
        self._old: set[str] = set()
        # Rollback must run after a pending write, even when session Tasks are cancelled.
        self._vault = ThreadPoolExecutor(max_workers=1, thread_name_prefix="camera-vault")
        self._stored.connect(self._written)
        self.inventoryChanged.connect(self._bind_capture)

    @Property(bool, notify=stateChanged)
    def saving(self) -> bool:
        return self._pending is not None

    @Property(str, notify=stateChanged)
    def error(self) -> str:
        return self._error

    @Property(bool, notify=inventoryChanged)
    def scanning(self) -> bool:
        return self._scan is not None

    @Property(bool, notify=inventoryChanged)
    def failed(self) -> bool:
        return self._failed

    @Property(list, notify=inventoryChanged)
    def devices(self) -> list[str]:
        return [d["name"] for d in self._devices]

    def automatic_modes(self) -> dict[str, dict]:
        """Return a detached capture hint for each eligible device in the current inventory."""
        if not self._fresh or self._closed:
            return {}
        return {key: mode.copy() for key, mode in self._automatic.items()}

    def _device_index(self) -> int:
        return next((i for i, d in enumerate(self._devices) if device_key(d["id"]) == self._device), -1)

    deviceIndex = Property(int, _device_index, notify=inventoryChanged)

    def _local_camera(self) -> dict:
        index = self._device_index()
        if index < 0:
            return {}
        for camera in self._catalog.get("cameras", []):
            if camera["kind"] == "local" and device_key(camera["deviceId"]) == self._device:
                return {"id": camera["id"], "name": camera["name"]}
        try:
            friendly = name(_label(self._devices[index]["name"]))
        except ValueError:
            friendly = ""
        return {"id": "", "name": friendly}

    localCamera = Property(dict, _local_camera, notify=inventoryChanged)

    @Slot(str, result=str)
    def savedStreamId(self, uri: str) -> str:
        # A single ONVIF host can serve different cameras or stream profiles.
        try:
            key = _stream_key(uri)
        except ValueError:
            return ""
        matches = [
            camera["id"]
            for camera in self._catalog.get("cameras", [])
            if camera["kind"] == "rtsp" and _stream_key(camera["uri"]) == key
        ]
        return matches[0] if len(matches) == 1 else ""

    @Slot(str, result=bool)
    def nameInUse(self, label: str) -> bool:
        return label.strip().casefold() in self._layer_names

    @Slot(str, result=str)
    def suggestName(self, label: str) -> str:
        candidate = _label(label)
        number = 2
        while self.nameInUse(candidate):
            candidate = _label(label, f" ({number})")
            number += 1
        return candidate

    @Property(QObject, constant=True)
    def capture(self) -> CaptureModes:
        return self._capture

    def _bind_capture(self) -> None:
        index = self._device_index()
        active = self._watching and self._fresh and index >= 0 and not self._scan
        saved = None
        if (
            self._editing.get("kind") == "local"
            and device_key(self._editing["deviceId"]) == self._device
            and (not self._fresh or index < 0)
            and not self._scan
        ):
            saved = self._editing["mode"]
        self._capture.bind(self._devices[index] if active else {}, saved=saved)

    @Slot(int)
    def chooseDevice(self, index: int) -> None:
        if 0 <= index < len(self._devices):
            device = device_key(self._devices[index]["id"])
            if self._device != device:
                self._device = device
                self._capture.selected = {}
                self.inventoryChanged.emit()

    @Slot()
    def invalidate(self) -> None:
        self._fresh = False
        if self._watching and not self._closed:
            self._refresh()

    def _refresh(self) -> None:
        if self._scan:
            self._scan.set()
        self._failed = False
        self._scan = self._tasks.start(_discover, self._discovered)
        self.inventoryChanged.emit()

    def _discovered(self, inventory: _Inventory | None) -> None:
        self._scan = None
        self._fresh = inventory is not None
        self._failed = not self._fresh
        if inventory is not None:
            self._devices, self._automatic = inventory
            if self._devices and not self._device:
                self._device = device_key(self._devices[0]["id"])
        self.inventoryChanged.emit()

    @Slot(bool)
    def watch(self, active: bool) -> None:
        self._watching = active and not self._closed
        if not self._watching and self._scan:
            self._scan.set()
            self._scan = None
            self.inventoryChanged.emit()
        elif self._watching and not self._fresh and not self._scan:
            self._refresh()
        else:
            self._bind_capture()

    @Slot("QVariantMap", str, str, bool, result=bool)
    def begin(self, catalog: dict, scene_id: str, camera_id: str, adding: bool) -> bool:
        if self._closed or self.saving:
            return False
        camera = next((c for c in catalog["cameras"] if c["id"] == camera_id), {})
        if not camera and (camera_id or not adding):
            return False
        self._catalog = catalog
        self._layer_names = {label.strip().casefold() for label in catalog.get("layerNames", [])}
        self._scene = scene_id
        self._adding = adding
        self._editing = {} if adding else camera
        self._device = device_key(camera.get("deviceId", ""))
        self._capture.selected = camera.get("mode", {})
        if not self._device and self._devices:
            self._device = device_key(self._devices[0]["id"])
        self._error = ""
        self.stateChanged.emit()
        self.inventoryChanged.emit()
        return True

    @Slot()
    def abandon(self) -> None:
        # An unrelated commit can invalidate the draft during a permission or keyring prompt.
        self._catalog = {}

    @Slot("QVariantMap", str, str)
    def save(self, draft: dict, username: str, password: str) -> None:
        if self._closed or self.saving or not self._catalog:
            return
        self._error = ""
        cameras = self._catalog["cameras"]
        logins: _Logins = {}
        try:
            key = draft["id"]
            layer = ""
            if self._adding:
                layer = name(draft["name"])
                require(not self.nameInUse(layer), "duplicate_name")
                if key == "" and draft["kind"] == "local":
                    device = self._local_camera()
                    require(self._fresh and bool(device))
                    key = device["id"]
                    draft = draft | {"name": device["name"] or layer}
            existing = next((c for c in cameras if c["id"] == key), {})
            require(key == "" or bool(existing))
            require(self._adding or key == self._editing["id"])
            if self._adding and existing:
                camera = existing
            else:
                camera = self._prepare(existing, draft, username, password, logins)
            others = [c for c in cameras if c["id"] != key]
            updated = [*others, camera]
            validate_catalog({"cameras": updated})
        except (KeyError, TypeError, ValueError) as exc:
            codes = ("duplicate_device", "duplicate_name", "limit", "login", "presets_in_use")
            self._error = str(exc) if str(exc) in codes else "invalid"
            self.stateChanged.emit()
            return

        self._pending = dict(
            camera=camera,
            adding=self._adding,
            name=layer,
            sceneId=self._scene,
            collectionId=self._catalog["collectionId"],
        )
        self._new = set(logins)
        self._old = camera_references(cameras) - camera_references(updated)
        self.stateChanged.emit()
        if self._closed:
            return
        if logins:
            self._vault.submit(self._write, logins)
        else:
            self._authorize()

    def _authorize(self) -> None:
        if not self._catalog:
            self._finish(False, "save")
        elif (
            self._pending
            and self._pending["camera"]["kind"] == "local"
            and sys.platform == "darwin"
            and not self._unchanged_capture(self._pending["camera"])
        ):
            self._request_permission()
        else:
            self._submit()

    def _unchanged_capture(self, camera: dict) -> bool:
        return self._editing.get("deviceId") == camera["deviceId"] and self._editing["mode"] == camera["mode"]

    def _local_capture(self) -> tuple[str, dict] | None:
        if self._capture.retained:
            return self._editing["deviceId"], self._editing["mode"]
        index = self._device_index()
        if self._fresh and index >= 0 and self._capture.valid:
            return self._devices[index]["id"], self._capture.selected
        return None

    def _prepare(self, existing: dict, draft: dict, username: str, password: str, logins: _Logins) -> dict:
        kind = draft["kind"]
        require(not existing or existing["kind"] == kind)
        camera = dict(
            id=existing.get("id") or uuid4().hex,
            kind=kind,
            name=name(draft["name"]),
            deviceId="",
            mode={},
            uri="",
            transport="tcp",
            latency=200,
            credentialRef="",
        )
        if kind == "local":
            capture = self._local_capture()
            if capture is None:
                raise ValueError("invalid")
            if existing:
                camera = existing | {"name": camera["name"]}
            camera.update(deviceId=capture[0], mode=capture[1])
        else:
            require(kind == "rtsp")
            uri, username, password = _address(draft["uri"], username, password)
            camera.update(uri=uri, transport=draft["transport"], latency=draft["latency"])
            if username:
                camera["credentialRef"] = _new_login(logins, username, password)
            elif existing and existing["credentialRef"] and not draft["removeLogin"]:
                # Never forward a stored password to a different endpoint.
                require(uri == existing["uri"], "login")
                camera["credentialRef"] = existing["credentialRef"]
        _prepare_ptz(camera, existing, draft, logins)
        return camera

    def _write(self, logins: _Logins) -> None:
        ok = all(vault.store(self._profile, ref, *pair) for ref, pair in logins.items())
        if not self._closed:
            self._stored.emit(ok)

    @Slot(bool)
    def _written(self, ok: bool) -> None:
        if self._closed:
            return
        if ok:
            self._authorize()
        else:
            self._finish(False, "vault")

    def _request_permission(self) -> None:
        app = QCoreApplication.instance()
        if app:
            permission = QCameraPermission()
            status = app.checkPermission(permission)
            if status == Qt.PermissionStatus.Granted:
                self._submit()
                return
            if status == Qt.PermissionStatus.Undetermined:
                try:
                    app.requestPermission(permission, self, self._permission)
                    return
                except (RuntimeError, TypeError):
                    self._finish(False, "permission")
                    return
        self._finish(False, "permission")

    @Slot(QPermission)
    def _permission(self, permission: QPermission) -> None:
        if self._closed or not self._pending:
            return
        if permission.status() == Qt.PermissionStatus.Granted:
            self._submit()
        else:
            self._finish(False, "permission")

    def _submit(self) -> None:
        if not self._pending or self._closed:
            return
        if not self._catalog:
            self._finish(False, "save")
            return
        camera = self._pending["camera"]
        reuse = self._adding and camera in self._catalog["cameras"]
        if (
            camera["kind"] == "local"
            and not reuse
            and self._local_capture() != (camera["deviceId"], camera["mode"])
        ):
            self._finish(False, "invalid")
            return
        self._submitted = True
        self.saved.emit(self._pending)

    def completed(self, success: bool) -> None:
        if self._submitted:
            if success:
                self._catalog = {}
            self._finish(success, "" if success else "save")

    def _finish(self, success: bool, error: str) -> None:
        for reference in self._old if success else self._new:
            self._vault.submit(vault.discard, self._profile, reference)
        self._new.clear()
        self._old.clear()
        self._submitted = False
        self._pending = None
        self._error = error
        if self._closed:
            self._vault.shutdown(wait=False)
        else:
            self.stateChanged.emit()

    def close(self) -> None:
        self._closed = True
        self.watch(False)
        if self._pending and not self._submitted:
            self._finish(False, "")
        elif not self._pending:
            self._vault.shutdown(wait=False)

    def shutdown(self) -> None:
        self.close()
        self._vault.shutdown()
