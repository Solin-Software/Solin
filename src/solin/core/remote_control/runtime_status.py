"""Status published by the profile's remote-control runtime."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RemoteControlRuntimeStatus:
    enabled: bool
    running: bool
    message: str
    media_running: bool = False
    timer_running: bool = False
    fingerprint: str = ""
    media_access_url: str = ""
    timer_access_url: str = ""
    verification_code: str = ""
    certificate_der: bytes = b""
    status: str | None = None

    @property
    def media_setup_url(self) -> str:
        return f"{self.media_access_url}?setup=1" if self.media_access_url else ""

    @property
    def timer_setup_url(self) -> str:
        return f"{self.timer_access_url}?setup=1" if self.timer_access_url else ""
