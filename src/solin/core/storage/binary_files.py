from __future__ import annotations

import errno
import logging
import os
from pathlib import Path
import sys
import tempfile

log = logging.getLogger(__name__)


class ImmutablePublicationIncomplete(OSError):
    """The exact payload became visible, but publication did not finish cleanly."""


def move_file_exclusive(source: Path, destination: Path) -> bool:
    """Publish without replacement and return whether the source was removed."""
    if os.name == "nt":
        source.rename(destination)
        return True

    # Use the native rename when possible, including on filesystems without hard links.
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    source_bytes, destination_bytes = os.fsencode(source), os.fsencode(destination)
    if sys.platform == "darwin":
        rename = libc.renamex_np
        rename.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
        result = rename(source_bytes, destination_bytes, 0x04)  # RENAME_EXCL
    elif sys.platform == "linux" and hasattr(libc, "renameat2"):
        rename = libc.renameat2
        rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
        result = rename(-100, source_bytes, -100, destination_bytes, 1)  # AT_FDCWD, RENAME_NOREPLACE
    else:
        result = -1
        ctypes.set_errno(errno.ENOSYS)
    if result == 0:
        return True
    error = ctypes.get_errno()
    if error not in {errno.ENOSYS, errno.ENOTSUP, errno.EINVAL}:
        raise OSError(error, os.strerror(error), destination)

    os.link(source, destination)
    try:
        source.unlink()
    except OSError:
        log.warning("Published %s but could not remove the staging link %s", destination, source, exc_info=True)
        return False
    return True


def write_bytes_atomic(
    path: str | Path,
    payload: bytes,
    *,
    mode: int = 0o600,
) -> None:
    """Durably replace one local binary file without exposing partial content."""

    if not isinstance(payload, bytes):
        raise TypeError("Binary file payload must be bytes")
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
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
            directory_descriptor = os.open(target.parent, os.O_RDONLY)
            try:
                os.fsync(directory_descriptor)
            finally:
                os.close(directory_descriptor)
    finally:
        temporary.unlink(missing_ok=True)


def publish_bytes_immutable(path: str | Path, payload: bytes, *, mode: int = 0o600) -> bool:
    """Publish *payload* once without replacing a concurrent writer.

    Returns ``True`` when this call created the file and ``False`` when an
    identical file already existed. A different existing payload is a
    conflict. The temporary file lives beside the target so publication stays
    on one filesystem.
    """

    if not isinstance(payload, bytes):
        raise TypeError("Binary file payload must be bytes")
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        dir=target.parent,
    )
    temporary = Path(temporary_name)
    verified = False
    try:
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            if os.name != "nt":
                temporary.chmod(mode)
            try:
                if os.name == "nt":
                    os.rename(temporary, target)
                else:
                    os.link(temporary, target)
            except FileExistsError:
                if target.read_bytes() != payload:
                    raise
                verified = True
                return False
            verified = True
            if os.name != "nt":
                target.chmod(mode)
                directory_descriptor = os.open(target.parent, os.O_RDONLY)
                try:
                    os.fsync(directory_descriptor)
                finally:
                    os.close(directory_descriptor)
            return True
        finally:
            temporary.unlink(missing_ok=True)
    except OSError as exc:
        if verified:
            raise ImmutablePublicationIncomplete(
                f"Immutable file content was published, but finalization failed: {target}"
            ) from exc
        raise
