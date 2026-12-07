"""Canonical paths for the remote controls of one desktop profile."""

from dataclasses import dataclass
from typing import Final

from ..profiles.models import validate_remote_profile_code
from .security import RemoteScope


REMOTE_CONTROL_PREFIX: Final = "/remote"
TRUST_CERTIFICATE_ROUTE: Final = f"{REMOTE_CONTROL_PREFIX}/trust-certificate.cer"


def remote_https_origin(host: str, port: int) -> str:
    return f"https://{host}:{port}"


@dataclass(frozen=True, slots=True)
class RemoteProfileRoutes:
    code: str

    def __post_init__(self) -> None:
        validate_remote_profile_code(self.code)

    @property
    def prefix(self) -> str:
        return f"{REMOTE_CONTROL_PREFIX}/{self.code}"

    @property
    def setup_path(self) -> str:
        return f"{self.prefix}/setup/"

    def app_prefix(self, scope: RemoteScope) -> str:
        return f"{self.prefix}/{scope.value}"

    def app_url(self, origin: str, scope: RemoteScope) -> str:
        return f"{origin}{self.app_prefix(scope)}/"
