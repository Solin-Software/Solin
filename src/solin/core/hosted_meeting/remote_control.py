"""The meeting's remote-control page (``/<code>/r``), on the meeting's side (Qt-free).

An approved **remote** device (:class:`~.devices.StaffRole`) controls Solin from any network,
through the hub: the meeting's media and playlists (play, pause, resume, stop), the scenes
(projection and virtual camera) and Program recording, and the Timer (start, stop and reset a
part). Its page talks to the meeting over the staff WebSocket, like the stage and moderator
pages; the spec is ``docs/hosted-meetings-remote.md``.

The meeting does not know Solin's media or scenes: a :class:`RemoteControlHost` (on the Qt
side, ``solin.controllers.meeting_remote_control``) gives it the page's view, carries out
commands and takes the scenes' pictures. The runtime adds what the hub path needs: role
checks, a command rate limit per device, and pictures at most once a minute.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from typing import Any, Protocol

# Commands a device may send: a burst for a few quick taps, then about one a second.
COMMAND_BURST = 8
COMMAND_WINDOW_S = 4.0
# Scene pictures: the page asks every minute while it is visible.
PICTURE_INTERVAL_S = 60.0
# A device asking sooner (a reload, another tab) gets the pictures taken for someone else.
PICTURE_REUSE_S = 50.0
MAX_COMMAND_BYTES = 2048  # a command is a few hundred bytes
# Media thumbnails: the page asks for the ones it lacks, a batch at a time, once per item.
MAX_THUMBNAILS_PER_REQUEST = 24


class RemoteControlHost(Protocol):
    """Solin's side of the remote page; every method is safe to call from the meeting's loop."""

    def view(self) -> dict[str, Any]:
        """The page's state: ``{"media", "scenes", "timer"}``, JSON-ready (parts may be None)."""

    async def command(self, family: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Carry out one command (``family`` media, scenes or timer; ``payload`` the same command
        object the local-network remote sends). Answers ``{"ok": bool, "error": {...} | None}``."""

    async def pictures(self) -> dict[str, str]:
        """A still picture of each scene now: scene id → ``data:image/jpeg;base64,…``."""

    async def thumbnails(self, items: list[dict[str, Any]]) -> dict[str, str]:
        """Small thumbnails of videos and images on the page (``{collectionId, nodeId,
        thumbnailId}`` items): thumbnail id → ``data:image/jpeg;base64,…``."""

    def subscribe(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Call ``callback`` (from any thread) when the view may have changed; returns the
        unsubscribe function."""


class CommandLimiter:
    """At most :data:`COMMAND_BURST` commands per :data:`COMMAND_WINDOW_S` for each device."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._times: dict[str, deque[float]] = {}

    def allow(self, device_id: str) -> bool:
        now = self._clock()
        times = self._times.setdefault(device_id, deque())
        while times and now - times[0] > COMMAND_WINDOW_S:
            times.popleft()
        if len(times) >= COMMAND_BURST:
            return False
        times.append(now)
        if len(self._times) > 1000:
            self._times = {key: value for key, value in self._times.items() if value}
        return True

    def forget(self, device_id: str) -> None:
        self._times.pop(device_id, None)


class PictureCache:
    """The latest scene pictures, shared by every remote device, and when each device last asked."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self.pictures: dict[str, str] = {}
        self.taken_at = float("-inf")
        self._asked: dict[str, float] = {}

    def may_ask(self, device_id: str) -> bool:
        """A device asks at most once per :data:`PICTURE_INTERVAL_S` (with a little slack)."""

        last = self._asked.get(device_id)
        return last is None or self._clock() - last >= PICTURE_INTERVAL_S - 5.0

    def asked(self, device_id: str) -> None:
        self._asked[device_id] = self._clock()

    def fresh(self) -> bool:
        return self._clock() - self.taken_at < PICTURE_REUSE_S

    def store(self, pictures: dict[str, str]) -> None:
        self.pictures = dict(pictures)
        self.taken_at = self._clock()

    def forget(self, device_id: str) -> None:
        self._asked.pop(device_id, None)


def error_result(code: str, message: str) -> dict[str, Any]:
    return {"ok": False, "error": {"code": code, "message": message}}
