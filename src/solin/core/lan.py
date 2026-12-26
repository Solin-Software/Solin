"""Eligible private IPv4 interfaces for services on the local network."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network, ip_address
from socket import AF_INET, SOCK_DGRAM, socket
from typing import Final

from PySide6.QtNetwork import QAbstractSocket, QNetworkInterface

PRIVATE_LAN_NETWORKS: Final = (
    IPv4Network("10.0.0.0/8"),
    IPv4Network("172.16.0.0/12"),
    IPv4Network("192.168.0.0/16"),
)


def parse_private_lan_ipv4(value: str | IPv4Address) -> IPv4Address:
    try:
        address = ip_address(value)
    except ValueError as error:
        raise ValueError("A valid private LAN IPv4 address is required") from error
    if not isinstance(address, IPv4Address) or not any(
        address in network for network in PRIVATE_LAN_NETWORKS
    ):
        raise ValueError("A private RFC 1918 IPv4 address is required")
    if address.is_unspecified or address.is_loopback or address.is_multicast:
        raise ValueError("The address must identify a private LAN interface")
    return address


@dataclass(frozen=True, slots=True)
class LanInterface:
    """One eligible, explicitly bindable LAN IPv4 interface."""

    identifier: str
    display_name: str
    ipv4_address: IPv4Address

    @property
    def selection_key(self) -> str:
        return f"{self.identifier}|{self.ipv4_address}"


def discover_lan_interfaces(
    interfaces_provider: Callable[[], Iterable[QNetworkInterface]] | None = None,
) -> tuple[LanInterface, ...]:
    provider = interfaces_provider or QNetworkInterface.allInterfaces
    candidates: dict[str, LanInterface] = {}
    for interface in provider():
        flags = interface.flags()
        if not flags & QNetworkInterface.InterfaceFlag.IsUp:
            continue
        if not flags & QNetworkInterface.InterfaceFlag.IsRunning:
            continue
        if flags & QNetworkInterface.InterfaceFlag.IsLoopBack:
            continue

        identifier = (interface.name() or str(interface.index())).strip()
        display_name = (interface.humanReadableName() or identifier).strip()
        for entry in interface.addressEntries():
            address = entry.ip()
            if address.protocol() != QAbstractSocket.NetworkLayerProtocol.IPv4Protocol:
                continue
            try:
                ipv4_address = parse_private_lan_ipv4(address.toString())
            except ValueError:
                continue
            candidate = LanInterface(identifier, display_name, ipv4_address)
            candidates[candidate.selection_key] = candidate

    return tuple(
        sorted(
            candidates.values(),
            key=lambda item: (item.display_name.casefold(), int(item.ipv4_address)),
        )
    )


def resolve_selected_interface(
    selection_key: str,
    available: Iterable[LanInterface],
) -> LanInterface | None:
    """Resolve a persisted selection against live interfaces, failing closed."""

    normalized = str(selection_key or "").strip()
    if not normalized:
        return None
    return next(
        (item for item in available if item.selection_key == normalized),
        None,
    )


def default_address() -> str:
    """Return the source address of the default route. Connecting a datagram socket sends nothing."""
    with socket(AF_INET, SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))
            return probe.getsockname()[0]
        except OSError:
            return ""
