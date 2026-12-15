"""Length-prefixed control messages. No audio, images or graphics handles on stdout."""

import json
import os
import struct
import sys
from typing import BinaryIO

VERSION = 1
_HEADER = struct.Struct(">I")
_LIMIT = 256 * 1024


def reserve_protocol_stream() -> BinaryIO:
    """Isolate the control pipe from native plugin diagnostics before loading OBS."""
    stdout = sys.stdout.fileno()
    descriptor = os.dup(stdout)
    try:
        if sys.stderr is not None:
            os.dup2(sys.stderr.fileno(), stdout)
        else:
            with open(os.devnull, "wb") as sink:
                os.dup2(sink.fileno(), stdout)
        return os.fdopen(descriptor, "wb")
    except BaseException:
        os.close(descriptor)
        raise


def encode(message: dict) -> bytes:
    body = json.dumps(message, allow_nan=False, separators=(",", ":")).encode()
    if len(body) > _LIMIT:
        raise ValueError("Oversized media command")
    return _HEADER.pack(len(body)) + body


def write_message(stream: BinaryIO, message: dict) -> None:
    stream.write(encode(message))
    stream.flush()


def frame_size(header: bytes | bytearray) -> int:
    (length,) = _HEADER.unpack_from(header)
    if not 0 < length <= _LIMIT:
        raise ValueError("Invalid media frame length")
    return length


def decode(body: bytes | bytearray) -> dict:
    data = json.loads(body.decode("utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("type"), str):
        raise ValueError("Malformed media message")
    return data


def read_message(stream: BinaryIO) -> dict | None:
    """Read one buffered stdin message, distinguishing clean EOF from truncation."""
    header = stream.read(_HEADER.size)
    if not header:
        return None
    if len(header) != _HEADER.size:
        raise EOFError("Truncated message header")
    length = frame_size(header)
    body = stream.read(length)
    if len(body) != length:
        raise EOFError("Truncated media message")
    return decode(body)
