"""Profile lifetime and wiring for incoming commands and outgoing event rules."""

from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Slot

from .editor import AutomationEditor
from .events import AutomationEvents
from .input import ControlInput
from .model import Automation
from .output import ActionOutput
from .targets import ControlTargets

if TYPE_CHECKING:
    from ..obs.presenter import ObsStudio
    from ..playback.service import PlaybackService
    from ..profiles.preferences import Preferences
    from ..zoom.presenter import ZoomAutomation


class Automations(QObject):
    def __init__(
        self,
        parent: QObject,
        *,
        preferences: "Preferences",
        targets: ControlTargets,
        player: "PlaybackService",
        zoom: "ZoomAutomation | None",
        obs: "ObsStudio",
    ):
        super().__init__(parent)
        self._preferences = preferences
        self._targets = targets
        self._controls = ControlInput(self, available=targets.available)
        self._controls.triggered.connect(targets.execute)
        self._output = ActionOutput(self)
        self.tasks = self._output.tasks
        self._events = AutomationEvents(self, player=player, zoom=zoom)
        self._events.event.connect(self._output.dispatch)
        self._events.obsActiveChanged.connect(obs.set_media_active)
        self._configured: Automation | None = None
        preferences.automationChanged.connect(self._configure)
        targets.changed.connect(self._configure_inputs)
        self._configure()
        self.editor = AutomationEditor(
            self, preferences=preferences, controls=self._controls, output=self._output, targets=targets
        )

    @Slot()
    def _configure_inputs(self) -> None:
        data = self._preferences.data.automation
        self._controls.configure(data.bindings, data.background)

    @Slot()
    def _configure(self) -> None:
        data = self._preferences.data.automation
        previous = self._configured
        self._configured = data
        if previous is None or previous.bindings != data.bindings or previous.background != data.background:
            self._configure_inputs()
        # Imported mappings may have both directions bound to the same chord.
        rules = data.executable_rules
        self._output.configure(rules, data.enabled)
        self._events.configure(rules, data.enabled)

    def start(self) -> None:
        self._output.start()
        self._events.start()

    def freeze(self, frozen: bool) -> None:
        self._targets.freeze(frozen)
        self._controls.freeze(frozen)
        self._output.freeze(frozen)
        self._events.freeze(frozen)

    def close(self) -> None:
        self._events.shutdown()
        self._controls.shutdown()
        self._output.close()

    def shutdown(self) -> None:
        self.close()
        self._output.shutdown()
