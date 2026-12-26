import pytest

from solin.core.cameras.ptz import binding_from_record, preset_from_record

ONVIF = dict(protocol="onvif", endpoint="http://camera.invalid/ptz", profileToken="main", credentialRef="")


@pytest.mark.parametrize(
    "data",
    [
        {},
        dict(ONVIF, password="plain"),
        dict(ONVIF, credentialRef="secret"),
        dict(ONVIF, endpoint="https://u:p@camera.invalid/ptz"),
        dict(ONVIF, endpoint="http://camera.invalid/ptz?%74oken=secret"),
        dict(ONVIF, endpoint="http://camera.invalid:70000/"),
        dict(ONVIF, endpoint="file:///path"),
        dict(ONVIF, profileToken="bad\x00profile"),
        dict(protocol="visca_ip", host="cam", port=True, transport="tcp"),
        dict(protocol="visca_ip", host="cam", port=0, transport="udp"),
        dict(protocol="visca_ip", host="cam", port=1, transport="other"),
        dict(protocol="visca_serial", deviceId="port", baudRate=123, cameraAddress=1),
        dict(protocol="visca_serial", deviceId="port", baudRate=9600, cameraAddress=8),
    ],
)
def test_invalid_binding_fails_closed(data):
    with pytest.raises(ValueError):
        binding_from_record(data)


@pytest.mark.parametrize(
    "position",
    [None, {}, dict(pan=1.1, tilt=0, zoom=0), dict(pan=0, tilt=False, zoom=1), dict(pan=0, tilt=0, zoom=-1)],
)
def test_position_only_preset_needs_normalized_axes(position):
    with pytest.raises((TypeError, ValueError)):
        preset_from_record("cam", dict(id="id", name="Wide", remoteToken="", position=position))
