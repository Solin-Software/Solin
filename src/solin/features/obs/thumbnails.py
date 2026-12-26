"""Demand-driven snapshots over the existing OBS control connection."""

from dataclasses import dataclass
from math import ceil
from time import monotonic

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot

from .client import ObsClient
from .protocol import Request

_INTERVAL = 0.25  # Global minimum spacing, independent of the number of cards.
_REFRESH = 2.0
_RETRY = 15.0


def _size(settings: dict) -> tuple[int, int]:
    # OBS versions that render into the exact requested texture need both
    # dimensions to follow the canvas, including portrait and 4:3 profiles.
    width, height = settings.get("baseWidth"), settings.get("baseHeight")
    if (
        type(width) is not int
        or type(height) is not int
        or not (1 <= width <= 65536 and 1 <= height <= 65536)
    ):
        return 256, 144
    scale = min(256 / width, 144 / height, 1.0)
    return max(8, round(width * scale)), max(8, round(height * scale))


@dataclass(slots=True)
class _View:
    name: str
    viewers: int = 1
    due: float = 0.0


class SceneThumbnails(QObject):
    frame = Signal(str, str)

    def __init__(self, parent: QObject):
        super().__init__(parent)
        self._timer = QTimer(self, singleShot=True)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._capture)
        self._client: ObsClient | None = None
        self._views: dict[str, _View] = {}
        self._pending: _View | None = None
        self._next = 0.0
        self._size: tuple[int, int] | None = None

    def configure(self, client: ObsClient | None, scenes: tuple[str, ...]) -> None:
        if client is not self._client:
            self._client = client
            self._size = None
            self._pending = None
        # A new collection may reuse names. Never deliver an earlier
        # response to a replacement card, even on the same connection.
        for name in self._views.keys() - set(scenes):
            del self._views[name]
        self._schedule()

    def reset_canvas(self) -> None:
        self._size = None

    @Slot(str)
    def watch(self, name: str) -> None:
        if name in self._views:
            self._views[name].viewers += 1
        else:
            self._views[name] = _View(name)
            self._schedule()

    @Slot(str)
    def release(self, name: str) -> None:
        view = self._views.get(name)
        if view:
            view.viewers -= 1
            if not view.viewers:
                del self._views[name]
                self._schedule()

    def response(self, request: str, accepted: bool, data: dict) -> None:
        if request == Request.VIDEO_SETTINGS:
            self._size = _size(data if accepted else {})
        elif request == Request.SCREENSHOT:
            view, self._pending = self._pending, None
            if view and self._views.get(view.name) is view:
                image = data.get("imageData") if accepted else None
                if not (
                    isinstance(image, str)
                    and len(image) <= 128 * 1024
                    and image.startswith(("data:image/jpeg;base64,/9j/", "data:image/jpg;base64,/9j/"))
                ):
                    image = ""
                view.due = monotonic() + (_REFRESH if image else _RETRY)
                self.frame.emit(view.name, image)
        self._schedule()

    def _schedule(self) -> None:
        self._timer.stop()
        if self._views and not self._pending and self._client and self._client.idle:
            due = max(self._next, min(view.due for view in self._views.values()))
            self._timer.start(max(0, ceil(1000 * (due - monotonic()))))

    @Slot()
    def _capture(self) -> None:
        client = self._client
        if not self._views or self._pending or not client or not client.idle:
            # Pending control requests take priority and rearm us on reply.
            return
        if self._size is None:
            client.request(Request.VIDEO_SETTINGS)
            return
        width, height = self._size
        view = min(self._views.values(), key=lambda item: item.due)
        self._pending = view
        self._next = monotonic() + _INTERVAL
        client.request(
            Request.SCREENSHOT,
            dict(
                sourceName=view.name,
                imageFormat="jpeg",
                imageWidth=width,
                imageHeight=height,
                imageCompressionQuality=65,
            ),
        )
