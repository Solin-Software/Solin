"""Resolve the desktop Hub independently of profiles and running services."""

import os
import re
from dataclasses import dataclass

from solin.core.releases.runtime import is_packaged

from .hub_access import DEFAULT_SERVER, has_api_key

SERVER_OVERRIDE = "SOLIN_MEETING_SERVER"
_HOST = re.compile(
    r"^(?=.{1,253}$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*(:\d{1,5})?$"
)


@dataclass(frozen=True, slots=True)
class HubServer:
    """Public Hub endpoint shared by API requests and tunnels."""

    domain: str

    @property
    def public_origin(self) -> str:
        return f"https://{self.domain}"


def clean_server(text: str) -> str | None:
    """A server address as typed ("meet.solin.run", "https://meet.solin.run/"), or None if invalid."""

    host = (text or "").strip().lower()
    host = re.sub(r"^https?://", "", host).split("/", 1)[0]
    if not _HOST.fullmatch(host):
        return None
    port = host.partition(":")[2]
    return host if not port or 0 < int(port) < 65536 else None


def resolve_hub() -> HubServer | None:
    """Use the keyed default unless development explicitly selects a host or disables the Hub."""
    override = None if is_packaged() else os.environ.get(SERVER_OVERRIDE)
    if override is None:
        return HubServer(DEFAULT_SERVER) if has_api_key(DEFAULT_SERVER) else None
    domain = clean_server(override)
    return HubServer(domain) if domain else None
