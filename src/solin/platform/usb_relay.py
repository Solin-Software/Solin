"""Blocking LCUS-1 discovery and serial output, owned by the output worker."""

from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QDeadlineTimer, QIODevice
from PySide6.QtSerialPort import QSerialPort, QSerialPortInfo

_CH340 = (0x1A86, 0x7523)
_WRITE_TIMEOUT_MS = 500


@dataclass(frozen=True, slots=True)
class Port:
    name: str
    description: str
    is_lcus: bool


def ports() -> list[Port]:
    """Include other USB adapters for explicit selection, never built-in serial ports."""
    found = [
        Port(
            info.portName(),
            info.description() or info.manufacturer(),
            (info.vendorIdentifier(), info.productIdentifier()) == _CH340,
        )
        for info in QSerialPortInfo.availablePorts()
        if info.hasVendorIdentifier()
    ]
    return sorted(found, key=lambda port: (not port.is_lcus, port.name))


def command(on: bool, channel: int = 1) -> bytes:
    if not 1 <= channel <= 255:
        raise ValueError("Invalid LCUS channel")
    state = int(on)
    return bytes((0xA0, channel, state, (0xA0 + channel + state) & 0xFF))


def switch(saved: str, on: bool, cancelled: Callable[[], bool] = lambda: False) -> str:
    """Recheck the USB inventory for each write. Never substitute a missing saved port."""
    available = ports()
    if cancelled():
        return "cancelled"
    if saved:
        if not any(port.name == saved for port in available):
            return "port_missing"
    else:
        boards = [port.name for port in available if port.is_lcus]
        if not boards:
            return "not_found"
        if len(boards) != 1:
            return "several_found"
        saved = boards[0]
    return _write(saved, command(on), cancelled)


def _write(name: str, payload: bytes, cancelled: Callable[[], bool]) -> str:
    # LCUS-1 has no acknowledgement. Success means all bytes left Qt's buffer.
    port = QSerialPort(
        name,
        baudRate=9600,
        dataBits=QSerialPort.DataBits.Data8,
        parity=QSerialPort.Parity.NoParity,
        stopBits=QSerialPort.StopBits.OneStop,
        flowControl=QSerialPort.FlowControl.NoFlowControl,
    )
    if not port.open(QIODevice.OpenModeFlag.WriteOnly):
        if port.error() == QSerialPort.SerialPortError.PermissionError:
            return "permission"
        return "open_failed"
    try:
        if cancelled():
            return "cancelled"
        if port.write(payload) != len(payload):
            return "write_failed"
        deadline = QDeadlineTimer(_WRITE_TIMEOUT_MS)
        while port.bytesToWrite() > 0:
            remaining = deadline.remainingTime()
            if remaining <= 0 or not port.waitForBytesWritten(remaining):
                return "write_failed"
        return ""
    finally:
        port.close()
