"""Durable local file replacement."""

import os
import tempfile
from pathlib import Path


def sync_directory(directory: Path) -> None:
    if os.name != "nt":
        descriptor = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def write_bytes_atomic(
    path: str | Path,
    payload: bytes,
    *,
    mode: int = 0o600,
    suffix: str = ".tmp",
) -> None:
    """Durably replace one local binary file without exposing partial content."""

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=suffix,
        dir=target.parent,
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        if os.name != "nt":
            temporary.chmod(mode)
        os.replace(temporary, target)
        if os.name != "nt":
            target.chmod(mode)
            sync_directory(target.parent)
    finally:
        temporary.unlink(missing_ok=True)
