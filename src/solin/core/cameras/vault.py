"""Profile-scoped capture and camera control credentials. Call only from workers or the media process."""

import json
import logging
import re
import sys
from hashlib import sha256

from keyring.backend import KeyringBackend

from solin.core.releases.runtime import storage_namespace


def _backend() -> KeyringBackend:
    # Never fall back to a configured third-party (possibly plaintext) backend.
    if sys.platform == "win32":
        from keyring.backends.Windows import WinVaultKeyring

        return WinVaultKeyring()
    if sys.platform == "darwin":
        from keyring.backends.macOS import Keyring

        return Keyring()
    if sys.platform.startswith("linux"):
        from keyring.backends.SecretService import Keyring

        return Keyring()
    raise RuntimeError("No system keyring")


def _service(profile_id: str, reference: str) -> str:
    if not profile_id or not re.fullmatch("[0-9a-f]{32}", reference):
        raise ValueError("Invalid camera credential reference")
    # One service per entry avoids the Windows backend's multi-user rename.
    profile = sha256(profile_id.encode()).hexdigest()
    return f"{storage_namespace()}.camera.{profile}.{reference}"


def read_installed_entry(profile_id: str, reference: str) -> str | None:
    """Read an installed camera envelope for the profile import worker only."""
    if not profile_id or not re.fullmatch("ptz-[0-9a-f]{32}", reference):
        return None
    service = "Solin.PTZ." + sha256(profile_id.encode()).hexdigest()[:32]
    try:
        return _backend().get_password(service, reference)
    except Exception:  # noqa: BLE001 - keyring exceptions can contain secrets.
        return None


def resolve(profile_id: str, reference: str) -> tuple[str, str] | None:
    if not reference:
        return None
    try:
        service = _service(profile_id, reference)
        value = _backend().get_password(service, reference)
        if not value:
            return None
        pair = json.loads(value)
        if (
            isinstance(pair, list)
            and len(pair) == 2
            and all(isinstance(part, str) and "\0" not in part for part in pair)
            and pair[0]
        ):
            return pair[0], pair[1]
    except Exception:  # noqa: BLE001 - native errors may include secrets and must not interrupt capture.
        return None
    return None


def store(profile_id: str, reference: str, username: str, password: str) -> bool:
    if not username or "\0" in username or "\0" in password:
        return False
    try:
        service = _service(profile_id, reference)
        _backend().set_password(service, reference, json.dumps([username, password], ensure_ascii=False))
        return True
    except Exception:  # noqa: BLE001 - never forward keyring exceptions to the task logger.
        return False


def discard(profile_id: str, reference: str) -> None:
    try:
        service = _service(profile_id, reference)
        _backend().delete_password(service, reference)
    except Exception:  # noqa: BLE001 - native exceptions may contain credentials.
        logging.getLogger(__name__).warning("Could not remove camera credentials from the system keyring")
