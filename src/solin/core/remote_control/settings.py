from __future__ import annotations

import json
import unicodedata
from dataclasses import dataclass
from ipaddress import IPv4Address
from typing import Final

from PySide6.QtCore import QTextBoundaryFinder

from ..lan import parse_private_lan_ipv4
from .security import CredentialRecord

# Omit confusable characters from short profile URLs.
REMOTE_PROFILE_CODE_ALPHABET: Final = "23456789ACDEFGHJKMNPQRTUVWXY"
REMOTE_PROFILE_CODE_LENGTH: Final = 4
REMOTE_CONTROL_PORT: Final = 8765
_NETWORK_SELECTION_VERSION: Final = 1
_INTERFACE_IDENTIFIER_MAX_LENGTH: Final = 256
LOCATION_NAME_MAX_LENGTH: Final = 8


def validate_remote_profile_code(code: str) -> None:
    if (
        not isinstance(code, str)
        or len(code) != REMOTE_PROFILE_CODE_LENGTH
        or any(character not in REMOTE_PROFILE_CODE_ALPHABET for character in code)
    ):
        raise ValueError("Invalid remote profile code.")


def validate_location_name(name: str) -> str:
    if not isinstance(name, str):
        raise ValueError("Location name must be text")
    if any(unicodedata.category(character) in {"Cc", "Cs", "Zl", "Zp"} for character in name):
        raise ValueError("Location name must be single-line text")
    normalized = name.strip()
    if len(normalized) <= LOCATION_NAME_MAX_LENGTH:
        return normalized
    finder = QTextBoundaryFinder(QTextBoundaryFinder.BoundaryType.Grapheme, normalized)
    for _ in range(LOCATION_NAME_MAX_LENGTH + 1):
        if finder.toNextBoundary() == -1:
            return normalized
    raise ValueError("Location name is too long")


def validate_interface_identifier(identifier: str) -> str:
    if not isinstance(identifier, str):
        raise ValueError("Network interface identifier must be text")
    normalized = unicodedata.normalize("NFKC", identifier).strip()
    if not normalized or len(normalized) > _INTERFACE_IDENTIFIER_MAX_LENGTH:
        raise ValueError("Network interface identifier must contain 1 to 256 characters")
    if any(unicodedata.category(character) in {"Cc", "Cs"} for character in normalized):
        raise ValueError("Network interface identifier cannot contain control characters")
    return normalized


@dataclass(frozen=True, slots=True)
class NetworkInterfaceSelection:
    interface_identifier: str
    ipv4_address: IPv4Address

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "interface_identifier", validate_interface_identifier(self.interface_identifier)
        )
        if not isinstance(self.ipv4_address, IPv4Address):
            raise ValueError("Expected an IPv4 address")
        parse_private_lan_ipv4(self.ipv4_address)

    @property
    def selection_key(self) -> str:
        return f"{self.interface_identifier}|{self.ipv4_address}"

    @classmethod
    def create(
        cls,
        interface_identifier: str,
        ipv4_address: str | IPv4Address,
    ) -> NetworkInterfaceSelection:
        if not isinstance(ipv4_address, (str, IPv4Address)):
            raise ValueError("A valid private LAN IPv4 address is required")
        return cls(interface_identifier, IPv4Address(ipv4_address))

    def serialize(self) -> str:
        return json.dumps(
            {
                "version": _NETWORK_SELECTION_VERSION,
                "interface_identifier": self.interface_identifier,
                "ipv4_address": str(self.ipv4_address),
            },
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )

    @classmethod
    def deserialize(cls, raw: str) -> NetworkInterfaceSelection | None:
        try:
            value = json.loads(raw)
        except (ValueError, TypeError, RecursionError):
            return None
        if not isinstance(value, dict) or value.get("version") != _NETWORK_SELECTION_VERSION:
            return None
        try:
            return cls.create(
                value["interface_identifier"],
                value["ipv4_address"],
            )
        except (KeyError, TypeError, ValueError):
            return None


@dataclass(frozen=True, slots=True)
class RemoteControlSettingsSnapshot:
    enabled: bool = False
    media_enabled: bool = False
    timer_enabled: bool = False
    network_selection: NetworkInterfaceSelection | None = None
    onboarding_seen: bool = False
    location_name: str = ""
    media_credentials: CredentialRecord | None = None
    timer_credentials: CredentialRecord | None = None
    internet: bool = False

    def __post_init__(self) -> None:
        flags = self.enabled, self.media_enabled, self.timer_enabled, self.onboarding_seen, self.internet
        if any(type(flag) is not bool for flag in flags):
            raise ValueError("Invalid remote control flag")
        if self.network_selection is not None and not isinstance(
            self.network_selection, NetworkInterfaceSelection
        ):
            raise ValueError("Invalid network selection")
        for record in (self.media_credentials, self.timer_credentials):
            if record is not None and not isinstance(record, CredentialRecord):
                raise ValueError("Invalid credential record")
        object.__setattr__(self, "location_name", validate_location_name(self.location_name))
