"""No real serial enumeration or port opens."""

from unittest.mock import Mock

import pytest
from PySide6.QtSerialPort import QSerialPort

from solin.platform import usb_relay as relay


def test_channel_and_checksum():
    assert relay.command(True) == bytes.fromhex("A00101A2")
    assert relay.command(False) == bytes.fromhex("A00100A1")
    assert relay.command(True, 255) == bytes.fromhex("A0FF01A0")
    for channel in (0, 256):
        with pytest.raises(ValueError):
            relay.command(True, channel)


def test_usb_inventory_filters_and_prioritizes_matching_boards(monkeypatch: pytest.MonkeyPatch):
    def adapter(name: str, vendor: int, product: int, description: str = ""):
        info = Mock()
        info.portName.return_value = name
        info.hasVendorIdentifier.return_value = bool(vendor)
        info.vendorIdentifier.return_value = vendor
        info.productIdentifier.return_value = product
        info.description.return_value = description
        info.manufacturer.return_value = "WCH"
        return info

    inventory = Mock()
    inventory.availablePorts.return_value = [
        adapter("COM1", 0, 0),
        adapter("COM2", 0x1A86, 0x7522),
        adapter("COM4", 0x1A86, 0x7523),
        adapter("COM3", 0x1A86, 0x7523, "USB serial"),
    ]
    monkeypatch.setattr(relay, "QSerialPortInfo", inventory)
    assert relay.ports() == [
        relay.Port("COM3", "USB serial", True),
        relay.Port("COM4", "WCH", True),
        relay.Port("COM2", "WCH", False),
    ]


@pytest.fixture
def serial(monkeypatch: pytest.MonkeyPatch) -> Mock:
    factory = Mock()
    handle = factory.return_value
    handle.open.return_value = True
    handle.write.return_value = 4
    handle.bytesToWrite.side_effect = [4, 2, 0]
    handle.waitForBytesWritten.return_value = True
    factory.SerialPortError = QSerialPort.SerialPortError
    monkeypatch.setattr(relay, "QSerialPort", factory)
    monkeypatch.setattr(relay, "ports", lambda: [relay.Port("COM3", "", True), relay.Port("COM2", "", False)])
    return factory


def test_only_board_or_explicit_choice_and_bounded_write(serial: Mock):
    assert relay.switch("", True) == ""
    assert serial.call_args.args == ("COM3",)
    assert serial.call_args.kwargs["baudRate"] == 9600
    device = serial.return_value
    device.write.assert_called_once_with(bytes.fromhex("A00101A2"))
    assert device.waitForBytesWritten.call_count == 2
    assert all(0 < call.args[0] <= 500 for call in device.waitForBytesWritten.call_args_list)
    device.close.assert_called_once()
    device.bytesToWrite.side_effect = [0]
    assert relay.switch("COM2", False) == ""
    assert serial.call_args.args == ("COM2",)
    device.write.assert_called_with(bytes.fromhex("A00100A1"))


def test_no_fallback_for_unplugged_or_ambiguous_board(monkeypatch: pytest.MonkeyPatch, serial: Mock):
    assert relay.switch("missing", True) == "port_missing"
    ports = [relay.Port("COM1", "", False)]
    monkeypatch.setattr(relay, "ports", lambda: ports)
    assert relay.switch("", True) == "not_found"
    ports.extend([relay.Port("COM2", "", True), relay.Port("COM3", "", True)])
    assert relay.switch("", True) == "several_found"
    serial.assert_not_called()


def test_permission_and_open_errors_do_not_write(serial: Mock):
    device = serial.return_value
    device.open.return_value = False
    device.error.side_effect = [
        QSerialPort.SerialPortError.PermissionError,
        QSerialPort.SerialPortError.OpenError,
    ]
    assert relay.switch("", True) == "permission"
    assert relay.switch("", True) == "open_failed"
    device.write.assert_not_called()


def test_cancellation_during_open_closes_without_writing(serial: Mock):
    device = serial.return_value
    assert relay.switch("", True, lambda: device.open.called) == "cancelled"
    device.write.assert_not_called()
    device.close.assert_called_once()


def test_short_write_or_timeout_closes_port(serial: Mock):
    device = serial.return_value
    device.write.side_effect = [2, 4]
    device.waitForBytesWritten.return_value = False
    assert relay.switch("", True) == "write_failed"
    device.waitForBytesWritten.assert_not_called()
    assert relay.switch("", True) == "write_failed"
    assert device.close.call_count == 2
