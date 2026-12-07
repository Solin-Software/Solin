"""Status published by the profile's remote-control runtime."""

from dataclasses import dataclass

from .urls import RemoteProfileRoutes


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
    setup_url: str = ""
    routes: RemoteProfileRoutes | None = None
