"""VISCA commands and transports. An ACK alone never completes a command."""

import asyncio
import os
import socket
import struct
import threading
import time
from collections.abc import Callable
from typing import Protocol
from weakref import WeakValueDictionary

from .engine import PtzCancellation, PtzControlKind, PtzControlRequest, PtzExecutionError, PtzRecallRequest
from .model import PtzProtocol, ViscaIpPtzBinding, ViscaSerialPtzBinding, ViscaTransport

_HEADER = struct.Struct(">HHI")
_MAX_PAYLOAD = 16
_ERRORS = {
    1: "ptz_visca_message_length_error",
    2: "ptz_visca_syntax_error",
    3: "ptz_visca_command_buffer_full",
    4: "ptz_visca_command_cancelled",
    5: "ptz_visca_socket_unavailable",
    0x41: "ptz_visca_command_not_executable",
}
type _Request = PtzRecallRequest | PtzControlRequest


class _Replies:
    def __init__(self, address: int = 0x90) -> None:
        self._address = address
        self._socket: int | None = None

    def packet(self, data: bytes, sequence: int) -> bool:
        if len(data) < _HEADER.size:
            raise PtzExecutionError("ptz_visca_response_invalid")
        kind, length, number = _HEADER.unpack_from(data)
        if length != len(data) - _HEADER.size:
            raise PtzExecutionError("ptz_visca_response_invalid")
        if sequence != number:
            raise PtzExecutionError("ptz_visca_sequence_mismatch")
        if kind == 0x0201:
            raise PtzExecutionError("ptz_visca_control_error")
        if kind != 0x0111:
            raise PtzExecutionError("ptz_visca_response_invalid")
        return self.consume(data[_HEADER.size :])

    def consume(self, data: bytes) -> bool:
        if len(data) not in (3, 4) or data[0] != self._address or data[-1] != 0xFF:
            raise PtzExecutionError("ptz_visca_response_invalid")
        kind, number = data[1] & 0xF0, data[1] & 0x0F
        if kind == 0x60 and len(data) == 4:
            raise PtzExecutionError(_ERRORS.get(data[2], "ptz_visca_camera_error"))
        if kind not in (0x40, 0x50) or len(data) != 3:
            raise PtzExecutionError("ptz_visca_response_invalid")
        if self._socket is not None and self._socket != number:
            raise PtzExecutionError("ptz_visca_socket_mismatch")
        self._socket = number
        return kind == 0x50


class ViscaIpTransport(Protocol):
    def transact(
        self,
        *,
        host: str,
        port: int,
        transport: ViscaTransport,
        sequence: int,
        command: bytes,
        timeout_seconds: float,
        cancellation: PtzCancellation,
    ) -> None: ...


class SocketViscaIpTransport:
    def transact(
        self,
        *,
        host: str,
        port: int,
        transport: ViscaTransport,
        sequence: int,
        command: bytes,
        timeout_seconds: float,
        cancellation: PtzCancellation,
    ) -> None:
        cancellation.raise_if_cancelled()
        packet = _HEADER.pack(0x0100, len(command), sequence) + command
        send = self._udp if transport is ViscaTransport.UDP else self._tcp
        try:
            asyncio.run(
                cancellation.run(lambda: send(host, port, packet, sequence, cancellation), timeout_seconds)
            )
        except TimeoutError:
            raise
        except (OSError, asyncio.IncompleteReadError) as exc:
            raise PtzExecutionError("ptz_visca_network_unavailable") from exc

    async def _tcp(
        self, host: str, port: int, packet: bytes, sequence: int, cancellation: PtzCancellation
    ) -> None:
        reader, writer = await asyncio.open_connection(host, port)
        try:
            cancellation.raise_if_cancelled()
            writer.write(packet)
            await writer.drain()
            replies = _Replies()
            while True:
                header = await reader.readexactly(_HEADER.size)
                _, length, _ = _HEADER.unpack(header)
                if not 1 <= length <= _MAX_PAYLOAD:
                    raise PtzExecutionError("ptz_visca_response_invalid")
                if replies.packet(header + await reader.readexactly(length), sequence):
                    return
        finally:
            writer.close()
            await writer.wait_closed()

    async def _udp(
        self, host: str, port: int, packet: bytes, sequence: int, cancellation: PtzCancellation
    ) -> None:
        loop = asyncio.get_running_loop()
        addresses = await loop.getaddrinfo(host, port, type=socket.SOCK_DGRAM)
        if not addresses:
            raise PtzExecutionError("ptz_visca_host_not_found")
        family, kind, protocol, _, address = addresses[0]
        with socket.socket(family, kind, protocol) as sock:
            sock.setblocking(False)
            await loop.sock_connect(sock, address)
            replies = _Replies()
            for attempt in range(3):
                cancellation.raise_if_cancelled()
                await loop.sock_sendall(sock, packet)
                try:
                    async with asyncio.timeout(0.25 if attempt < 2 else None):
                        response = await loop.sock_recv(sock, 64)
                except TimeoutError:
                    if attempt == 2:
                        raise
                    continue
                if replies.packet(response, sequence):
                    return
                # An acknowledged command can take longer than the retransmission interval.
                while not replies.packet(await loop.sock_recv(sock, 64), sequence):
                    cancellation.raise_if_cancelled()
                return


