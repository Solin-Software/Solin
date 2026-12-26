"""Per-profile event output. The GUI schedules work, one FIFO worker touches the desktop."""

import logging
import sys
from collections import deque
from collections.abc import Callable
from functools import partial
from threading import Event

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot

from solin.core.tasks import Tasks
from solin.platform import shortcut_output, usb_relay

from .model import Rule, available_events
from .shortcuts import parse_chord

_IDLE_EVENTS = ("media_ended", "video_ended")
_CANCELLED_BY = {"media_started": "media_ended", "video_started": "video_ended"}
_RELAY_DELAY_MS = 1500
_SHORTCUT_GAP_MS = 160
log = logging.getLogger(__name__)


class ActionOutput(QObject):
    """Test results carry a positive request ID and an empty error code on success."""

    portsReady = Signal(list, str, arguments=["ports", "error"])
    testFinished = Signal(int, str, arguments=["requestId", "error"])
    failed = Signal(str, str, arguments=["ruleId", "error"])

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self.tasks = Tasks(self, concurrency=1)
        self._started = self._closed = self._frozen = False
        self._scanning = False
        self._request_id = 0
        self._tests = Event()
        self._rules: dict[Rule, Event] = {}
        self._failures: set[Rule] = set()
        self._pending: dict[Rule, None] = {}
        self._keys: deque[Rule] = deque()
        self._sending = False
        self._gap = QTimer(self, singleShot=True, interval=_SHORTCUT_GAP_MS)
        self._gap.setTimerType(Qt.TimerType.PreciseTimer)
        self._gap.timeout.connect(self._next_key)
        self._handoff = QTimer(self, singleShot=True)
        self._handoff.timeout.connect(self._flush)
        self._delay = QTimer(self, singleShot=True, interval=_RELAY_DELAY_MS)
        self._delay.setTimerType(Qt.TimerType.PreciseTimer)
        self._delay.timeout.connect(self._flush)

    def configure(self, rules: tuple[Rule, ...], enabled: bool) -> None:
        if self._closed:
            return
        # Keep pending work for unchanged rules when editing a different action.
        previous = self._rules
        self._rules = {
            rule: previous.pop(rule, None) or Event() for rule in rules if enabled and rule.enabled
        }
        for rule, cancel in previous.items():
            cancel.set()
            self._failures.discard(rule)
            self._pending.pop(rule, None)
        if not self._pending:
            self._delay.stop()
            self._handoff.stop()
        self._keys = deque(rule for rule in self._keys if rule in self._rules)

    def start(self) -> None:
        if not self._closed and not self._started:
            self._started = True
            self._restore_idle()

    @property
    def _ready(self) -> bool:
        return self._started and not self._closed and not self._frozen

    @Slot(str)
    def dispatch(self, event: str) -> None:
        if not self._ready or not self._rules or event not in available_events(sys.platform):
            return
        if self._pending and (event not in _IDLE_EVENTS or self._handoff.isActive()):
            cancelled = _CANCELLED_BY.get(event)
            self._pending = {rule: None for rule in self._pending if rule.event != cancelled}
            # A video starts with media_started followed synchronously by video_started.
            # Give that second edge one turn to cancel video_ended before changing the lights.
            if event == "media_started" and any(rule.event == "video_ended" for rule in self._pending):
                self._delay.stop()
                self._handoff.start()
            else:
                self._flush()
        handoff = self._handoff.isActive()
        delay = False
        for rule in self._rules:
            if rule.event != event:
                continue
            if handoff:
                self._pending[rule] = None
            elif event in _IDLE_EVENTS and rule.kind == "usb_relay":
                self._pending[rule] = None
                delay = True
            else:
                self._enqueue(rule)
        if delay:
            self._delay.start()
        self._next_key()

    def _flush(self) -> None:
        self._delay.stop()
        self._handoff.stop()
        for rule in self._pending:
            self._enqueue(rule)
        self._pending.clear()
        self._next_key()

    def _enqueue(self, rule: Rule) -> None:
        if rule.kind == "shortcut":
            self._keys.append(rule)
        else:
            self._run(rule)

    def _restore_idle(self) -> None:
        for event in _IDLE_EVENTS:
            for rule in self._rules:
                if rule.event == event and rule.kind == "usb_relay":
                    self._run(rule)

    def _next_key(self) -> None:
        if self._keys and not self._sending and not self._gap.isActive():
            self._sending = True
            self._run(self._keys.popleft())

    def _run(self, rule: Rule) -> None:
        cancel = self._rules[rule]
        shortcut = rule.kind == "shortcut"

        def execute(stop: Event) -> str:
            if cancel.is_set():
                return "cancelled"
            if shortcut:
                return shortcut_output.send(rule.sequence, lambda: cancel.is_set() or stop.is_set())
            return usb_relay.switch(rule.relay_port, rule.relay_on, cancel.is_set)

        def complete(error: str | None) -> None:
            if shortcut:
                self._sending = False
                if self._ready and not cancel.is_set():
                    self._gap.start()
                else:
                    self._next_key()
            if cancel.is_set():
                return
            if error is None:
                error = "send_failed" if shortcut else "write_failed"
            if error:
                log.warning("Automatic action %s failed: %s", rule.id, error)
                self._failures.add(rule)
            elif rule in self._failures:
                self._failures.remove(rule)
            else:
                return
            if self._ready:
                self.failed.emit(rule.id, error)

        self.tasks.start(execute, complete)

    @Slot(str, result=bool)
    def accepts(self, sequence: str) -> bool:
        return parse_chord(sequence) is not None and shortcut_output.accepts(sequence)

    @Slot()
    def refreshPorts(self) -> None:
        if self._ready and not self._scanning:
            self._scanning = True
            self.tasks.start(lambda _: usb_relay.ports(), self._ports_ready)

    def _ports_ready(self, ports: list[usb_relay.Port] | None) -> None:
        self._scanning = False
        rows = [
            {"name": port.name, "description": port.description, "isLcus": port.is_lcus}
            for port in ports or ()
        ]
        self.portsReady.emit(rows, "discovery_failed" if ports is None else "")

    @Slot(str, result=int)
    def testShortcut(self, sequence: str) -> int:
        def send(cancelled: Callable[[], bool]) -> str:
            if parse_chord(sequence) is None:
                return "unsupported"
            return shortcut_output.send(sequence, cancelled)

        return self._test(send, "send_failed")

    @Slot(str, bool, result=int)
    def testRelay(self, port: str, on: bool) -> int:
        return self._test(partial(usb_relay.switch, port, on), "write_failed")

    def _test(self, action: Callable[[Callable[[], bool]], str], fallback: str) -> int:
        if not self._ready:
            return 0
        self._request_id += 1
        cancel = self._tests
        self.tasks.start(
            lambda _: "cancelled" if cancel.is_set() else action(cancel.is_set),
            partial(self._tested, self._request_id, fallback),
        )
        return self._request_id

    def _tested(self, request_id: int, fallback: str, error: str | None) -> None:
        self.testFinished.emit(request_id, fallback if error is None else error)

    def freeze(self, frozen: bool) -> None:
        if self._closed or frozen == self._frozen:
            return
        self._frozen = frozen
        if frozen:
            self._gap.stop()
            self._handoff.stop()
            self._delay.stop()
            self._pending.clear()
            self._keys.clear()
            self._tests.set()
            self._tests = Event()
            for cancel in self._rules.values():
                cancel.set()
            self._rules = {rule: Event() for rule in self._rules}

    def close(self) -> None:
        if not self._closed:
            self.freeze(True)
            self._closed = True
            self.tasks.close()
            if self._started:
                self._restore_idle()

    def shutdown(self) -> None:
        self.close()
        self.tasks.shutdown(cancel_pending=False)
