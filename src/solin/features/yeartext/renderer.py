"""Publish immutable annual frames for asynchronous preview and projection readers."""

import re
from collections import deque
from contextlib import suppress
from functools import partial
from pathlib import Path
from threading import Event
from uuid import uuid4

from PySide6.QtCore import QIODevice, QObject, QSaveFile, QUrl, Signal, Slot
from PySide6.QtGui import QImageWriter

from solin.core.tasks import Tasks

from .fonts import YearTextFont
from .painting import FooterLayout, footer_layout, paint

type _Text = tuple[str, str, str]
# A busy draft must never evict the projected frame or its recent predecessors.
_PINNED: set[Path] = set()
_HISTORY = 4
_LIMIT = 16
_FRAME = re.compile(r"frame-[0-9a-f]{32}\.png")


def _trim(directory: Path) -> None:
    frames = []
    for path in directory.iterdir():
        if not _FRAME.fullmatch(path.name):
            continue
        with suppress(OSError):
            frames.append((path.stat().st_mtime_ns, path))
    excess = len(frames) - _LIMIT
    if excess > 0:
        for _, path in sorted(frames):
            if path in _PINNED:
                continue
            with suppress(OSError):
                path.unlink()
                excess -= 1
                if not excess:
                    break


def _publish(path: Path, text: _Text, family: str, stop: Event) -> FooterLayout | None:
    image = paint(*text, family)
    if stop.is_set():
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    output = QSaveFile(str(path))
    if not output.open(QIODevice.OpenModeFlag.WriteOnly):
        raise OSError(output.errorString())
    writer = QImageWriter(output, b"PNG")
    writer.setCompression(40)
    if not writer.write(image):
        output.cancelWriting()
        raise OSError(writer.errorString())
    if stop.is_set():
        output.cancelWriting()
        return None
    if not output.commit():
        raise OSError(output.errorString())
    with suppress(OSError):
        _trim(path.parent)
    return footer_layout(image)


class YearTextRenderer(QObject):
    ready = Signal(QUrl, object)
    activityChanged = Signal()

    def __init__(self, cache: Path, parent: QObject, *, font: YearTextFont | None = None):
        super().__init__(parent)
        self._directory = cache.absolute() / "yeartext"
        self._tasks = Tasks(self)
        self._tasks.idle.connect(self.activityChanged)
        self._font = font or YearTextFont.shared(cache, parent)
        self._font.acquire()
        self._font.ready.connect(self._refresh)
        self._font.activityChanged.connect(self.activityChanged)
        self._text: _Text | None = None
        self._frames: deque[Path] = deque()
        self._pending: Path | None = None
        self._closed = False
        self._joined = False

    @property
    def running(self) -> bool:
        return not self._joined and (self._tasks.running or self._font.running)

    def render(self, quote: str, reference: str, code: str) -> None:
        if self._closed:
            return
        self._text = (quote, reference, code)
        if quote or reference:
            self._font.ensure()
        self._start()

    @Slot()
    def _refresh(self) -> None:
        if self._text and any(self._text[:2]):
            self._start()

    def _start(self) -> None:
        if self._closed or self._text is None or self._tasks.running:
            return
        text, family = self._text, self._font.family
        path = self._directory / f"frame-{uuid4().hex}.png"
        self._pending = path
        _PINNED.add(path)
        self._tasks.start(partial(_publish, path, text, family), partial(self._completed, path, text, family))
        self.activityChanged.emit()

    def _completed(self, path: Path, text: _Text, family: str, layout: FooterLayout | None) -> None:
        self._pending = None
        newer_text = self._text != text
        if layout is not None and not newer_text:
            self._frames.append(path)
            if len(self._frames) > _HISTORY:
                _PINNED.discard(self._frames.popleft())
            self.ready.emit(QUrl.fromLocalFile(str(path)), layout)
        else:
            _PINNED.discard(path)
        # If the font arrived during painting, let the fallback through first.
        if newer_text or (any(text[:2]) and self._font.family != family):
            self._start()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._tasks.close()
        self._font.release()
        if self._pending:
            _PINNED.discard(self._pending)
        _PINNED.difference_update(self._frames)

    def shutdown(self) -> None:
        if self._joined:
            return
        self.close()
        self._tasks.shutdown()
        self._font.shutdown()
        # Tasks normally drains its completions on the next Qt event loop turn.
        self._joined = True
        self.activityChanged.emit()
