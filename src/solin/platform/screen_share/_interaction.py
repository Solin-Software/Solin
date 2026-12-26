"""Bounded observation of the new share dialog and its native click recipient."""

import logging
import threading
import time
from collections.abc import Callable, Iterator
from math import dist

from ._contract import Cancelled, Chord, Desktop, Point, Window

log = logging.getLogger(__name__)
_DETECTION_TIMEOUT = 5.0
_INTERACTION_DELAY = 0.550
_READY_TIMEOUT = 2.0
_READY_SAMPLES = 3
_CONFIRMATION_TIMEOUTS = (0.450, 1.100)
_POLL_INTERVAL = 0.050
_MOVEMENT_INTERVAL = 0.025
_MOVEMENT_THRESHOLD = 80


class _Movement:
    def __init__(self, desktop: Desktop, warning: Callable[[], None]) -> None:
        self._desktop = desktop
        self._warning = warning
        self._baseline = desktop.cursor()

    def check(self, target: Point | None = None) -> None:
        if self._baseline is None:
            return
        try:
            current = self._desktop.cursor()
        except Exception:  # noqa: BLE001 - a native cursor probe is advisory
            log.debug("Mouse monitoring unavailable", exc_info=True)
            self._baseline = None
            return
        if current is None or dist(self._baseline, current) <= _MOVEMENT_THRESHOLD:
            return
        if target is not None and dist(target, current) <= _MOVEMENT_THRESHOLD:
            return
        self._baseline = None
        try:
            self._warning()
        except Exception:  # noqa: BLE001 - notification receivers can disappear during shutdown
            log.debug("Mouse warning callback failed", exc_info=True)

    def wait(self, seconds: float, cancelled: Callable[[], bool] | None = None) -> bool:
        end = time.monotonic() + seconds
        while (remaining := end - time.monotonic()) > 0:
            time.sleep(min(remaining, _MOVEMENT_INTERVAL) if self._baseline or cancelled else remaining)
            if cancelled and cancelled():
                return False
            self.check()
        return True

    def click(self, target: Point, cancelled: Cancelled) -> bool:
        if self._baseline is None:
            return self._desktop.double_click(target, cancelled)
        # XTest dispatches both clicks in one blocking command.
        stop = threading.Event()

        def watch() -> None:
            while not stop.wait(_MOVEMENT_INTERVAL) and self._baseline is not None:
                self.check(target)

        thread = threading.Thread(target=watch, name="share-mouse-watch")
        thread.start()
        try:
            return self._desktop.double_click(target, cancelled)
        finally:
            stop.set()
            thread.join()
            self.check(target)


class Interaction:
    def __init__(
        self,
        desktop: Desktop,
        target: Point,
        warning: Callable[[], None],
        cancelled: Cancelled,
    ) -> None:
        self._desktop = desktop
        self._target = target
        self._cancelled = cancelled
        self._movement = _Movement(desktop, warning)

    def start(self, chord: Chord, initial: dict[int, Window], *, detect: bool) -> bool:
        if self._cancelled() or not self._desktop.send(chord, self._cancelled):
            return False
        if not detect:
            return (
                self._movement.wait(_INTERACTION_DELAY, self._cancelled)
                and not self._cancelled()
                and self._movement.click(self._target, self._cancelled)
            )

        dialog = self._detect(initial)
        if dialog is None:
            if self._cancelled():
                return False
            log.warning("Could not identify a new Zoom dialog at the share target")
            return False
        if not self._movement.wait(_INTERACTION_DELAY, self._cancelled):
            return False
        if not self._ready(dialog):
            if self._cancelled():
                return False
            log.warning("Zoom share target did not become stable")
            return False
        for timeout in _CONFIRMATION_TIMEOUTS:
            self._movement.check()
            if (
                self._cancelled()
                or self._owns_target(dialog) is not True
                or self._cancelled()
                or not self._movement.click(self._target, self._cancelled)
            ):
                return False
            # A dispatched click may have started sharing even during shutdown.
            for _ in self._samples(timeout, confirming=True):
                windows = self._desktop.windows()
                if windows is None:
                    return False
                if dialog.handle not in windows:
                    return True
                if windows[dialog.handle].pid != dialog.pid:
                    return False
        log.warning("Zoom share dialog remained open after retry")
        return False

    def _samples(self, timeout: float, *, confirming: bool = False) -> Iterator[None]:
        end = time.monotonic() + timeout
        while confirming or not self._cancelled():
            yield
            remaining = end - time.monotonic()
            if remaining <= 0:
                return
            if not self._movement.wait(
                min(_POLL_INTERVAL, remaining), None if confirming else self._cancelled
            ):
                return

    def _detect(self, initial: dict[int, Window]) -> Window | None:
        for _ in self._samples(_DETECTION_TIMEOUT):
            self._movement.check()
            windows = self._desktop.windows()
            if windows is None:
                return None
            matches: list[Window] = []
            for handle, window in windows.items():
                if handle in initial or not window.candidate(self._target):
                    continue
                owned = self._desktop.owns(window, self._target)
                if owned is None:
                    return None
                if owned:
                    matches.append(window)
            if matches:
                # Accessibility identifies a PID, which may own several overlapping surfaces.
                return min(matches, key=lambda window: (window.area, window.handle))
        return None

    def _owns_target(self, dialog: Window) -> bool | None:
        windows = self._desktop.windows()
        current = windows.get(dialog.handle) if windows is not None else None
        if current is None or current.pid != dialog.pid or not current.candidate(self._target):
            return None
        return self._desktop.owns(current, self._target)

    def _ready(self, dialog: Window) -> bool:
        consecutive = 0
        for _ in self._samples(_READY_TIMEOUT):
            owned = self._owns_target(dialog)
            if owned is None:
                return False
            consecutive = consecutive + 1 if owned else 0
            if consecutive >= _READY_SAMPLES:
                return True
        return False
