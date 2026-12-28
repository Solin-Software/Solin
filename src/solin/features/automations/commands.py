"""One command target per profile, shared by all input devices on the session thread."""

from math import isfinite
from typing import TYPE_CHECKING

from PySide6.QtCore import Property, QObject, Signal, Slot

from .actions import MEDIA_COMMANDS

if TYPE_CHECKING:
    from ..browser.presenter import Browser
    from ..playback.presenter import Playback


class MediaCommands(QObject):
    availabilityChanged = Signal()

    def __init__(self, player: "Playback", parent: QObject):
        super().__init__(parent)
        self._player = player.service
        self._browser: Browser | None = None
        self._frozen = False
        self._player.controlsChanged.connect(self.availabilityChanged)
        self._player.trackChanged.connect(self.availabilityChanged)
        self._player.selectionChanged.connect(self.availabilityChanged)

    def bind_browser(self, browser: "Browser") -> None:
        # The first frame may still be pending. Never instantiate the browser for Stop.
        self._browser = browser
        browser.pinChanged.connect(self.availabilityChanged)

    def freeze(self, frozen: bool) -> None:
        if self._frozen != frozen:
            self._frozen = frozen
            self.availabilityChanged.emit()

    @property
    def _active(self) -> bool:
        return not self._frozen and not self._player.retiring

    @property
    def _audio_enabled(self) -> bool:
        return self._active and (not self._player.has_session or self._player.timed)

    def can_execute(self, key: str, *, notify: bool = False) -> bool:
        player = self._player
        if not self._active or key not in MEDIA_COMMANDS:
            return False
        match key:
            case "toggle":
                return player.timed and not player.transport_blocked
            case "previous" | "next":
                return (player.timed or len(player.tracks) > 1) and player.allow_manual_projection_change(
                    notify=notify
                )
            case "stop":
                return bool(
                    player.has_session or player.selecting or (self._browser and self._browser.pinned)
                )
            case _:
                return self._audio_enabled

    @Property(list, notify=availabilityChanged)
    def availableCommands(self) -> list[str]:
        return [key for key in MEDIA_COMMANDS if self.can_execute(key)]

    @Slot(str, result=bool)
    def execute(self, key: str) -> bool:
        """Report admission, independent of asynchronous transport completion."""
        if key == "stop":
            return self.stop(close_session=False)
        if not self.can_execute(key, notify=True):
            return False
        player = self._player
        match key:
            case "toggle":
                player.toggle(player.index)
            case "previous" | "next":
                player.skip(1 if key == "next" else -1)
            case "mute":
                player.toggle_mute()
            case "up" | "down":
                player.adjust_volume(player.volume + (0.05 if key == "up" else -0.05))
        return True

    def stop(self, *, close_session: bool) -> bool:
        if not self.can_execute("stop"):
            return False
        if self._browser and self._browser.pinned:
            self._browser.stop()
        if close_session:
            self._player.close_session()
        else:
            self._player.stop()
        return True

    @Slot(float, result=bool)
    def adjustVolume(self, value: float) -> bool:
        if not self._audio_enabled or not isfinite(value):
            return False
        self._player.adjust_volume(value)
        return True
