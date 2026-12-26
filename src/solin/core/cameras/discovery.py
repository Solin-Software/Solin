"""Worker-side camera inventory in a disposable metadata-only native process."""

import json
import os
import subprocess
import sys
from concurrent.futures import CancelledError
from tempfile import TemporaryFile
from threading import Event
from time import monotonic

from solin.core.releases.runtime import is_packaged

from .modes import MAX_DEVICES, MAX_MODES, Mode, valid_size, validate_ranges
from .ownership import child_ownership, parent_guard

DISCOVERY_ARGUMENT = "--camera-discovery"
_SIZE_ENV = "SOLIN_CAMERA_DISCOVERY_SIZE"
type SizeQuery = tuple[str, int, int]
_TIMEOUT = 15.0
_MAX_RESPONSE = 16 * 1024 * 1024


def _command() -> list[str]:
    if is_packaged():
        return [sys.executable, DISCOVERY_ARGUMENT]
    return [sys.executable, "-m", "solin.core.cameras.discovery"]


def _valid_query(size: SizeQuery) -> bool:
    return (
        isinstance(size, tuple)
        and len(size) == 3
        and isinstance(size[0], str)
        and 0 < len(size[0]) <= 1024
        and "\0" not in size[0]
        and valid_size(size[1], size[2])
    )


def _decode(payload: bytes, size: SizeQuery | None = None) -> list[dict]:
    if len(payload) > _MAX_RESPONSE:
        raise ValueError("Camera inventory exceeds response budget")
    value = json.loads(payload)
    if not isinstance(value, list) or len(value) > MAX_DEVICES:
        raise ValueError("Invalid camera inventory")
    seen = set()
    for item in value:
        required = {"id", "name", "modes"}
        if (
            not isinstance(item, dict)
            or not required <= item.keys() <= required | {"customSize", "rateRanges"}
            or type(item.get("customSize", False)) is not bool
        ):
            raise ValueError("Invalid camera entry")
        if (
            not all(
                isinstance(item[key], str) and 0 < len(item[key]) <= 1024 and "\0" not in item[key]
                for key in ("id", "name")
            )
            or item["id"] in seen
        ):
            raise ValueError("Invalid camera identity")
        seen.add(item["id"])
        modes = item["modes"]
        if not isinstance(modes, list) or len(modes) > MAX_MODES:
            raise ValueError("Invalid camera modes")
        samples = [Mode(**mode) for mode in modes]
        validate_ranges(item.get("rateRanges", []), samples)
        if size is not None and (
            item["id"] != size[0] or not samples or any((m.width, m.height) != size[1:] for m in samples)
        ):
            raise ValueError("Mismatched camera size response")
    return value


def discover(
    *, cancel: Event | None = None, deadline: float | None = None, size: SizeQuery | None = None
) -> list[dict]:
    """Scan devices, or probe only the selected V4L2 device at one resolution."""
    now = monotonic()
    deadline = min(now + _TIMEOUT, deadline) if deadline is not None else now + _TIMEOUT
    if cancel is not None and cancel.is_set():
        raise CancelledError
    if deadline <= now:
        raise TimeoutError("Camera discovery expired before launch")
    if size is not None and not _valid_query(size):
        return []
    try:
        with TemporaryFile() as output, child_ownership() as env:
            if size is None:
                env.pop(_SIZE_ENV, None)
            else:
                env[_SIZE_ENV] = json.dumps(size)
            child = subprocess.Popen(
                _command(),
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.DEVNULL,
                env=env,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            )
            try:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise CancelledError
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise TimeoutError("Camera discovery timed out")
                    try:
                        status = child.wait(timeout=remaining if cancel is None else min(remaining, 0.05))
                        break
                    except subprocess.TimeoutExpired:
                        continue
                if status:
                    raise RuntimeError("Native camera inventory unavailable")
                output.seek(0)
                devices = _decode(output.read(_MAX_RESPONSE + 1), size)
                if cancel is not None and cancel.is_set():
                    raise CancelledError
                if monotonic() >= deadline:
                    raise TimeoutError("Camera discovery timed out")
                return devices
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=2)
    except TimeoutError:
        raise
    except (OSError, ValueError, TypeError, RecursionError, subprocess.SubprocessError) as error:
        raise RuntimeError("Could not read native camera inventory") from error


def _inventory() -> list[dict]:
    raw = os.environ.pop(_SIZE_ENV, None)
    if raw is not None:
        if not sys.platform.startswith("linux"):
            return []
        from . import v4l2

        if len(raw) > 16384:
            raise ValueError("Camera query too large")
        query = json.loads(raw)
        if not isinstance(query, list) or not _valid_query(tuple(query)):
            raise ValueError("Invalid camera size query")
        return v4l2.inventory(tuple(query))
    if sys.platform == "win32":
        from .directshow import inventory
    elif sys.platform == "darwin":
        from .avfoundation import inventory
    elif sys.platform.startswith("linux"):
        from .v4l2 import inventory
    else:
        raise RuntimeError("Unsupported camera backend")
    return inventory()


def main() -> int:
    from solin.core.media.protocol import reserve_protocol_stream

    with reserve_protocol_stream() as output, parent_guard():
        encoder = json.JSONEncoder(separators=(",", ":"), ensure_ascii=False)
        payload = bytearray()
        for chunk in encoder.iterencode(_inventory()):
            payload.extend(chunk.encode())
            if len(payload) > _MAX_RESPONSE:
                return 1
        output.write(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
