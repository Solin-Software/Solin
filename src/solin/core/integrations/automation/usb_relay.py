"""LCUS-1 USB relay boards: command encoding, port discovery and switching.

An LCUS-1 is a CH340 USB-serial adapter driving one relay. Each command is
four bytes at 9600 baud: ``A0``, the channel, the state, and the low byte of
their sum. The board cannot report its state, so Solin always sends the state
it wants rather than toggling.

Commands run on one background thread, in the order they were requested, so
opening a slow port never blocks the interface and an "off" never overtakes
the "on" sent before it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from PySide6.QtCore import QIODevice, QObject, Qt, QThread, Signal, Slot
from PySide6.QtSerialPort import QSerialPort, QSerialPortInfo

log = logging.getLogger(__name__)

LCUS_VENDOR_ID = 0x1A86
LCUS_PRODUCT_ID = 0x7523
LCUS_BAUD_RATE = 9600
_WRITE_TIMEOUT_MS = 500


class RelayErrorKind(Enum):
    NOT_FOUND = "not_found"
    SEVERAL_FOUND = "several_found"
    PORT_MISSING = "port_missing"
    PERMISSION = "permission"
    OPEN_FAILED = "open_failed"
    WRITE_FAILED = "write_failed"


class RelayError(Exception):
    def __init__(self, kind: RelayErrorKind, port: str = "", detail: str = "") -> None:
        super().__init__(f"{kind.value}: {port} {detail}".strip())
        self.kind = kind
        self.port = port
        self.detail = detail


@dataclass(frozen=True, slots=True)
class RelayPortInfo:
    name: str
    description: str
    is_lcus: bool


def lcus_command(on: bool, channel: int = 1) -> bytes:
    if not 1 <= channel <= 0xFF:
        raise ValueError(f"Invalid relay channel: {channel}")
    state = 1 if on else 0
    return bytes((0xA0, channel, state, (0xA0 + channel + state) & 0xFF))


def list_relay_ports() -> list[RelayPortInfo]:
    """USB serial ports, LCUS-1 boards first. Built-in serial ports are left out."""
    ports = [
        RelayPortInfo(
            name=info.portName(),
            description=info.description() or info.manufacturer(),
            is_lcus=(info.vendorIdentifier() == LCUS_VENDOR_ID
                     and info.productIdentifier() == LCUS_PRODUCT_ID),
        )
        for info in QSerialPortInfo.availablePorts()
        if info.hasVendorIdentifier()
    ]
    return sorted(ports, key=lambda port: (not port.is_lcus, port.name))


def resolve_relay_port(saved: str, ports: list[RelayPortInfo]) -> str:
    """The port to use: the saved one, or the only LCUS-1 board when automatic."""
    if saved:
        if any(port.name == saved for port in ports):
            return saved
        raise RelayError(RelayErrorKind.PORT_MISSING, saved)
    boards = [port.name for port in ports if port.is_lcus]
    if not boards:
        raise RelayError(RelayErrorKind.NOT_FOUND)
    if len(boards) > 1:
        raise RelayError(RelayErrorKind.SEVERAL_FOUND)
    return boards[0]


def write_relay_command(port_name: str, payload: bytes) -> None:
    port = QSerialPort()
    port.setPortName(port_name)
    port.setBaudRate(LCUS_BAUD_RATE)
    port.setDataBits(QSerialPort.DataBits.Data8)
    port.setParity(QSerialPort.Parity.NoParity)
    port.setStopBits(QSerialPort.StopBits.OneStop)
    port.setFlowControl(QSerialPort.FlowControl.NoFlowControl)
    if not port.open(QIODevice.OpenModeFlag.WriteOnly):
        kind = (RelayErrorKind.PERMISSION
                if port.error() == QSerialPort.SerialPortError.PermissionError
                else RelayErrorKind.OPEN_FAILED)
        raise RelayError(kind, port_name, port.errorString())
    try:
        written = port.write(payload)
        if written != len(payload) or not port.waitForBytesWritten(_WRITE_TIMEOUT_MS):
            raise RelayError(RelayErrorKind.WRITE_FAILED, port_name, port.errorString())
    finally:
        port.close()


def switch_relay(saved_port: str, on: bool) -> str:
    """Switch one relay and return the port used; raises RelayError."""
    port_name = resolve_relay_port(saved_port, list_relay_ports())
    write_relay_command(port_name, lcus_command(on))
    return port_name


class _RelayWorker(QObject):
    """Lives on the relay thread; requests arrive through its queued slot."""

    finished = Signal(int, object)

    def __init__(self, switch: Callable[[str, bool], str]) -> None:
        super().__init__()
        self._switch = switch

    @Slot(int, str, bool)
    def run(self, request_id: int, port: str, on: bool) -> None:
        if request_id == _STOP:
            QThread.currentThread().quit()
            return
        error: RelayError | None = None
        try:
            used = self._switch(port, on)
            log.info("USB relay %s on %s", "on" if on else "off", used)
        except RelayError as exc:
            error = exc
            log.warning("USB relay command failed: %s", exc)
        except Exception as exc:  # noqa: BLE001 - device I/O worker boundary
            error = RelayError(RelayErrorKind.WRITE_FAILED, port, str(exc))
            log.exception("USB relay command failed")
        self.finished.emit(request_id, error)


_STOP = -1
_UNFINISHED_THREADS: list[QThread] = []


class UsbRelayController(QObject):
    """Runs relay commands in request order on one background Qt thread.

    ``finished(request_id, error)`` arrives on the owner's thread with
    ``error`` None on success; request ids let a caller follow its own
    requests. The thread starts with the first command.
    """

    finished = Signal(int, object)
    _request = Signal(int, str, bool)

    def __init__(
        self, parent: QObject | None = None,
        *, switch: Callable[[str, bool], str] = switch_relay,
    ) -> None:
        super().__init__(parent)
        self._switch = switch
        self._thread: QThread | None = None
        self._worker: _RelayWorker | None = None
        self._next_id = 0

    def set_state(self, port: str, on: bool) -> int:
        if self._thread is None:
            self._start()
        self._next_id += 1
        self._request.emit(self._next_id, port, on)
        return self._next_id

    def _start(self) -> None:
        thread = QThread(self)
        thread.setObjectName("usb-relay")
        worker = _RelayWorker(self._switch)
        worker.moveToThread(thread)
        self._request.connect(worker.run, Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(self.finished, Qt.ConnectionType.QueuedConnection)
        thread.finished.connect(worker.deleteLater)
        self._thread, self._worker = thread, worker
        thread.start()

    def shutdown(self, timeout_ms: int = 0) -> bool:
        """Stop after the commands already requested; False if they outlast the wait."""
        thread, self._thread = self._thread, None
        if thread is None:
            return True
        self._request.emit(_STOP, "", False)
        done = thread.wait(timeout_ms) if timeout_ms > 0 else thread.isFinished()
        if not done:
            log.warning("USB relay commands still pending at shutdown")
            # Destroying a running QThread aborts the process: keep it alive
            # until it finishes on its own.
            thread.setParent(None)
            _UNFINISHED_THREADS.append(thread)
            thread.finished.connect(lambda: _UNFINISHED_THREADS.remove(thread))
        self._worker = None
        return done