class ViscaSerialTransport(Protocol):
    def transact(
        self,
        *,
        device_id: str,
        baud_rate: int,
        response_address: int,
        command: bytes,
        timeout_seconds: float,
        cancellation: PtzCancellation,
    ) -> None: ...


class PyserialViscaSerialTransport:
    def transact(
        self,
        *,
        device_id: str,
        baud_rate: int,
        response_address: int,
        command: bytes,
        timeout_seconds: float,
        cancellation: PtzCancellation,
    ) -> None:
        cancellation.raise_if_cancelled()
        if timeout_seconds <= 0:
            raise TimeoutError
        deadline = time.monotonic() + timeout_seconds
        try:
            import serial
        except ImportError as exc:
            raise PtzExecutionError("ptz_serial_runtime_unavailable") from exc

        try:
            with serial.Serial(
                port=device_id,
                baudrate=baud_rate,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                timeout=min(0.05, timeout_seconds),
                write_timeout=min(timeout_seconds, 1.0),
            ) as port:
                port.reset_input_buffer()
                cancellation.raise_if_cancelled()
                if time.monotonic() >= deadline:
                    raise TimeoutError
                if port.write(command) != len(command):
                    raise PtzExecutionError("ptz_serial_unavailable")
                replies = _Replies(response_address)
                frame = bytearray()
                while True:
                    cancellation.raise_if_cancelled()
                    if time.monotonic() >= deadline:
                        raise TimeoutError
                    chunk = port.read(1)
                    frame.extend(chunk)
                    if len(frame) > _MAX_PAYLOAD:
                        raise PtzExecutionError("ptz_visca_response_invalid")
                    if chunk == b"\xff":
                        if replies.consume(bytes(frame)):
                            return
                        frame.clear()
        except TimeoutError:
            raise
        except serial.SerialTimeoutException as exc:
            raise TimeoutError from exc
        except (OSError, ValueError) as exc:
            raise PtzExecutionError("ptz_serial_unavailable") from exc


def _commands(request: _Request, address: int) -> tuple[bytes, ...]:
    target = 0x80 | address
    if isinstance(request, PtzRecallRequest) or request.kind is PtzControlKind.STORE_PRESET:
        recall = isinstance(request, PtzRecallRequest)
        if not request.preset or not request.preset.remote_token:
            raise PtzExecutionError(
                "ptz_visca_absolute_position_unsupported" if recall else "ptz_preset_target_required"
            )
        token = request.preset.remote_token
        try:
            number = int(token, 10 if token.isdecimal() else 0)
        except ValueError as exc:
            raise PtzExecutionError("ptz_visca_preset_number_invalid") from exc
        if not 0 <= number <= 127:
            raise PtzExecutionError("ptz_visca_preset_number_invalid")
        return (bytes((target, 1, 4, 0x3F, 2 if recall else 1, number, 0xFF)),)
    if request.kind is PtzControlKind.CREATE_PRESET:
        raise PtzExecutionError("ptz_preset_token_missing")
    pan, tilt, zoom = request.pan, request.tilt, request.zoom
    stop = request.kind is PtzControlKind.STOP
    commands = []
    if pan or tilt or stop:
        horizontal = 1 if pan < 0 else 2 if pan > 0 else 3
        vertical = 1 if tilt > 0 else 2 if tilt < 0 else 3
        commands.append(
            bytes(
                (
                    target,
                    1,
                    6,
                    1,
                    max(1, round(abs(pan) * 24)),
                    max(1, round(abs(tilt) * 23)),
                    horizontal,
                    vertical,
                    0xFF,
                )
            )
        )
    if zoom or stop:
        direction = 0x20 if zoom > 0 else 0x30 if zoom < 0 else 0
        commands.append(bytes((target, 1, 4, 7, direction | round(abs(zoom) * 7), 0xFF)))
    return tuple(commands)


