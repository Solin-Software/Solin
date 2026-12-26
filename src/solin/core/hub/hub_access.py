"""Host credentials shared by the HTTPS client and the WebSocket bridge."""

import logging
import os
import sys
from pathlib import Path

from solin.core.releases.runtime import is_packaged
from solin.version import VERSION

APP_PLATFORM = {"win32": "windows", "darwin": "macos"}.get(sys.platform, sys.platform)

log = logging.getLogger(__name__)
CERT_OVERRIDE = "SOLIN_MEETING_SERVER_CERT"
DEFAULT_SERVER = "meet.solin.run"
KEY_ENV = "SOLIN_HUB_API_KEY"
USER_AGENT = f"Solin/{VERSION} ({APP_PLATFORM})"
# The release builder replaces this pair in its disposable checkout before Nuitka runs.
_MASK, _DATA = b"", b""


def has_api_key(domain: str) -> bool:
    if is_packaged():
        return domain == DEFAULT_SERVER and bool(_DATA)
    return bool(os.getenv(KEY_ENV, "").strip())


def api_key(domain: str) -> str:
    if is_packaged():
        if not has_api_key(domain):
            return ""
        return bytes(a ^ b for a, b in zip(_MASK, _DATA, strict=True)).decode("ascii")
    return os.getenv(KEY_ENV, "").strip()


def development_ca() -> Path | None:
    path = os.environ.get(CERT_OVERRIDE, "").strip()
    if is_packaged() or not path:
        return None
    if not Path(path).is_file():
        log.warning("%s is not a file; using the system's trusted authorities", CERT_OVERRIDE)
        return None
    return Path(path)
