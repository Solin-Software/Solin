"""Collect command-line, local IPC and desktop file-open requests across profile changes."""

import os
from collections import deque
from collections.abc import Callable, Iterable
from logging import getLogger

from PySide6.QtCore import QCoreApplication, QEvent, QObject, Qt, QTimer, QUrl, Slot
from PySide6.QtGui import QFileOpenEvent, QWindow

from solin.core.media.remote import is_remote, valid_url
from solin.core.tasks import Tasks

_MAX_PATHS = 4096
_MAX_CHARACTERS = 1024**2


def arguments(items: Iterable[str]) -> tuple[str, ...]:
    """Anchor relative paths in the launching process before passing them to a different CWD."""
    paths = []
    for item in items:
        if not item or "\0" in item:
            continue
        if is_remote(item):
            if valid_url(item):
                paths.append(item)
            continue
        if item.lower().startswith("file:"):
            item = QUrl(item).toLocalFile()
        if item and "\0" not in item:
            paths.append(os.path.abspath(item))
    return tuple(paths)


class FileOpen(QObject):
    def __init__(self, app: QCoreApplication):
        super().__init__(app)
        self._app = app
        self._tasks = Tasks(self, concurrency=1)
        self._receiver: Callable[[tuple[str, ...]], None] | None = None
        self._documents: dict[str, Callable[[QUrl], None]] = {}
        self._blocked = False
        self._batches: deque[dict[str, None]] = deque()
        self._window: QWindow | None = None
        self._activate = False
        self._closed = False
        self._timer = QTimer(self, singleShot=True)
        self._timer.timeout.connect(self._dispatch)
        app.installEventFilter(self)

    def attach(self, window: QWindow) -> None:
        self._window = window
        self._timer.start(0)

    def bind(
        self,
        receiver: Callable[[tuple[str, ...]], None] | None,
        *,
        documents: dict[str, Callable[[QUrl], None]] | None = None,
    ) -> None:
        self._receiver = receiver
        self._documents = documents or {}
        if (receiver or documents) and self._batches:
            self._timer.start(0)

    @Slot(bool)
    def setBlocked(self, blocked: bool) -> None:
        self._blocked = blocked
        if not blocked and self._batches and not self._closed:
            self._timer.start(0)

    def _document(self, path: str) -> Callable[[QUrl], None] | None:
        if self._documents and os.path.isabs(path):
            return self._documents.get(os.path.splitext(path)[1].lower())
        return None

    def _take(self) -> tuple[str, ...]:
        # Individual documents can open before a session exists. Preserve the rest
        # of each selection as a batch for the session that eventually receives it.
        for index, batch in enumerate(self._batches):
            for path in batch:
                if self._document(path):
                    del batch[path]
                    if not batch:
                        del self._batches[index]
                    return (path,)
            if self._receiver:
                return tuple(self._batches.popleft())
        return ()

    def enqueue(self, paths: tuple[str, ...], *, native: bool = False) -> bool:
        if self._closed:
            return False
        if paths:
            count = sum(map(len, self._batches))
            if count + len(paths) > _MAX_PATHS:
                return False
            size = sum(len(path) for batch in self._batches for path in batch)
            if size + sum(map(len, paths)) > _MAX_CHARACTERS:
                return False
            if self._batches and (native or self._receiver is None):
                self._batches[-1].update(dict.fromkeys(paths))
            else:
                self._batches.append(dict.fromkeys(paths))
        self._activate = True
        self._timer.start(0)
        return True

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() != QEvent.Type.FileOpen or not isinstance(event, QFileOpenEvent):
            return False
        path = event.file() or event.url().toLocalFile()
        if path and not is_remote(path):
            return self.enqueue(arguments((path,)), native=True)
        return True

    @Slot()
    def _dispatch(self) -> None:
        if self._closed:
            return
        if self._activate and (window := self._window):
            self._activate = False
            if window.windowState() == Qt.WindowState.WindowMinimized:
                window.showNormal()
            elif not window.isVisible():
                window.show()
            window.raise_()
            window.requestActivate()
        if self._blocked or self._tasks.running or not (self._receiver or self._documents):
            return
        if not (paths := self._take()):
            return
        self._tasks.start(
            lambda stop: tuple(
                path
                for path in paths
                if not stop.is_set() and (valid_url(path) or (os.path.isabs(path) and os.path.isfile(path)))
            ),
            self._deliver,
        )

    def _deliver(self, paths: tuple[str, ...] | None) -> None:
        if paths and not self._closed:
            document = self._document(paths[0]) if len(paths) == 1 else None
            try:
                if self._blocked or not (document or self._receiver):
                    self._batches.appendleft(dict.fromkeys(paths))
                elif document:
                    document(QUrl.fromLocalFile(paths[0]))
                elif self._receiver:
                    self._receiver(paths)
            except Exception:  # noqa: BLE001 - isolate failed session requests at the Qt boundary.
                getLogger(__name__).exception("Could not open files in this session")
        if self._batches and not self._closed:
            self._timer.start(0)

    @Slot()
    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._app.removeEventFilter(self)
        self._timer.stop()
        self._receiver = None
        self._documents = {}
        self._window = None
        self._batches.clear()
        self._tasks.shutdown()
