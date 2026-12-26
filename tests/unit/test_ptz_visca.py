"""Exercise both VISCA transports using in-memory peers."""

import asyncio
import struct
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
import serial

from solin.core.cameras.ptz import binding_from_record, preset_from_record
from solin.core.cameras.ptz.engine import (
    PtzCancellation,
    PtzCancelledError,
    PtzControlRequest,
    PtzExecutionError,
    PtzRecallRequest,
)
from solin.core.cameras.ptz.engine import PtzControlKind as Kind
from solin.core.cameras.ptz.visca import (
    PyserialViscaSerialTransport,
    SocketViscaIpTransport,
    ViscaIpPtzAdapter,
    ViscaSerialPtzAdapter,
)

IP = dict(protocol="visca_ip", host="camera.invalid", port=52381, transport="tcp")
SERIAL = dict(protocol="visca_serial", deviceId="fake-port", baudRate=38400, cameraAddress=3)


def _recall(record, token="7"):
    preset = preset_from_record(
        "cam",
        dict(id="a", name="Wide", remoteToken=token, position=None if token else dict(pan=0, tilt=0, zoom=0)),
    )
    return PtzRecallRequest("id", "cam", binding_from_record(record), preset, 10.0)


def _control(kind, **kwargs):
    return PtzControlRequest("id", "cam", binding_from_record(IP), kind, 10.0, **kwargs)


def test_visca_commands_share_deadline_and_sequences():
    transport = Mock()
    adapter = ViscaIpPtzAdapter(transport=transport, clock=lambda: 6.0)
    cancellation = PtzCancellation()
    adapter.recall(_recall(IP, "0x07"), cancellation)
    adapter.control(_control(Kind.MOVE, pan=-0.5, tilt=0.25, zoom=0.75), cancellation)
    adapter.control(_control(Kind.STOP), cancellation)
    adapter.control(_control(Kind.STORE_PRESET, preset=_recall(IP, "008").preset), cancellation)
    calls = [c.kwargs for c in transport.transact.call_args_list]
    assert [c["sequence"] for c in calls] == list(range(6))
    assert all(0 < c["timeout_seconds"] <= 4 for c in calls)
    assert [c["command"].hex(" ") for c in calls] == [
        "81 01 04 3f 02 07 ff",
        "81 01 06 01 0c 06 01 01 ff",
        "81 01 04 07 25 ff",
        "81 01 06 01 01 01 03 03 ff",
        "81 01 04 07 00 ff",
        "81 01 04 3f 01 08 ff",
    ]


@pytest.mark.parametrize("token", ["", "-1", "128", "abc"])
def test_bad_visca_targets_do_not_write(token):
    transport = Mock()
    adapter = ViscaIpPtzAdapter(transport=transport, clock=lambda: 6.0)
    with pytest.raises(PtzExecutionError) as caught:
        adapter.recall(_recall(IP, token), PtzCancellation())
    assert caught.value.error_code == (
        "ptz_visca_preset_number_invalid" if token else "ptz_visca_absolute_position_unsupported"
    )
    transport.transact.assert_not_called()


def test_cancel_during_multi_axis_move_prevents_next_write():
    cancellation = PtzCancellation()
    transport = Mock()
    transport.transact.side_effect = lambda **kwargs: cancellation.cancel()
    adapter = ViscaIpPtzAdapter(transport=transport, clock=lambda: 6.0)
    with pytest.raises(PtzCancelledError):
        adapter.control(_control(Kind.MOVE, tilt=1, zoom=1), cancellation)
    transport.transact.assert_called_once()


def _packet(payload, sequence=0):
    data = bytes.fromhex(payload)
    return struct.pack(">HHI", 0x0111, len(data), sequence) + data


