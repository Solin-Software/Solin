"""Convert scene camera records and compose profile-scoped PTZ workers."""

from __future__ import annotations

from uuid import uuid4

from solin.core.cameras import vault

from .engine import PtzCredentials, PtzExecutor
from .model import (
    CameraPreset,
    OnvifPtzBinding,
    PtzBinding,
    PtzPosition,
    PtzProtocol,
    ViscaIpPtzBinding,
    ViscaSerialPtzBinding,
    ViscaTransport,
)


def binding_from_record(data: dict) -> PtzBinding:
    """Read an enabled camera's ptz object."""
    match data:
        case {"protocol": "onvif", "endpoint": endpoint, "profileToken": profile, "credentialRef": ref} if (
            len(data) == 4
        ):
            return OnvifPtzBinding(endpoint, profile, ref)
        case {"protocol": "visca_ip", "host": host, "port": port, "transport": transport} if len(data) == 4:
            return ViscaIpPtzBinding(host, port, ViscaTransport(transport))
        case {"protocol": "visca_serial", "deviceId": device, "baudRate": rate, "cameraAddress": address} if (
            len(data) == 4
        ):
            return ViscaSerialPtzBinding(device, rate, address)
        case _:
            raise ValueError("Missing or invalid PTZ binding")


def preset_from_record(camera_id: str, data: dict) -> CameraPreset:
    if not isinstance(data, dict) or data.keys() != {"id", "name", "remoteToken", "position"}:
        raise ValueError("Invalid PTZ preset")
    position = data["position"]
    if position is not None:
        if not isinstance(position, dict) or position.keys() != {"pan", "tilt", "zoom"}:
            raise ValueError("Invalid PTZ position")
        position = PtzPosition(**position)
    return CameraPreset(data["id"], camera_id, data["name"], data["remoteToken"], position)


class _ProfileCredentials:
    def __init__(self, profile_id: str) -> None:
        self._profile_id = profile_id

    def resolve(self, credential_ref: str) -> PtzCredentials | None:
        pair = vault.resolve(self._profile_id, credential_ref)
        return PtzCredentials(*pair) if pair else None


def create_executor(profile_id: str) -> PtzExecutor:
    from .onvif import AiohttpOnvifTransport, OnvifPtzAdapter
    from .visca import (
        PyserialViscaSerialTransport,
        SocketViscaIpTransport,
        ViscaIpPtzAdapter,
        ViscaSerialPtzAdapter,
    )

    return PtzExecutor(
        {
            PtzProtocol.ONVIF: OnvifPtzAdapter(
                transport=AiohttpOnvifTransport(), credentials=_ProfileCredentials(profile_id)
            ),
            PtzProtocol.VISCA_IP: ViscaIpPtzAdapter(transport=SocketViscaIpTransport()),
            PtzProtocol.VISCA_SERIAL: ViscaSerialPtzAdapter(transport=PyserialViscaSerialTransport()),
        },
        request_id_factory=lambda: uuid4().hex,
    )
