# pyright: strict
from __future__ import annotations

import os
import tempfile
from pathlib import Path

from solin.core import atomic


class ImmutablePublicationIncomplete(OSError):
    """The exact payload became visible, but publication did not finish cleanly."""


WATCHED_FOLDER_STAGING_SUFFIX = ".solin-stage"


def is_watched_folder_staging_path(path: str | Path) -> bool:
    return Path(path).name.endswith(WATCHED_FOLDER_STAGING_SUFFIX)


def write_bytes_atomic(path: str | Path, payload: bytes, *, mode: int = 0o600) -> None:
    atomic.write_bytes_atomic(path, payload, mode=mode, suffix=WATCHED_FOLDER_STAGING_SUFFIX)


def publish_bytes_immutable(path: str | Path, payload: bytes, *, mode: int = 0o600) -> bool:
    """Publish *payload* once without replacing a concurrent writer.

    Returns ``True`` when this call created the file and ``False`` when an
    identical file already existed. A different existing payload is a
    conflict. The temporary file lives beside the target so publication stays
    on one filesystem.
    """

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=WATCHED_FOLDER_STAGING_SUFFIX,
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
                if target.is_symlink() or target.read_bytes() != payload:
                    raise
                verified = True
                return False
            verified = True
            if os.name != "nt":
                target.chmod(mode)
                atomic.sync_directory(target.parent)
            return True
        finally:
            temporary.unlink(missing_ok=True)
    except OSError as exc:
        if verified:
            raise ImmutablePublicationIncomplete(
                f"Immutable file content was published, but finalization failed: {target}"
            ) from exc
        raise