@pytest.mark.parametrize(
    ("reply", "error"),
    [
        (_packet("90 41 ff") + _packet("90 51 ff"), ""),
        (_packet("90 41 ff") + _packet("90 52 ff"), "ptz_visca_socket_mismatch"),
        (_packet("90 51 ff", 2), "ptz_visca_sequence_mismatch"),
        (_packet("90 60 02 ff"), "ptz_visca_syntax_error"),
        (_packet("90 61 03 ff"), "ptz_visca_command_buffer_full"),
        (_packet("90 61 41 ff"), "ptz_visca_command_not_executable"),
        (_packet("90 51 fe"), "ptz_visca_response_invalid"),
        (struct.pack(">HHI", 0x0111, 1024, 0), "ptz_visca_response_invalid"),
        (_packet("90 41 ff"), "ptz_visca_network_unavailable"),
    ],
)
def test_tcp_requires_a_matching_completion_and_closes(monkeypatch, reply, error):
    writer = Mock(drain=AsyncMock(), wait_closed=AsyncMock())

    async def connect(host, port):
        reader = asyncio.StreamReader()
        reader.feed_data(reply)
        reader.feed_eof()
        return reader, writer

    monkeypatch.setattr(asyncio, "open_connection", connect)
    adapter = ViscaIpPtzAdapter(transport=SocketViscaIpTransport(), clock=lambda: 6.0)
    if error:
        with pytest.raises(PtzExecutionError, match=error):
            adapter.recall(_recall(IP), PtzCancellation())
    else:
        adapter.recall(_recall(IP), PtzCancellation())
    writer.write.assert_called_once_with(
        struct.pack(">HHI", 0x100, 7, 0) + bytes.fromhex("81 01 04 3f 02 07 ff")
    )
    writer.close.assert_called_once()


def test_udp_retries_same_sequence_until_ack(monkeypatch):
    loop = Mock()
    loop.getaddrinfo = AsyncMock(return_value=[(2, 2, 17, "", ("camera.invalid", 52381))])
    loop.sock_connect = AsyncMock()
    loop.sock_sendall = AsyncMock()
    loop.sock_recv = AsyncMock(side_effect=[TimeoutError, _packet("90 41 ff"), _packet("90 51 ff")])
    # Replace only the adapter's socket and loop lookups. asyncio retains its own event loop.
    from solin.core.cameras.ptz import visca

    monkeypatch.setattr(visca, "socket", MagicMock())
    wrapper = Mock(wraps=asyncio)
    wrapper.get_running_loop.return_value = loop
    monkeypatch.setattr(visca, "asyncio", wrapper)
    adapter = ViscaIpPtzAdapter(transport=SocketViscaIpTransport(), clock=lambda: 6.0)
    adapter.recall(_recall(dict(IP, transport="udp")), PtzCancellation())
    first, second = loop.sock_sendall.await_args_list
    assert first == second and loop.sock_recv.await_count == 3


@pytest.mark.parametrize(
    ("reply", "error"),
    [
        ("b0 41 ff b0 51 ff", ""),
        ("90 51 ff", "ptz_visca_response_invalid"),
        ("b0 41 ff b0 52 ff", "ptz_visca_socket_mismatch"),
    ],
)
def test_serial_routes_by_camera_address_and_releases_port(monkeypatch, reply, error):
    device = MagicMock()
    monkeypatch.setattr(serial, "Serial", device)
    port = device.return_value.__enter__.return_value
    port.write.side_effect = len
    port.read.side_effect = [bytes([n]) for n in bytes.fromhex(reply)]
    adapter = ViscaSerialPtzAdapter(transport=PyserialViscaSerialTransport(), clock=lambda: 6.0)
    if error:
        with pytest.raises(PtzExecutionError, match=error):
            adapter.recall(_recall(SERIAL), PtzCancellation())
    else:
        adapter.recall(_recall(SERIAL), PtzCancellation())
    assert device.call_args.kwargs["baudrate"] == 38400
    port.write.assert_called_once_with(bytes.fromhex("83 01 04 3f 02 07 ff"))
    device.return_value.__exit__.assert_called_once()


def test_stop_attempts_both_axes_even_when_pan_tilt_fails():
    transport = Mock()
    transport.transact.side_effect = [PtzExecutionError("ptz_visca_camera_error"), None]
    adapter = ViscaIpPtzAdapter(transport=transport, clock=lambda: 6.0)
    with pytest.raises(PtzExecutionError, match="ptz_visca_camera_error"):
        adapter.control(_control(Kind.STOP), PtzCancellation())
    pan, zoom = transport.transact.call_args_list
    assert pan.kwargs["timeout_seconds"] < 4.0
    assert zoom.kwargs["command"] == bytes.fromhex("81 01 04 07 00 ff")
