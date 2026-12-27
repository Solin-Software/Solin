"""Expose only actions that apply to the current playback from outside the workspace."""

from PySide6.QtCore import QObject, Slot

from solin.platform.media_controls import MediaControls, MediaState

from .controller import ProfileController
from .session import ProfileSession


class ProfileMediaControls(QObject):
    def __init__(self, profiles: ProfileController, controls: MediaControls):
        super().__init__(controls)
        self._profiles = profiles
        self._controls = controls
        self._session: ProfileSession | None = None
        profiles.sessionChanged.connect(self._bind)
        controls.requested.connect(self._execute)
        self._bind()

    @Slot()
    def _bind(self) -> None:
        if self._session:
            self._session.commands.availabilityChanged.disconnect(self._publish)
            self._session.player.stateChanged.disconnect(self._publish)
        self._session = self._profiles.property("session")
        if self._session:
            self._session.commands.availabilityChanged.connect(self._publish)
            self._session.player.stateChanged.connect(self._publish)
        self._publish()

    def _state(self) -> MediaState:
        if not self._session:
            return MediaState()
        player = self._session.player.service
        if not player.has_source or player.selecting:
            return MediaState()
        # The in-app skip commands wrap. Shell buttons require an actual neighbor.
        candidates = ["toggle"]
        if player.index > 0:
            candidates.append("previous")
        if 0 <= player.index < len(player.tracks) - 1:
            candidates.append("next")
        enabled = frozenset(key for key in candidates if self._session.commands.can_execute(key))
        return MediaState(enabled, player.timed and player.playing)

    @Slot()
    def _publish(self) -> None:
        self._controls.publish(self._state())

    @Slot(str)
    def _execute(self, key: str) -> None:
        if self._session and key in self._state().enabled:
            self._session.commands.execute(key)
