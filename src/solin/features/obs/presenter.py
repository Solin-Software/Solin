"""Profile-scoped OBS Studio settings, commands, and projection routing."""

from dataclasses import dataclass, replace

from PySide6.QtCore import Property, QObject, QTimer, Signal, Slot

from .client import ObsClient, SocketFactory, websocket
from .model import ObsSettings
from .protocol import Request
from .thumbnails import SceneThumbnails

_RETRY_MIN = 2_000
_RETRY_MAX = 30_000
_SCENE_DELAY_MS = 400
_RECORD_TRANSITIONS = {"OBS_WEBSOCKET_OUTPUT_STARTING", "OBS_WEBSOCKET_OUTPUT_STOPPING"}


@dataclass(slots=True)
class _Route:
    media: str
    previous: str


class ObsStudio(QObject):
    settingsChanged = Signal()
    writableChanged = Signal()
    statusChanged = Signal()
    scenesChanged = Signal()
    programChanged = Signal()
    recordingChanged = Signal()

    def __init__(self, parent: QObject, *, settings: ObsSettings, socket_factory: SocketFactory = websocket):
        super().__init__(parent)
        self._settings = settings
        self._thumbnails = SceneThumbnails(self)
        self._socket_factory = socket_factory
        self._client: ObsClient | None = None
        self._started = self._closed = self._frozen = False
        self._status = "disconnected" if settings.enabled else "disabled"
        self._issue = ""
        self._scenes: tuple[str, ...] = ()
        self._current = ""
        self._recording = self._record_transition = self._record_command = False
        self._scene_read: int | None = None
        self._record_read: int | None = None
        self._scene_revision = self._record_revision = 0
        self._scene_ready = self._record_ready = False
        self._scenes_dirty = self._switching_collection = False
        self._scene_write: tuple[str, int] | None = None
        self._manual_scene = self._manual_return = ""
        self._media_active = False
        self._route: _Route | None = None
        self._retry_delay = _RETRY_MIN
        self._retry = QTimer(self)
        self._retry.setSingleShot(True)
        self._retry.timeout.connect(self._connect)
        self._scene_delay = QTimer(self)
        self._scene_delay.setSingleShot(True)
        self._scene_delay.timeout.connect(self._advance_scene)
        self.statusChanged.connect(self._sync_thumbnails)
        self.scenesChanged.connect(self._sync_thumbnails)
        self.writableChanged.connect(self._sync_thumbnails)
        self.settingsChanged.connect(self._sync_thumbnails)

    @Slot()
    def _sync_thumbnails(self) -> None:
        active = self.connected and self.writable and self.showThumbnails
        self._thumbnails.configure(self._client if active else None, self._scenes)

    def start(self) -> None:
        if not self._started and not self._closed:
            self._started = True
            self._connect()

    def freeze(self, frozen: bool) -> None:
        if self._frozen == frozen or self._closed:
            return
        self._frozen = frozen
        if frozen:
            self._retry.stop()
            self._manual_scene = ""
        else:
            if self._status != "authentication":
                self._connect()
            self._advance_scene()
        self.writableChanged.emit()

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._retry.stop()
            self._scene_delay.stop()
            self._route = None
            self._manual_return = ""
            self._detach("disconnected" if self.enabled else "disabled")
            self.writableChanged.emit()

    def shutdown(self) -> None:
        self.close()

    def snapshot(self) -> ObsSettings:
        return self._settings

    @Property(bool, notify=settingsChanged)
    def enabled(self) -> bool:
        return self._settings.enabled

    @Property(int, notify=settingsChanged)
    def dock(self) -> int:
        return self._settings.dock

    @Slot(int)
    def setDock(self, dock: int) -> None:
        if self.enabled and dock in (0, 1, 2):
            self._save(replace(self._settings, dock=dock))

    @Property(bool, notify=settingsChanged)
    def showThumbnails(self) -> bool:
        return self._settings.thumbnails

    @Slot(bool)
    def setShowThumbnails(self, show: bool) -> None:
        self._save(replace(self._settings, thumbnails=show))

    @Property(QObject, constant=True)
    def thumbnails(self) -> SceneThumbnails:
        return self._thumbnails

    @Property(int, notify=settingsChanged)
    def port(self) -> int:
        return self._settings.port

    @Property(str, notify=settingsChanged)
    def password(self) -> str:
        return self._settings.password

    @Property(str, notify=settingsChanged)
    def defaultScene(self) -> str:
        return self._settings.default_scene

    @Property(str, notify=settingsChanged)
    def mediaScene(self) -> str:
        return self._settings.media_scene

    @Property(bool, notify=writableChanged)
    def writable(self) -> bool:
        return not (self._closed or self._frozen)

    @Property(str, notify=statusChanged)
    def status(self) -> str:
        return self._status

    @Property(str, notify=statusChanged)
    def issue(self) -> str:
        return self._issue

    @Property(bool, notify=statusChanged)
    def connected(self) -> bool:
        return self._status == "connected"

    @Property("QStringList", notify=scenesChanged)  # pyright: ignore[reportArgumentType] -- Qt metatype
    def scenes(self) -> list[str]:
        return list(self._scenes)

    @Property(str, notify=programChanged)
    def currentScene(self) -> str:
        return self._current

    @Property(bool, notify=programChanged)
    def sceneBusy(self) -> bool:
        return self._scene_write is not None

    @Property(bool, notify=programChanged)
    def mediaSceneAvailable(self) -> bool:
        return self.connected and not self._switching_collection and self.mediaScene in self._scenes

    @Property(bool, notify=programChanged)
    def mediaSceneOnAir(self) -> bool:
        return self.mediaSceneAvailable and self.currentScene == self.mediaScene

    @Property(str, notify=programChanged)
    def returnScene(self) -> str:
        return self._chosen_return()

    @Property(bool, notify=recordingChanged)
    def recording(self) -> bool:
        return self._recording

    @Property(bool, notify=recordingChanged)
    def recordingBusy(self) -> bool:
        return self._record_command or self._record_transition or self._record_read is not None

    @Slot(bool)
    def setEnabled(self, enabled: bool) -> None:
        self._save(replace(self._settings, enabled=enabled), reconnect=True)

    @Slot(int, str, result=bool)
    def setConnection(self, port: int, password: str) -> bool:
        if not self.writable:
            return False
        try:
            settings = replace(self._settings, port=port, password=password)
        except ValueError:
            return False
        self._save(settings, reconnect=True)
        return True

    @Slot(str)
    def setDefaultScene(self, name: str) -> None:
        self._save(replace(self._settings, default_scene=name))

    @Slot(str)
    def setMediaScene(self, name: str) -> None:
        self._save(replace(self._settings, media_scene=name))

    def _save(self, settings: ObsSettings, *, reconnect: bool = False) -> None:
        if not self.writable or self._settings == settings:
            return
        previous = self._settings
        self._settings = settings
        self.settingsChanged.emit()
        if reconnect:
            self._retry.stop()
            self._retry_delay = _RETRY_MIN
            self._route = None
            self._manual_return = ""
            self._detach("disconnected" if self.enabled else "disabled")
            self._connect()
        elif previous.media_scene != settings.media_scene or previous.default_scene != settings.default_scene:
            self._advance_scene()
            self.programChanged.emit()

    @Slot()
    def retry(self) -> None:
        if self.writable and self._client is None:
            self._retry.stop()
            self._retry_delay = _RETRY_MIN
            self._connect()

    @Slot()
    def _connect(self) -> None:
        if not (self._started and self.writable and self.enabled) or self._client is not None:
            return
        client = ObsClient(self, socket_factory=self._socket_factory)
        self._client = client
        client.identified.connect(self._identified)
        client.response.connect(self._response)
        client.eventReceived.connect(self._event)
        client.failed.connect(self._failed)
        self._status = "connecting"
        self.statusChanged.emit()
        if self._client is client:
            client.open(self._settings.port, self._settings.password)

    @Slot()
    def _identified(self) -> None:
        self._read_scenes()
        self._read_recording()

    def _read_scenes(self) -> None:
        if self._scene_read is not None or self._switching_collection:
            self._scenes_dirty = True
        elif self._client is not None:
            self._scenes_dirty = False
            self._scene_read = self._scene_revision
            self._client.request(Request.SCENES)

    def _read_recording(self) -> None:
        if self._client is not None:
            self._record_read = self._record_revision
            self._client.request(Request.RECORD_STATUS)

    def _detach(self, status: str) -> None:
        self._scene_delay.stop()
        client, self._client = self._client, None
        if client is not None:
            client.close()
            client.deleteLater()
        self._status, self._issue = status, ""
        self._scenes, self._current = (), ""
        self._scene_read = self._record_read = self._scene_write = None
        self._scene_ready = self._record_ready = self._scenes_dirty = self._switching_collection = False
        self._recording = self._record_transition = self._record_command = False
        self._manual_scene = ""
        self.statusChanged.emit()
        self.scenesChanged.emit()
        self.programChanged.emit()
        self.recordingChanged.emit()

    @Slot(str)
    def _failed(self, reason: str) -> None:
        self._detach(reason)
        if reason != "authentication" and self.writable and self.enabled and self._client is None:
            self._retry.start(self._retry_delay)
            self._retry_delay = min(self._retry_delay * 2, _RETRY_MAX)

    def _finish_connection(self) -> None:
        if self._status == "connecting" and self._scene_ready and self._record_ready:
            self._retry_delay = _RETRY_MIN
            self._status = "connected"
            self.statusChanged.emit()
            self.programChanged.emit()
            self._advance_scene()

    def _set_issue(self, issue: str) -> None:
        if issue != self._issue:
            self._issue = issue
            self.statusChanged.emit()

    @Slot(str, bool, object)
    def _response(self, name: str, accepted: bool, data: dict) -> None:
        match name:
            case Request.SCENES:
                self._scene_list(accepted, data)
            case Request.SCENE:
                self._scene_written(accepted)
            case Request.PROGRAM:
                self._program_confirmed(accepted, data)
            case Request.RECORD_STATUS:
                self._record_status(accepted, data)
            case Request.START_RECORD | Request.STOP_RECORD:
                if accepted:
                    self._read_recording()
                else:
                    self._record_command = False
                    self._set_issue("record")
                    self.recordingChanged.emit()
        self._thumbnails.response(name, accepted, data)

    def _scene_list(self, accepted: bool, data: dict) -> None:
        revision, self._scene_read = self._scene_read, None
        if self._scenes_dirty or self._switching_collection:
            self._read_scenes()
            return
        scenes = data.get("scenes")
        if not accepted or not isinstance(scenes, list):
            self._unavailable("scenes")
            return
        names = tuple(
            name
            for scene in reversed(scenes)
            if isinstance(scene, dict) and isinstance(name := scene.get("sceneName"), str) and name
        )
        if revision == self._scene_revision:
            current = data.get("currentProgramSceneName")
            self._current = current if isinstance(current, str) else ""
        self._scene_ready = True
        if names != self._scenes:
            self._scenes = names
            self.scenesChanged.emit()
        if self._issue == "scenes":
            self._set_issue("")
        self.programChanged.emit()
        self._finish_connection()
        self._advance_scene()

    def _record_status(self, accepted: bool, data: dict) -> None:
        revision, self._record_read = self._record_read, None
        self._record_command = False
        active = data.get("outputActive")
        if not accepted or type(active) is not bool:
            self._unavailable("record")
        else:
            if revision == self._record_revision:
                self._recording = active
            self._record_ready = True
            self._finish_connection()
        self.recordingChanged.emit()

    def _unavailable(self, issue: str) -> None:
        if self._client is not None and not self.connected:
            self._client.fail("protocol")
        else:
            self._set_issue(issue)

    @Slot(str, object)
    def _event(self, name: str, data: dict) -> None:
        match name:
            case "SceneListChanged" | "SceneNameChanged":
                self._read_scenes()
            case "CurrentProfileChanged":
                self._thumbnails.reset_canvas()
            case "CurrentSceneCollectionChanging":
                self._switching_collection = True
                self._current = self._manual_scene = self._manual_return = ""
                self._route = None
                self._scenes = ()
                self._scene_revision += 1
                self.scenesChanged.emit()
                self.programChanged.emit()
            case "CurrentSceneCollectionChanged":
                self._switching_collection = False
                self._read_scenes()
            case "CurrentProgramSceneChanged":
                if not self._switching_collection and isinstance(scene := data.get("sceneName"), str):
                    self._scene_revision += 1
                    self._update_program(scene)
                    self.programChanged.emit()
            case "RecordStateChanged":
                if type(active := data.get("outputActive")) is bool:
                    self._record_revision += 1
                    self._recording = active
                    state = data.get("outputState")
                    self._record_transition = isinstance(state, str) and state in _RECORD_TRANSITIONS
                    self.recordingChanged.emit()

    @Slot()
    def toggleRecording(self) -> None:
        client = self._client
        if client is None or not (self.writable and self.connected) or self.recordingBusy:
            return
        self._record_command = True
        self._set_issue("")
        if client is self._client and self.writable:
            client.request(Request.STOP_RECORD if self._recording else Request.START_RECORD)
        else:
            self._record_command = False
        self.recordingChanged.emit()

    @Slot(str)
    def selectScene(self, name: str) -> None:
        if not (self.writable and self.connected and name in self._scenes):
            return
        if name == self.mediaScene and self.currentScene != name:
            if self._route:
                self._route.previous = self._current
            else:
                self._manual_return = self._current
        self._manual_scene = name
        self._advance_scene()

    @Slot(str)
    def setReturnScene(self, name: str) -> None:
        if not (self.writable and self.mediaSceneOnAir and name in self._scenes and name != self.mediaScene):
            return
        if self._route:
            self._route.previous = name
        else:
            self._manual_return = name
        self.programChanged.emit()

    @Slot()
    def toggleMediaScene(self) -> None:
        if self.mediaSceneAvailable and not self.sceneBusy:
            name = self._chosen_return() if self.mediaSceneOnAir else self._settings.media_scene
            if name:
                self.selectScene(name)

    def set_media_active(self, active: bool) -> None:
        if active != self._media_active and not self._closed:
            self._media_active = active
            if self.enabled and self.connected and not self._scene_delay.isActive():
                self._scene_delay.start(_SCENE_DELAY_MS)

    @Slot()
    def _advance_scene(self) -> None:
        if not (self.writable and self.connected) or self.sceneBusy or self._switching_collection:
            return
        manual, self._manual_scene = self._manual_scene, ""
        if manual and manual in self._scenes and manual != self._current:
            self._write_scene(manual)
            return
        if self._scene_delay.isActive():
            return
        media = self._settings.media_scene if self._media_active and self.mediaSceneAvailable else ""
        route = self._route
        if route is not None and route.media == media:
            return
        if route is not None:
            self._route = None
            self._manual_return = ""
            if self._current == route.media:
                if media:
                    self._route = _Route(media, route.previous)
                    self._write_scene(media)
                elif target := self._return_scene(route.previous, route.media):
                    self._write_scene(target)
                return
        if media:
            previous = self._manual_return if self._current == media else self._current
            self._route = _Route(media, previous)
            if self._current != media:
                self._write_scene(media)

    def _return_scene(self, previous: str, media: str) -> str:
        return next(
            (
                name
                for name in (previous, self._settings.default_scene)
                if name in self._scenes and name != media
            ),
            "",
        )

    def _chosen_return(self) -> str:
        previous = self._route.previous if self._route else self._manual_return
        return self._return_scene(previous, self._settings.media_scene)

    def _write_scene(self, name: str) -> None:
        client = self._client
        if client is not None:
            self._scene_write = (name, self._scene_revision)
            self._set_issue("")
            if client is self._client and self.writable:
                client.request(Request.SCENE, {"sceneName": name})
            else:
                self._scene_write = None
            self.programChanged.emit()

    def _scene_written(self, accepted: bool) -> None:
        pending, self._scene_write = self._scene_write, None
        if pending is not None:
            name, revision = pending
            if accepted and revision == self._scene_revision:
                self._scene_revision += 1
                self._update_program(name)
            elif (
                accepted
                and self._client is not None
                and not self._switching_collection
                and self._current != name
            ):
                # An intervening event may be before or after the scene write on OBS.
                self._scene_write = (name, self._scene_revision)
                self._client.request(Request.PROGRAM)
                return
            elif not accepted:
                self._set_issue("scene")
        self.programChanged.emit()
        self._advance_scene()

    def _program_confirmed(self, accepted: bool, data: dict) -> None:
        pending, self._scene_write = self._scene_write, None
        name = data.get("currentProgramSceneName")
        if accepted and pending is not None and pending[1] == self._scene_revision and isinstance(name, str):
            self._update_program(name)
        elif not accepted:
            self._set_issue("scene")
        self.programChanged.emit()
        self._advance_scene()

    def _update_program(self, name: str) -> None:
        if self._current == self.mediaScene and name != self.mediaScene and self._route is None:
            self._manual_return = ""
        self._current = name