def _remaining(request: _Request, cancellation: PtzCancellation, clock: Callable[[], float]) -> float:
    cancellation.raise_if_cancelled()
    remaining = request.remaining_seconds(clock)
    if not remaining:
        raise TimeoutError
    return remaining


def _send_commands(
    request: _Request,
    address: int,
    cancellation: PtzCancellation,
    clock: Callable[[], float],
    send: Callable[[bytes, float], None],
) -> None:
    commands = _commands(request, address)
    stop = isinstance(request, PtzControlRequest) and request.kind is PtzControlKind.STOP
    failure = None
    for index, command in enumerate(commands):
        budget = _remaining(request, cancellation, clock)
        try:
            send(command, budget / (len(commands) - index) if stop else budget)
        except (PtzExecutionError, OSError) as exc:
            if not stop:
                raise
            # Both motors must get a stop attempt even if one fails to acknowledge.
            failure = exc
    if failure:
        raise failure


class ViscaIpPtzAdapter:
    protocol = PtzProtocol.VISCA_IP

    def __init__(self, *, transport: ViscaIpTransport, clock: Callable[[], float] = time.monotonic) -> None:
        self._transport = transport
        self._clock = clock
        self._lock = threading.Lock()
        self._sequence = 0

    def recall(self, request: PtzRecallRequest, cancellation: PtzCancellation) -> None:
        self._send(request, cancellation)

    def control(self, request: PtzControlRequest, cancellation: PtzCancellation) -> None:
        self._send(request, cancellation)

    def _send(self, request: _Request, cancellation: PtzCancellation) -> None:
        binding = request.binding
        if not isinstance(binding, ViscaIpPtzBinding):
            raise PtzExecutionError("ptz_binding_mismatch")

        def send(command: bytes, timeout: float) -> None:
            with self._lock:
                sequence = self._sequence
                self._sequence = (sequence + 1) & 0xFFFFFFFF
            self._transport.transact(
                host=binding.host,
                port=binding.port,
                transport=binding.transport,
                sequence=sequence,
                command=command,
                timeout_seconds=timeout,
                cancellation=cancellation,
            )

        _send_commands(request, 1, cancellation, self._clock, send)


class ViscaSerialPtzAdapter:
    protocol = PtzProtocol.VISCA_SERIAL

    def __init__(
        self, *, transport: ViscaSerialTransport, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._transport = transport
        self._clock = clock
        self._guard = threading.Lock()
        self._devices: WeakValueDictionary[str, threading.Lock] = WeakValueDictionary()

    def recall(self, request: PtzRecallRequest, cancellation: PtzCancellation) -> None:
        self._send(request, cancellation)

    def control(self, request: PtzControlRequest, cancellation: PtzCancellation) -> None:
        self._send(request, cancellation)

    def _send(self, request: _Request, cancellation: PtzCancellation) -> None:
        binding = request.binding
        if not isinstance(binding, ViscaSerialPtzBinding):
            raise PtzExecutionError("ptz_binding_mismatch")

        def send(command: bytes, timeout: float) -> None:
            self._transport.transact(
                device_id=binding.device_id,
                baud_rate=binding.baud_rate,
                response_address=(8 + binding.camera_address) << 4,
                command=command,
                timeout_seconds=timeout,
                cancellation=cancellation,
            )

        # Different addresses on the same serial bus share one transaction at a time.
        with self._guard:
            lock = self._devices.setdefault(os.path.normcase(binding.device_id), threading.Lock())
        while not lock.acquire(timeout=min(0.05, _remaining(request, cancellation, self._clock))):
            cancellation.raise_if_cancelled()
        try:
            _send_commands(request, binding.camera_address, cancellation, self._clock, send)
        finally:
            lock.release()
