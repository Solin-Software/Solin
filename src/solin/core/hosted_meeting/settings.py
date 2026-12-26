"""Hosted-meeting settings per profile."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import StrEnum
from threading import get_ident

from solin.core.media.protocol import HALL_LEVELS

from .links import LinkMode, LinksState, Schedule

DEFAULT_WEB_PORT = 8780


class MeetingQuality(StrEnum):
    AUDIO = "audio"
    SD = "360p"
    HD = "720p"

    @property
    def video(self) -> tuple[int, int, int] | None:
        """(width, height, kbps), or None for audio only."""

        return {MeetingQuality.SD: (640, 360, 450), MeetingQuality.HD: (1280, 720, 1700)}.get(self)


def _json(value: object) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True, allow_nan=False)


@dataclass(frozen=True, slots=True)
class RoomSettings:
    """Immutable profile snapshot. Never share mutable link or device records with workers."""

    enabled: bool = False
    pinned: bool = False
    hall_name: str = ""
    quality: MeetingQuality = MeetingQuality.SD
    link_mode: LinkMode = LinkMode.SAME
    links_json: str = field(default=_json(LinksState().to_json()), repr=False)
    devices_json: str = field(default="[]", repr=False)
    hall_feed_mode: str = "system_default"
    hall_feed_id: str = ""
    hall_feed_name: str = ""
    hall_feed_delay_ms: int = 0
    hall_level: str = "auto"
    echo_cancellation: bool = True
    remote_audio_id: str = ""
    remote_audio_name: str = ""
    web_port: int = DEFAULT_WEB_PORT

    def __post_init__(self) -> None:
        if any(type(flag) is not bool for flag in (self.enabled, self.pinned, self.echo_cancellation)):
            raise ValueError("Invalid room flag")
        if not isinstance(self.quality, MeetingQuality) or not isinstance(self.link_mode, LinkMode):
            raise ValueError("Invalid room quality or link mode")
        if not isinstance(self.hall_name, str) or len(self.hall_name) > 80:
            raise ValueError("Invalid hall name")
        if self.hall_level not in HALL_LEVELS or self.hall_feed_mode not in (
            "system_default",
            "device",
            "none",
        ):
            raise ValueError("Invalid hall audio settings")
        if self.hall_feed_mode == "device" and not self.hall_feed_id:
            raise ValueError("Missing hall audio device")
        if not all(
            isinstance(value, str)
            for value in (
                self.hall_feed_id,
                self.hall_feed_name,
                self.remote_audio_id,
                self.remote_audio_name,
                self.links_json,
                self.devices_json,
            )
        ):
            raise ValueError("Invalid room data")
        if type(self.hall_feed_delay_ms) is not int or not 0 <= self.hall_feed_delay_ms <= 5000:
            raise ValueError("Invalid hall feed delay")
        if type(self.web_port) is not int or not 1024 <= self.web_port <= 65535:
            raise ValueError("Invalid room port")


class HostedMeetingSettingsStore:
    """Read snapshots from any thread. Submit edits only from the profile owner thread."""

    def __init__(
        self,
        snapshot: RoomSettings = RoomSettings(),
        schedule: Schedule | None = None,
        *,
        publish: Callable[[RoomSettings], bool] | None = None,
    ) -> None:
        self._owner = get_ident()
        self._publish = publish
        self._snapshot = snapshot
        self._schedule = schedule

    def sync(self, snapshot: RoomSettings, schedule: Schedule | None) -> None:
        """Install an accepted profile edit before notifying observers."""
        self._require_owner()
        self._snapshot = snapshot
        self._schedule = schedule

    @property
    def snapshot(self) -> RoomSettings:
        return self._snapshot

    def _require_owner(self) -> None:
        if get_ident() != self._owner:
            raise RuntimeError("Room settings must be changed on the owner thread")

    def apply(self, snapshot: RoomSettings) -> bool:
        """Submit one form edit. Persistence follows the profile's normal save and retry cycle."""
        self._require_owner()
        if snapshot == self._snapshot:
            return False
        if self._publish is not None:
            return self._publish(snapshot)
        self._snapshot = snapshot
        return True

    def schedule(self) -> Schedule | None:
        return self._schedule

    def enabled(self) -> bool:
        return self._snapshot.enabled

    def set_enabled(self, enabled: bool) -> None:
        self.apply(replace(self._snapshot, enabled=enabled))

    def pinned(self) -> bool:
        return self._snapshot.pinned

    def set_pinned(self, pinned: bool) -> None:
        self.apply(replace(self._snapshot, pinned=pinned))

    def hall_name(self) -> str:
        return self._snapshot.hall_name

    def set_hall_name(self, name: str) -> None:
        self.apply(replace(self._snapshot, hall_name=" ".join(name.split())[:80]))

    def quality(self) -> MeetingQuality:
        return self._snapshot.quality

    def set_quality(self, quality: MeetingQuality) -> None:
        self.apply(replace(self._snapshot, quality=MeetingQuality(quality)))

    def link_mode(self) -> LinkMode:
        return self._snapshot.link_mode

    def set_link_mode(self, mode: LinkMode) -> None:
        self.apply(replace(self._snapshot, link_mode=LinkMode(mode)))

    def links(self) -> LinksState:
        return LinksState.from_json(json.loads(self._snapshot.links_json))

    def set_links(self, state: LinksState) -> None:
        self.apply(replace(self._snapshot, links_json=_json(state.to_json())))

    def devices(self) -> list[dict[str, object]]:
        return json.loads(self._snapshot.devices_json)

    def set_devices(self, devices: list[dict[str, object]]) -> None:
        self.apply(replace(self._snapshot, devices_json=_json(devices)))

    def hall_feed(self) -> dict[str, str]:
        settings = self._snapshot
        return {
            "mode": settings.hall_feed_mode,
            "device_id": settings.hall_feed_id,
            "display_name": settings.hall_feed_name,
        }

    def set_hall_feed(self, mode: str, device_id: str = "", display_name: str = "") -> None:
        self.apply(
            replace(self._snapshot, hall_feed_mode=mode, hall_feed_id=device_id, hall_feed_name=display_name)
        )

    def hall_feed_delay_ms(self) -> int:
        return self._snapshot.hall_feed_delay_ms

    def set_hall_feed_delay_ms(self, value: int) -> None:
        self.apply(replace(self._snapshot, hall_feed_delay_ms=max(0, min(5000, value))))

    def hall_level(self) -> str:
        return self._snapshot.hall_level

    def set_hall_level(self, value: str) -> None:
        self.apply(replace(self._snapshot, hall_level=value if value in HALL_LEVELS else "auto"))

    def echo_cancellation(self) -> bool:
        return self._snapshot.echo_cancellation

    def set_echo_cancellation(self, enabled: bool) -> None:
        self.apply(replace(self._snapshot, echo_cancellation=enabled))

    def remote_audio_device(self) -> dict[str, str]:
        settings = self._snapshot
        return {"id": settings.remote_audio_id, "name": settings.remote_audio_name}

    def set_remote_audio_device(self, device_id: str, name: str) -> None:
        self.apply(replace(self._snapshot, remote_audio_id=device_id, remote_audio_name=name))

    def web_port(self) -> int:
        return self._snapshot.web_port

    def set_web_port(self, port: int) -> None:
        self.apply(replace(self._snapshot, web_port=port if 1024 <= port < 65536 else DEFAULT_WEB_PORT))
