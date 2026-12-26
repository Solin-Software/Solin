"""Edit immutable profile mappings by row ID. Only the preference store publishes changes."""

import sys
from dataclasses import asdict, replace
from typing import TYPE_CHECKING
from uuid import uuid4

from PySide6.QtCore import Property, QObject, Signal, Slot

from .actions import FIXED_CONTROL_ACTIONS, SCENE_NEXT, SCENE_OUTPUTS, SCENE_PREVIOUS, scene_step_action
from .model import Automation, Binding, Rule, available_events

if TYPE_CHECKING:
    from ..profiles.preferences import Preferences
    from .input import ControlInput
    from .output import ActionOutput
    from .targets import ControlTargets


def _edit[T: (Binding, Rule)](rows: tuple[T, ...], key: str, value: T | None) -> tuple[T, ...]:
    if not key and value is not None:
        return (*rows, value)
    for index, row in enumerate(rows):
        if row.id == key:
            replacement = () if value is None else (value,)
            return rows[:index] + replacement + rows[index + 1 :]
    raise ValueError("Unknown automation row")


class AutomationEditor(QObject):
    changed = Signal()

    def __init__(
        self,
        parent: QObject,
        *,
        preferences: "Preferences",
        controls: "ControlInput",
        output: "ActionOutput",
        targets: "ControlTargets",
    ):
        super().__init__(parent)
        self._preferences = preferences
        self._controls = controls
        self._output = output
        self._targets = targets
        self._failures: dict[str, str] = {}
        self._preferences.automationChanged.connect(self.changed)
        controls.statusChanged.connect(self.changed)
        targets.changed.connect(self.changed)
        output.failed.connect(self._failed)

    @property
    def _data(self) -> Automation:
        return self._preferences.data.automation

    @Property(QObject, constant=True)
    def controls(self) -> "ControlInput":
        return self._controls

    @Property(QObject, constant=True)
    def output(self) -> "ActionOutput":
        return self._output

    @Property(bool, constant=True)
    def windows(self) -> bool:
        return sys.platform == "win32"

    @Property(bool, notify=changed)
    def background(self) -> bool:
        return self._data.background

    @Property(bool, notify=changed)
    def enabled(self) -> bool:
        return self._data.enabled

    @Slot(bool)
    def setBackground(self, value: bool) -> None:
        self._preferences.set_automation(replace(self._data, background=value))

    @Slot(bool)
    def setEnabled(self, value: bool) -> None:
        self._preferences.set_automation(replace(self._data, enabled=value))

    @Property(list, constant=True)
    def actions(self) -> list[str]:
        return [
            *FIXED_CONTROL_ACTIONS,
            *(
                scene_step_action(kind, output)
                for output in SCENE_OUTPUTS
                for kind in (SCENE_PREVIOUS, SCENE_NEXT)
            ),
        ]

    @Property(list, notify=changed)
    def scenes(self) -> list[dict[str, str]]:
        return self._targets.scenes()

    @Property(list, constant=True)
    def events(self) -> list[str]:
        return list(available_events(sys.platform))

    @Property(list, notify=changed)
    def bindings(self) -> list[dict]:
        return [
            {
                **asdict(row),
                "status": self._controls.status(row.id)
                if self._targets.available(row.action)
                else "unavailable",
            }
            for row in self._data.bindings
        ]

    @Property(list, notify=changed)
    def rules(self) -> list[dict]:
        executable = set(self._data.executable_rules)
        return [
            {
                **asdict(row),
                "status": "loop" if row.enabled and row not in executable else self._failures.get(row.id, ""),
            }
            for row in self._data.rules
        ]

    @Slot(str, str)
    def _failed(self, key: str, error: str) -> None:
        if any(row.id == key for row in self._data.rules) and self._failures.get(key) != error:
            self._failures[key] = error
            self.changed.emit()

    @Slot(str, str, bool, result=str)
    def bindingIssue(self, key: str, sequence: str, enabled: bool) -> str:
        if not self._controls.keys.controlAssignable(sequence):
            return "reserved"
        if enabled and any(b.enabled and b.id != key and b.sequence == sequence for b in self._data.bindings):
            return "duplicate"
        if enabled and any(r.enabled and r.sequence == sequence for r in self._data.rules):
            return "loop"
        return ""

    @Slot(str, str, str, str, str, bool, result=str)
    def ruleIssue(self, key: str, event: str, kind: str, sequence: str, port: str, enabled: bool) -> str:
        if kind == "shortcut":
            if not self._output.accepts(sequence):
                return "unsupported"
            if enabled and any(b.enabled and b.sequence == sequence for b in self._data.bindings):
                return "loop"
        if any(r.id != key and r.destination == (event, kind, sequence or port) for r in self._data.rules):
            return "duplicate"
        return ""

    @Slot(str, str, str, bool, result=str)
    def saveBinding(self, key: str, action: str, sequence: str, enabled: bool) -> str:
        if not self._targets.available(action) or self.bindingIssue(key, sequence, enabled):
            return ""
        try:
            value = Binding(key or uuid4().hex, action, sequence, enabled)
            changed = replace(self._data, bindings=_edit(self._data.bindings, key, value))
        except ValueError:
            return ""
        return value.id if self._save(changed, key) else ""

    @Slot(str, str, str, str, bool, str, bool, result=str)
    def saveRule(
        self, key: str, event: str, kind: str, sequence: str, relay_on: bool, port: str, enabled: bool
    ) -> str:
        if event not in available_events(sys.platform) or self.ruleIssue(
            key, event, kind, sequence, port, enabled
        ):
            return ""
        try:
            value = Rule(key or uuid4().hex, event, sequence, enabled, kind, relay_on, port)
            changed = replace(self._data, rules=_edit(self._data.rules, key, value))
        except ValueError:
            return ""
        return value.id if self._save(changed, key) else ""

    def _save(self, changed: Automation, key: str) -> bool:
        if self._preferences.frozen:
            return False
        if changed.rules != self._data.rules:
            self._failures.pop(key, None)
        return self._preferences.set_automation(changed) or changed == self._data

    @Slot(bool, str, result=bool)
    def remove(self, incoming: bool, key: str) -> bool:
        try:
            if incoming:
                value = replace(self._data, bindings=_edit(self._data.bindings, key, None))
            else:
                value = replace(self._data, rules=_edit(self._data.rules, key, None))
        except ValueError:
            return False
        return self._save(value, key)

    @Slot(bool, str, bool, result=bool)
    def setRowEnabled(self, incoming: bool, key: str, enabled: bool) -> bool:
        if incoming:
            for binding in self._data.bindings:
                if binding.id == key:
                    if enabled and self.bindingIssue(key, binding.sequence, True):
                        return False
                    rows = _edit(self._data.bindings, key, replace(binding, enabled=enabled))
                    return self._save(replace(self._data, bindings=rows), key)
        else:
            for rule in self._data.rules:
                if rule.id == key:
                    if enabled and self.ruleIssue(
                        key, rule.event, rule.kind, rule.sequence, rule.relay_port, True
                    ):
                        return False
                    rules = _edit(self._data.rules, key, replace(rule, enabled=enabled))
                    return self._save(replace(self._data, rules=rules), key)
        return False
