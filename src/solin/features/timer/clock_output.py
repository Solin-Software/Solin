"""Profile-scoped clock settings, explicit activation and display routing."""

from PySide6.QtCore import Property, QLocale, QObject, Signal, Slot
from PySide6.QtGui import QWindow

from ..monitors.presenter import Monitors
from ..profiles.preferences import Preferences
from . import commands as cmd
from .clock_face import clock_face, digit_family
from .hand_alert import TimerHandAlert
from .models import ClockConfig
from .pacing_models import PacingMode
from .service import Timers
from .snapshots import Reading

_MAX_HAND_ROWS = 7


class ClockOutput(QObject):
    changed = Signal()
    routesChanged = Signal()
    handAlertsAvailableChanged = Signal()
    manualHandChanged = Signal()
    handAlertChanged = Signal()
    faceChanged = Signal()
    scaleChanged = Signal()
    takeoverRequested = Signal(str, str)

    def __init__(self, timers: Timers, monitors: Monitors, preferences: Preferences, parent: QObject):
        super().__init__(parent)
        self._timers = timers
        self._monitors = monitors
        self._preferences = preferences
        self._locale = self._language()
        self._armed = False
        self._floating = False
        self._preview = False
        self._display_scale = self._saved_scale()
        self._active = False
        self._preview_face: dict[str, object] = {}
        self._mounted = False
        self._closed = False
        self._remote_hand_available = False
        self._hand_alerts_available = self._has_hand_destination()
        self._manual_hand = False
        self._queues: dict[object, tuple[str, ...]] = {}
        self._hand_alert = TimerHandAlert()
        self._error = ""
        self._pending: cmd.SetVisible | cmd.SetClock | cmd.SetPacing | None = None
        self._face: dict[str, object] = {}
        timers.saved.connect(self._saved)
        timers.changed.connect(self.changed)
        timers.parts.tick.connect(self._tick)
        preferences.languageChanged.connect(self._language_changed)
        monitors.changed.connect(self._reroute)

    def _language(self) -> QLocale:
        code = self._preferences.data.options.language
        return QLocale(code) if code else QLocale.system()

    @Slot()
    def _language_changed(self) -> None:
        self._locale = self._language()
        if self._active and (reading := self._timers.parts.sample()):
            self._tick(reading)

    @Property(bool, notify=changed)
    def canToggle(self) -> bool:
        return not self._closed and self._timers.plan is not None and not self._timers.busy

    @Property(dict, notify=changed)
    def config(self) -> dict[str, object]:
        plan = self._timers.plan
        return (plan.clock if plan else ClockConfig()).to_dict()

    @Property(str, notify=changed)
    def pacing(self) -> str:
        plan = self._timers.plan
        return plan.pacing.mode.value if plan else PacingMode.OFF.value

    @Property(str, notify=changed)
    def error(self) -> str:
        return self._error

    def _submit(self, command: cmd.SetVisible | cmd.SetClock | cmd.SetPacing) -> None:
        if self._closed or self._pending:
            return
        self._error = ""
        self._pending = command
        if not self._timers.execute(command):
            self._saved(False)

    @Slot(bool)
    def _saved(self, success: bool) -> None:
        command, self._pending = self._pending, None
        if self._closed:
            return
        self._show_scale(self._saved_scale())
        if not command:
            return
        if not success:
            self._error = "save"
        if isinstance(command, cmd.SetVisible) and command.visible:
            self._armed = success
            self._reroute()
        self.changed.emit()

    @Property(int, notify=scaleChanged)
    def displayScale(self) -> int:
        return self._display_scale

    def _saved_scale(self) -> int:
        plan = self._timers.plan
        return (plan.clock if plan else ClockConfig()).text_scale_pct

    def _show_scale(self, percent: int) -> None:
        if self._display_scale != percent:
            self._display_scale = percent
            self.scaleChanged.emit()

    @Slot(int)
    def previewScale(self, percent: int) -> None:
        if self._preview and self.canToggle and 10 <= percent <= 100:
            self._show_scale(percent)

    @Slot(int)
    def commitScale(self, percent: int) -> None:
        plan = self._timers.plan
        if not self._preview or not self.canToggle or not plan or not 10 <= percent <= 100:
            return
        self._show_scale(percent)
        if percent != plan.clock.text_scale_pct:
            # Retain the live scale until the worker confirms or rejects the write.
            self._submit(cmd.SetClock("text_scale_pct", percent))

    @Slot(str, "QVariant")
    def setClock(self, key: str, value: object) -> None:
        # QVariant can carry whole QML numbers as doubles.
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        if isinstance(value, (str, bool, int)):
            self._submit(cmd.SetClock(key, value))

    @Slot(str)
    def setPacing(self, mode: str) -> None:
        if mode in PacingMode:
            self._submit(cmd.SetPacing(PacingMode(mode)))

    @Property(list, notify=routesChanged)
    def screens(self) -> list[dict[str, object]]:
        return self._monitors.screen_rows()

    @Property(bool, notify=routesChanged)
    def floating(self) -> bool:
        return self._floating

    @Property(bool, notify=routesChanged)
    def projecting(self) -> bool:
        return self._armed

    @Property(bool, notify=routesChanged)
    def showing(self) -> bool:
        return self._floating or self._armed

    def _has_hand_destination(self) -> bool:
        return not self._closed and (
            self._remote_hand_available or self._floating or bool(self._monitors.handles_for("timer"))
        )

    def set_remote_hand_available(self, available: bool) -> None:
        """Accept the effective remote timer policy without activating a speaker window."""
        if not self._closed and self._remote_hand_available != available:
            self._remote_hand_available = available
            self._sync_hand_destination()

    def _sync_hand_destination(self) -> None:
        available = self._has_hand_destination()
        if available == self._hand_alerts_available:
            return
        self._hand_alerts_available = available
        if not available:
            self._queues.clear()
            self._publish_hands((), manual=False)
        self.handAlertsAvailableChanged.emit()

    @Property(bool, notify=handAlertsAvailableChanged)
    def handAlertsAvailable(self) -> bool:
        return self._hand_alerts_available

    @Property(bool, notify=manualHandChanged)
    def manualHandRaised(self) -> bool:
        return self._manual_hand

    @Slot(bool)
    def setManualHand(self, raised: bool) -> None:
        if self._hand_alerts_available and not self._preferences.frozen:
            self._publish_hands(self._hand_alert.names, manual=raised)

    @property
    def hand_alert(self) -> TimerHandAlert:
        return self._hand_alert

    @Property(dict, notify=handAlertChanged)
    def handAlert(self) -> dict[str, object]:
        """Only the speaker window needs a bounded prefix of the queue."""
        if names := self._hand_alert.names:
            return {"count": len(names), "names": list(names[:_MAX_HAND_ROWS])}
        return {"manual": True} if self._hand_alert.manual else {}

    def set_hand_names(self, names: tuple[str, ...], *, owner: object) -> None:
        """Each source can retire its queue independently of the others and the manual alert."""
        if not self._hand_alerts_available:
            return
        if names:
            self._queues[owner] = names
        else:
            self._queues.pop(owner, None)
        merged = tuple(name for queue in self._queues.values() for name in queue)
        self._publish_hands(merged, manual=self._manual_hand)

    def _publish_hands(self, names: tuple[str, ...], *, manual: bool) -> None:
        manual_changed = manual != self._manual_hand
        self._manual_hand = manual
        alert = TimerHandAlert(names=names) if names else TimerHandAlert(manual=manual)
        if alert != self._hand_alert:
            self._hand_alert = alert
            self.handAlertChanged.emit()
        if manual_changed:
            self.manualHandChanged.emit()

    @Property(list, notify=routesChanged)
    def handles(self) -> list[str]:
        return self._handles()

    def _handles(self) -> list[str]:
        handles = self._monitors.handles_for("timer") if self._armed else []
        if self._floating:
            handles.append("floating")
        return handles

    @Slot()
    def toggle(self) -> None:
        if not self.canToggle:
            return
        if self.showing:
            self.setFloating(False)
            self.setProjecting(False)
        elif self._monitors.handles_for("timer"):
            self.setProjecting(True)
        else:
            self.setFloating(True)

    @Slot(bool)
    def setProjecting(self, active: bool) -> None:
        plan = self._timers.plan
        if not self.canToggle or not plan or active == self._armed:
            return
        if active and not self._monitors.handles_for("timer"):
            return
        # An imported or previously saved preference never authorizes cold-start projection.
        if not active or plan.visible:
            # Hide immediately, even if persisting the preference later fails.
            self._armed = active
            self._reroute()
        if plan.visible != active:
            self._submit(cmd.SetVisible(active))
        elif self._error:
            self._error = ""
            self.changed.emit()

    @Slot(bool)
    def setFloating(self, active: bool) -> None:
        if self._closed or self._floating == active or (active and not self._timers.plan):
            return
        self._floating = active
        self._reroute()

    @Slot(str, bool)
    def reserve(self, handle: str, active: bool) -> None:
        if self._closed:
            return
        if active:
            for display in self._monitors.screen_rows():
                if display["handle"] == handle and display["owner"] == "media":
                    self.takeoverRequested.emit(handle, str(display["name"]))
                    return
        self._assign(handle, "timer" if active else "off", "off" if active else "timer")

    @Slot(str)
    def confirmTakeover(self, handle: str) -> None:
        if not self._closed:
            self._assign(handle, "timer", "media")

    def _assign(self, handle: str, owner: str, expected: str) -> None:
        accepted = self._monitors.assign(handle, owner, replace=expected)
        self._error = "" if accepted else "assignment"
        self.changed.emit()

    @Slot(str, QObject, result=bool)
    def present(self, handle: str, window: QObject) -> bool:
        return (
            isinstance(window, QWindow)
            and handle in self._handles()
            and self._monitors.present_clock(handle, window)
        )

    @Slot(str)
    def reportFailure(self, handle: str) -> None:
        if handle in self._handles():
            self._error = "output"
            self.changed.emit()

    @Slot()
    def _reroute(self) -> None:
        if self._error == "output":
            self._error = ""
            self.changed.emit()
        # Keep intent on unplug, but release it after the last reservation is reassigned.
        if not any(owner == "timer" for _, owner in self._preferences.data.monitor_allocations):
            self._armed = False
        self._sync_hand_destination()
        self._sync_demand()
        self.routesChanged.emit()

    @Property(str, constant=True)
    def digitFamily(self) -> str:
        return digit_family()

    @Property(dict, notify=faceChanged)
    def face(self) -> dict[str, object]:
        return self._face

    @Property(dict, notify=faceChanged)
    def preview(self) -> dict[str, object]:
        return self._preview_face

    @Slot(bool)
    def setMounted(self, mounted: bool) -> None:
        self._mounted = mounted
        self._sync_demand()

    @Slot(bool)
    def setPreviewing(self, preview: bool) -> None:
        self._preview = preview
        if not preview and not self._pending:
            self._show_scale(self._saved_scale())
        self._sync_demand()
        if preview and self._active and (reading := self._timers.parts.sample()):
            self._tick(reading)

    def _sync_demand(self) -> None:
        self._active = not self._closed and (self._preview or (self._mounted and bool(self._handles())))
        self._timers.parts.set_demand("clock-output", self._active)

    @Slot(object)
    def _tick(self, reading: Reading) -> None:
        plan = self._timers.plan
        if not self._active or not plan:
            return
        face = clock_face(reading.timer, plan.clock, self._locale)
        preview = clock_face(reading.timer, plan.clock, self._locale, preview=True) if self._preview else {}
        if face != self._face or preview != self._preview_face:
            self._face, self._preview_face = face, preview
            self.faceChanged.emit()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._armed = self._floating = False
        self._reroute()
        self.changed.emit()
