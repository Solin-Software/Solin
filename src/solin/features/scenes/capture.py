"""Local capture draft. Only a resolved native format crosses the storage boundary."""

import re
from concurrent.futures import CancelledError
from fractions import Fraction
from threading import Event

from PySide6.QtCore import Property, QObject, Signal, Slot

from solin.core.cameras.discovery import discover
from solin.core.cameras.modes import allows_custom_rate, automatic, supports_mode, valid_size
from solin.core.tasks import Tasks

_PIXEL_LABELS = {
    "100": "ARGB",
    "101": "XRGB",
    "200": "I420",
    "201": "NV12",
    "202": "YV12",
    "203": "Y800",
    "204": "P010",
    "300": "YVYU",
    "301": "YUY2",
    "302": "UYVY",
    "303": "HDYC",
    "400": "MJPEG",
    "401": "H.264",
    "420v": "NV12 · 420v",
    "420f": "NV12 · 420f",
    "2vuy": "UYVY",
    "yuvs": "YUY2",
    "jpeg": "JPEG",
}


def _mode_label(mode: dict) -> str:
    fps = mode["fpsNumerator"] / mode["fpsDenominator"]
    pixel = mode["pixelFormat"]
    return f"{mode['width']} × {mode['height']} · {fps:.6g} fps · {_PIXEL_LABELS.get(pixel, pixel)}"


def _query(stop: Event, key: str, width: int, height: int) -> dict | None:
    try:
        devices = discover(cancel=stop, size=(key, width, height))
    except (CancelledError, TimeoutError, RuntimeError):
        return None
    return devices[0] if devices else {}


class CaptureModes(QObject):
    choicesChanged = Signal()
    changed = Signal()
    stateChanged = Signal()

    def __init__(self, tasks: Tasks, parent: QObject):
        super().__init__(parent)
        self._tasks = tasks
        self._query: Event | None = None
        self._error = ""
        self._device: dict = {}
        self._saved: dict | None = None
        self._extra: dict = {}
        self._choices: list[dict] = []
        self.selected: dict = {}
        self._index = 0

    @property
    def valid(self) -> bool:
        return self._index >= 0 and self._query is None

    @Property(bool, notify=changed)
    def retained(self) -> bool:
        return self._saved is not None and self.selected == self._saved

    @Property(str, notify=changed)
    def retainedLabel(self) -> str:
        return _mode_label(self.selected) if self.retained and self.selected else ""

    @Property(bool, notify=stateChanged)
    def checking(self) -> bool:
        return self._query is not None

    @Property(str, notify=stateChanged)
    def error(self) -> str:
        return self._error

    @Property(bool, notify=changed)
    def customSize(self) -> bool:
        return bool(self._device.get("customSize"))

    @Property(bool, notify=changed)
    def customRate(self) -> bool:
        return bool(self.selected and self._index > 0 and allows_custom_rate(self._source(), self.selected))

    @Property(list, notify=choicesChanged)
    def labels(self) -> list[str]:
        return [_mode_label(mode) for mode in self._choices]

    @Property(int, notify=changed)
    def index(self) -> int:
        return self._index

    def _source(self) -> dict:
        return self._extra if self._extra and supports_mode(self._extra, self.selected) else self._device

    def bind(self, device: dict, *, saved: dict | None) -> None:
        self.cancel()
        self._saved = saved
        self._device, self._extra = device, {}
        self._select(self.selected)
        # Revalidate a saved Linux resolution not sampled by normal enumeration.
        if self._index < 0 and self.customSize:
            self._probe(self.selected["width"], self.selected["height"], restore=True)

    def _select(self, mode: dict) -> None:
        self.selected = mode
        choices = self._device.get("modes", []) + self._extra.get("modes", [])
        if not mode:
            self._index = 0
        elif mode in choices:
            self._index = choices.index(mode) + 1
        elif self._device and supports_mode(self._source(), mode):
            choices.append(mode)
            self._index = len(choices)
        else:
            self._index = -1
        if self._choices != choices:
            self._choices = choices
            self.choicesChanged.emit()
        self.changed.emit()

    @Slot()
    def cancel(self) -> None:
        if self._query:
            self._query.set()
            self._query = None
        self._error = ""
        self.stateChanged.emit()

    @Slot(int)
    def choose(self, index: int) -> None:
        if 0 <= index <= len(self._choices):
            self.cancel()
            self._select(self._choices[index - 1] if index else {})

    @Slot(str)
    def setRate(self, value: str) -> None:
        if not self.customRate or self.checking:
            return
        value = value.strip().replace(",", ".")
        if re.fullmatch(r"[0-9]{1,9}(?:[./][0-9]{1,9})?", value):
            try:
                fps = Fraction(value)
            except ZeroDivisionError:
                fps = Fraction(0)
            candidate = self.selected | dict(fpsNumerator=fps.numerator, fpsDenominator=fps.denominator)
            if 0 < fps <= 60 and supports_mode(self._source(), candidate):
                self.cancel()
                self._select(candidate)
                return
        self._error = "rate"
        self.stateChanged.emit()

    @Slot(int, int)
    def setSize(self, width: int, height: int) -> None:
        if not self.customSize or self.checking:
            return
        if not valid_size(width, height):
            self._error = "size"
            self.stateChanged.emit()
            return
        matches = [m for m in self._choices if (m["width"], m["height"]) == (width, height)]
        if matches:
            self.cancel()
            self._select(automatic(matches) or matches[0])
        else:
            self._probe(width, height, restore=False)

    def _probe(self, width: int, height: int, *, restore: bool) -> None:
        key = self._device["id"]

        def finish(device: dict | None) -> None:
            self._query = None
            if device and device["modes"]:
                self._extra = device
                modes = device["modes"]
                self._select(self.selected if restore else automatic(modes) or modes[0])
            else:
                self._error = "failed" if device is None else "size"
            self.stateChanged.emit()

        self._error = ""
        self._query = self._tasks.start(lambda stop: _query(stop, key, width, height), finish)
        self.stateChanged.emit()
