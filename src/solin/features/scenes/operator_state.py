"""Serialize workspace preferences and disposable preset stills outside the editor history."""

from hashlib import sha256
from logging import getLogger
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import Property, QObject, QUrl, Signal, Slot
from PySide6.QtGui import QImage

from solin.core.tasks import Tasks

from .operator_store import CARD_MODES, DEFAULT_CARD_MODE, OperatorStore


def _discard_picture(path: Path) -> None:
    # A reader can still hold the previous JPEG after the new token has committed.
    try:
        path.unlink(missing_ok=True)
    except OSError:
        getLogger(__name__).warning("Could not retire cached preset picture", exc_info=True)


class OperatorState(QObject):
    changed = Signal()
    loaded = Signal(bool)
    failed = Signal()

    def __init__(self, database: Path, profile: str, cache: Path | None, parent: QObject):
        super().__init__(parent)
        self.tasks = Tasks(self, concurrency=1)
        self._store = OperatorStore(database, profile)
        self._directory = cache / "presets" / sha256(profile.encode()).hexdigest() if cache else None
        self._ready = False
        self._dock = 0
        self._card_mode = self._saved_card_mode = DEFAULT_CARD_MODE
        self._card_mode_writes = 0
        self._windows: dict[str, str] = {}
        self.pictures: dict[str, str] = {}
        self._tokens: dict[str, str] = {}  # Worker only.

    def load(self) -> None:
        def read(_) -> tuple[dict, bool]:
            state = self._store.load()
            self._tokens = state.pop("pictures")
            pictures = {}
            if self._directory:
                for key, token in self._tokens.items():
                    if token.isascii() and token.isalnum():
                        path = self._directory / (token + ".jpg")
                        if path.is_file():
                            pictures[key] = QUrl.fromLocalFile(str(path)).toString()
            return state | {"pictures": pictures}, self._store.enabled()

        def done(result: tuple[dict, bool] | None) -> None:
            if result is None:
                self.failed.emit()
                return
            state, enabled = result
            self._dock = state["dock"]
            self._card_mode = self._saved_card_mode = state["cardMode"]
            self._windows = state["windows"]
            self.pictures = state["pictures"]
            self._ready = True
            self.changed.emit()
            self.loaded.emit(enabled)

        self.tasks.start(read, done)

    @Property(bool, notify=changed)
    def ready(self) -> bool:
        return self._ready

    @Property(int, notify=changed)
    def dock(self) -> int:
        return self._dock

    def _saved(self, result: bool | None) -> None:
        if not result:
            self.failed.emit()

    @Slot(int)
    def setDock(self, dock: int) -> None:
        if self._ready and 0 <= dock <= 2 and dock != self._dock:
            self._dock = dock
            self.changed.emit()
            self.tasks.start(lambda _: self._store.set_dock(dock) is None, self._saved)

    @Property(str, notify=changed)
    def cardMode(self) -> str:
        return self._card_mode

    @Slot(str)
    def setCardMode(self, mode: str) -> None:
        if not self._ready or mode not in CARD_MODES or mode == self._card_mode:
            return

        def done(saved: bool | None) -> None:
            self._card_mode_writes -= 1
            if saved:
                self._saved_card_mode = mode
                return
            # Serialized writes advance the checkpoint without replacing newer choices.
            if not self._card_mode_writes and self._card_mode != self._saved_card_mode:
                self._card_mode = self._saved_card_mode
                self.changed.emit()
            self.failed.emit()

        self._card_mode = mode
        self._card_mode_writes += 1
        self.tasks.start(lambda _: self._store.set_card_mode(mode) is None, done)
        self.changed.emit()

    @Slot(str, result=str)
    def windowGeometry(self, key: str) -> str:
        return self._windows.get(key, "")

    @Slot(str, str)
    def saveWindowGeometry(self, key: str, value: str) -> None:
        if self._ready and key and value != self.windowGeometry(key):
            self._windows[key] = value
            self.tasks.start(lambda _: self._store.set_window(key, value) is None, self._saved)

    def picture(self, key: str, image: QImage | None) -> None:
        directory = self._directory
        if not directory:
            return

        def save(_) -> str:
            token = uuid4().hex if image else ""
            path = directory / (token + ".jpg")
            old = self._tokens.get(key, "")
            try:
                if image:
                    directory.mkdir(parents=True, exist_ok=True)
                    if not image.save(str(path), quality=86):
                        raise OSError("Cannot encode preset picture")
                self._store.set_picture(key, token)
            except Exception:
                if token:
                    _discard_picture(path)
                raise
            self._tokens[key] = token
            if old.isascii() and old.isalnum():
                _discard_picture(directory / (old + ".jpg"))
            return QUrl.fromLocalFile(str(path)).toString() if token else ""

        def done(url: str | None) -> None:
            if url is None:
                self.failed.emit()
                return
            if url:
                self.pictures[key] = url
            else:
                self.pictures.pop(key, None)
            self.changed.emit()

        self.tasks.start(save, done)
