"""Admission control for scene commands independent of the media playback epoch."""

from collections import OrderedDict

from PySide6.QtCore import QObject, Signal, Slot

from solin.core.media.engine import PlaybackEngine


class SceneChannel(QObject):
    applied = Signal(dict)
    offline = Signal()
    program = Signal(str, str)
    feedFailed = Signal(str)
    previewReady = Signal(dict)
    windowsReady = Signal(str, dict)

    def __init__(self, engine: PlaybackEngine, parent: QObject):
        super().__init__(parent)
        self._engine = engine
        self._serial = 0
        self._pending: OrderedDict[str, dict] = OrderedDict()
        self._active: dict | None = None
        self._last_config = 0
        self._closed = False
        engine.sceneEvent.connect(self._reply)

    def configure(self, **fields: object) -> None:
        # A commit, new selection or source preview retires any unsubmitted draft.
        self._pending.pop("scene_draft", None)
        self._pending.pop("image_draft", None)
        self._pending["scenes"] = fields
        self._advance()

    def draft(self, layer: dict) -> None:
        if self._engine.surfaces.state == "failed":
            return
        self._pending["scene_draft"] = dict(layer=layer)
        self._advance()

    def reconcile(self) -> None:
        self._pending["cameras_changed"] = {}
        self._advance()

    def windows(self, token: str) -> None:
        self._pending["window_choices"] = dict(token=token)
        self._advance()

    def image_draft(self, drafts: dict) -> None:
        if self._engine.surfaces.state != "failed":
            self._pending["image_draft"] = dict(imageDrafts=drafts)
            self._advance()

    def _advance(self) -> None:
        if self._closed or self._active or not self._pending:
            return
        action, fields = self._pending.popitem(last=False)
        self._serial += 1
        if action == "scenes":
            self._last_config = self._serial
        self._active = dict(type=action, serial=self._serial, **fields)
        self._engine.command(0, action, serial=self._serial, **fields)

    @Slot(dict)
    def _reply(self, event: dict) -> None:
        if self._closed:
            return
        if event["type"] == "program_status":
            self.program.emit(event["state"], event["error"])
            return
        if event["type"] == "feed_failed":
            self.feedFailed.emit(event["target"])
            return
        if event["type"] == "scene_offline":
            self._active = None
            self._last_config = 0
            self._pending.clear()
            self.offline.emit()
            return
        serial = event.get("serial")
        if event["type"] == "scene_status":
            if "preview" in event:
                self.previewReady.emit(event["preview"])
            elif serial == self._last_config and "scenes" not in self._pending:
                self.applied.emit(event)
            return
        if self._active and serial == self._serial:
            command, self._active = self._active, None
            draft = command["type"] in ("scene_draft", "image_draft")
            if command["type"] == "window_choices":
                self.windowsReady.emit(command["token"], event)
            elif "scenes" not in self._pending and (not draft or event.get("error")):
                self.applied.emit(event)
            self._advance()
        elif serial == self._last_config and not self._active:
            # Delivery can still fail while the outgoing scene is retiring.
            self.applied.emit(event)

    def close(self) -> None:
        self._closed = True
        self._pending.clear()
        self._active = None
