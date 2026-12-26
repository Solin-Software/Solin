"""One prepared program take. The caller owns preparation and presentation."""

from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot

from solin.core.cameras.ptz import binding_from_record, preset_from_record
from solin.core.cameras.ptz.engine import PtzExecutor, PtzRecallResult

from .composition import ptz_cameras


@dataclass(frozen=True, slots=True)
class Target:
    camera: dict
    preset: dict
    timeout: int
    required: bool


def _targets(document: dict, scene: dict) -> tuple[dict[str, Target], bool]:
    """Detached assignments remain editable but can never dispatch a command."""
    actions = scene.get("entryActions", [])
    cameras = ptz_cameras(document["scenes"], document["cameras"], scene["layers"])
    presets = {p["id"]: (c, p) for c in cameras for p in c.get("presets", [])}
    selected: dict[str, Target] = {}
    allowed = True
    for action in actions:
        required = action["onTimeout"] != "take_anyway"
        pair = presets.get(action["presetId"])
        if not pair or pair[0]["id"] in selected:
            allowed &= not required
            continue
        camera, preset = pair
        selected[camera["id"]] = Target(camera, preset, action["timeoutMs"], required)
    return selected, allowed


class ProgramTake(QObject):
    """Bound each wait independently, even if a transport never returns."""

    _completed = Signal(str)

    def __init__(self, document: dict, scene: dict, done: Callable[[bool], None], parent: QObject):
        super().__init__(parent)
        self._done: Callable[[bool], None] | None = done
        self.targets, self._allowed = _targets(document, scene)
        self._executor: PtzExecutor | None = None
        self._requests: dict[str, Future[PtzRecallResult]] = {}
        self._timers: dict[str, QTimer] = {}
        self._completed.connect(self._finish, Qt.ConnectionType.QueuedConnection)
        # A cold executor may be queued behind other profile work. Include that
        # time in each action's budget and never dispatch after its deadline.
        for key, target in self.targets.items():
            timer = QTimer(self, singleShot=True, timerType=Qt.TimerType.PreciseTimer)
            timer.timeout.connect(lambda camera=key: self._finish(camera))
            self._timers[key] = timer
            timer.start(target.timeout)

    def start(self, executor: PtzExecutor | None) -> None:
        self._executor = executor
        for key, timer in tuple(self._timers.items()):
            target = self.targets[key]
            remaining = min(timer.remainingTime(), target.timeout)
            if not executor or remaining <= 0:
                self._finish(key)
                continue
            try:
                future = executor.recall(
                    camera_source_id=key,
                    binding=binding_from_record(target.camera["ptz"]),
                    preset=preset_from_record(key, target.preset),
                    timeout_ms=remaining,
                )
            except (RuntimeError, TypeError, ValueError):
                self._finish(key)
                continue
            self._requests[key] = future
            future.add_done_callback(lambda _, camera=key: self._deliver(camera))
        self._check_done()

    def _deliver(self, key: str) -> None:
        if self._done:
            self._completed.emit(key)

    @Slot(str)
    def _finish(self, key: str) -> None:
        timer = self._timers.pop(key, None)
        if timer is None:
            return
        timer.stop()
        target = self.targets[key]
        future = self._requests.pop(key, None)
        result = None
        if future and future.done():
            try:
                result = future.result()
            except Exception:  # noqa: BLE001 - transport errors may contain credentials.
                result = None
        elif future and self._executor:
            self._executor.cancel(future)
        if target.required and not (
            isinstance(result, PtzRecallResult)
            and result.succeeded
            and result.camera_source_id == key
            and result.preset_id == target.preset["id"]
        ):
            self._allowed = False
        self._check_done()

    def _check_done(self) -> None:
        if not self._timers and self._done:
            done, self._done = self._done, None
            done(self._allowed)

    def cancel(self) -> None:
        self._done = None
        for timer in self._timers.values():
            timer.stop()
        self._timers.clear()
        if self._executor:
            for future in self._requests.values():
                self._executor.cancel(future)
        self._requests.clear()
        self.deleteLater()
