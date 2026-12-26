"""Immutable camera targets detached from editor records."""

import re
from dataclasses import dataclass, field
from enum import StrEnum
from urllib.parse import unquote, urlsplit


class PtzProtocol(StrEnum):
    ONVIF = "onvif"
    VISCA_IP = "visca_ip"
    VISCA_SERIAL = "visca_serial"


class ViscaTransport(StrEnum):
    TCP = "tcp"
    UDP = "udp"


def validate_text(value: str, limit: int, *, optional: bool = False) -> None:
    if (
        not isinstance(value, str)
        or len(value) > limit
        or (not (optional and value == "") and not value.strip())
        or re.search(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff\ufffe\uffff]", value)
    ):
        raise ValueError("Invalid PTZ text")


def validate_axis(value: float, minimum: float = -1.0) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError("Expected numeric PTZ axis")
    if not minimum <= value <= 1.0:
        raise ValueError("PTZ axis outside normalized range")


def validate_endpoint(endpoint: str) -> None:
    validate_text(endpoint, 2048)
    try:
        url = urlsplit(endpoint)
        port = url.port
    except ValueError:
        raise ValueError("Invalid ONVIF endpoint") from None
    if (
        url.scheme not in ("http", "https")
        or not url.hostname
        or url.username is not None
        or url.netloc.endswith(":")
        or port == 0
        or "%" in url.netloc
        or "#" in endpoint
        or "\\" in endpoint
        or any(c.isspace() for c in endpoint)
    ):
        raise ValueError("Invalid ONVIF endpoint")
    for key in re.findall(r"([\w-]+)\s*=", unquote(url.path + "?" + url.query)):
        if re.search(
            r"pass(word|wd)?|pwd|secret|token|user|api_?key|access_?key|auth|credential|signature|^sig$",
            key.casefold().replace("-", "_"),
        ):
            raise ValueError("ONVIF credentials must use the camera vault")


@dataclass(frozen=True, slots=True)
class OnvifPtzBinding:
    endpoint: str
    profile_token: str = ""
    credential_ref: str = field(default="", repr=False)
    protocol: PtzProtocol = field(default=PtzProtocol.ONVIF, init=False)

    def __post_init__(self) -> None:
        validate_endpoint(self.endpoint)
        validate_text(self.profile_token, 512, optional=True)
        if not isinstance(self.credential_ref, str) or (
            self.credential_ref and not re.fullmatch("[0-9a-f]{32}", self.credential_ref)
        ):
            raise ValueError("Invalid camera credential reference")


@dataclass(frozen=True, slots=True)
class ViscaIpPtzBinding:
    host: str
    port: int = 52381
    transport: ViscaTransport = ViscaTransport.UDP
    protocol: PtzProtocol = field(default=PtzProtocol.VISCA_IP, init=False)

    def __post_init__(self) -> None:
        validate_text(self.host, 253)
        if re.search(r"[\s/\\@?#]", self.host) or type(self.port) is not int or not 1 <= self.port <= 65535:
            raise ValueError("Invalid VISCA address")
        if not isinstance(self.transport, ViscaTransport):
            raise ValueError("Invalid VISCA transport")


@dataclass(frozen=True, slots=True)
class ViscaSerialPtzBinding:
    device_id: str
    baud_rate: int = 9600
    camera_address: int = 1
    protocol: PtzProtocol = field(default=PtzProtocol.VISCA_SERIAL, init=False)

    def __post_init__(self) -> None:
        validate_text(self.device_id, 1024)
        if type(self.baud_rate) is not int or self.baud_rate not in (9600, 19200, 38400, 115200):
            raise ValueError("Unsupported VISCA baud rate")
        if type(self.camera_address) is not int or not 1 <= self.camera_address <= 7:
            raise ValueError("Invalid VISCA camera address")


type PtzBinding = OnvifPtzBinding | ViscaIpPtzBinding | ViscaSerialPtzBinding


@dataclass(frozen=True, slots=True)
class PtzPosition:
    pan: float
    tilt: float
    zoom: float

    def __post_init__(self) -> None:
        validate_axis(self.pan)
        validate_axis(self.tilt)
        validate_axis(self.zoom, 0.0)


@dataclass(frozen=True, slots=True)
class CameraPreset:
    id: str
    camera_source_id: str
    name: str
    remote_token: str = ""
    position: PtzPosition | None = None

    def __post_init__(self) -> None:
        validate_text(self.id, 128)
        validate_text(self.camera_source_id, 128)
        validate_text(self.name, 120)
        validate_text(self.remote_token, 512, optional=True)
        if self.position is not None and not isinstance(self.position, PtzPosition):
            raise ValueError("Invalid PTZ position")
        if not self.remote_token and self.position is None:
            raise ValueError("Missing PTZ target")
