"""Profile-scoped recording reservations and recovery for the serialized scene worker."""

import errno
import logging
import os
import re
import secrets
import shutil
import sqlite3
import stat
import sys
from collections.abc import Iterator
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

from PySide6.QtCore import QStandardPaths

_MINIMUM_FREE_BYTES = 256 * 1024**2
_log = logging.getLogger(__name__)


def default_directory() -> Path:
    """Resolve the preferred folder without creating it during startup."""
    location = QStandardPaths.StandardLocation
    for kind in (location.MoviesLocation, location.DocumentsLocation):
        root = Path(QStandardPaths.writableLocation(kind))
        if root.is_absolute():
            return root / "Solin"
    return Path.home() / "Solin"


@dataclass(frozen=True, slots=True)
class Reservation:
    staging: Path
    destination: Path


def _workspace(destination: Path) -> Path:
    return destination.with_name(f"{destination.name}.part")


def _allocate(directory: Path) -> Reservation:
    if not directory.is_absolute():
        raise ValueError("Recording directory must be absolute")
    directory.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(directory).free < _MINIMUM_FREE_BYTES:
        raise OSError("Insufficient space for recording")
    # Creating a subdirectory and creating a file can require different permissions.
    with NamedTemporaryFile(dir=directory, prefix=".solin-recording-"):
        pass
    stem = datetime.now().strftime("Solin %Y-%m-%d %H-%M-%S")
    token = secrets.token_hex(32)
    for number in range(1, 10_001):
        suffix = "" if number == 1 else f" ({number})"
        destination = directory / f"{stem}{suffix}.mp4"
        if destination.exists(follow_symlinks=False):
            continue
        workspace = _workspace(destination)
        try:
            workspace.mkdir(mode=0o700)
        except FileExistsError:
            continue
        return Reservation(workspace / f"{token}.mp4", destination)
    raise OSError("Could not allocate a unique recording filename")


def _staged_size(reservation: Reservation) -> int | None:
    """Only inspect a private muxer file, never a substitute path from a damaged journal."""
    staged, destination = reservation.staging, reservation.destination
    workspace = staged.parent
    if (
        not destination.is_absolute()
        or destination.suffix != ".mp4"
        or workspace != _workspace(destination)
        or not re.fullmatch(r"[0-9a-f]{64}\.mp4", staged.name)
    ):
        raise ValueError("Invalid recording journal entry")
    try:
        if not stat.S_ISDIR(workspace.lstat().st_mode) or workspace.is_junction():
            raise ValueError("Invalid recording workspace")
        info = staged.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Invalid staging file")
    return info.st_size


def _release_if_empty(reservation: Reservation) -> bool:
    size = _staged_size(reservation)
    if size:
        return False
    if size == 0:
        reservation.staging.unlink(missing_ok=True)
    with suppress(OSError):  # Another file in the workspace must survive.
        reservation.staging.parent.rmdir()
    return True


def _rename_exclusive(source: Path, destination: Path) -> bool:
    """Use native no-replace moves even on volumes without hard links."""
    if os.name == "nt":
        source.rename(destination)
        return True

    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    src, dst = os.fsencode(source), os.fsencode(destination)
    if sys.platform == "darwin":
        rename = libc.renamex_np
        rename.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
        result = rename(src, dst, 0x04)  # RENAME_EXCL
    elif sys.platform == "linux" and hasattr(libc, "renameat2"):
        rename = libc.renameat2
        rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
        result = rename(-100, src, -100, dst, 1)  # AT_FDCWD, RENAME_NOREPLACE
    else:
        return False
    if result == 0:
        return True
    error = ctypes.get_errno()
    if error in {errno.ENOSYS, errno.ENOTSUP, errno.EINVAL}:
        return False
    raise OSError(error, os.strerror(error), destination)


def _publish_exclusive(reservation: Reservation) -> None:
    source, destination = reservation.staging, reservation.destination
    if not _rename_exclusive(source, destination):
        os.link(source, destination, follow_symlinks=False)
        try:
            source.unlink()
        except OSError:
            _log.warning("Published recording but could not remove staging link", exc_info=True)
    with suppress(OSError):
        source.parent.rmdir()


class RecordingFiles:
    """Journal before starting the muxer. Call interrupted only at session startup."""

    def __init__(self, database: Path, profile: str) -> None:
        self._database = database
        self._profile = profile

    @contextmanager
    def _journal(self) -> Iterator[sqlite3.Connection]:
        try:
            with closing(sqlite3.connect(self._database)) as db, db:
                db.execute("PRAGMA foreign_keys=ON")
                yield db
        except sqlite3.Error as error:
            raise OSError("Recording recovery journal unavailable") from error

    def reserve(self, directory: Path) -> Reservation:
        """Create the private workspace. The muxer creates the MP4 at staging."""
        reservation = _allocate(directory)
        try:
            with self._journal() as db:
                db.execute(
                    "INSERT INTO recording_journal(profile_id, staging, destination) VALUES (?, ?, ?)",
                    (self._profile, str(reservation.staging), str(reservation.destination)),
                )
        except (OSError, ValueError):
            with suppress(OSError):
                reservation.staging.parent.rmdir()
            raise
        return reservation

    def _owns(self, reservation: Reservation) -> bool:
        with self._journal() as db:
            return (
                db.execute(
                    "SELECT 1 FROM recording_journal WHERE profile_id=? AND staging=? AND destination=?",
                    (self._profile, str(reservation.staging), str(reservation.destination)),
                ).fetchone()
                is not None
            )

    def _forget(self, paths: list[Path]) -> None:
        try:
            with self._journal() as db:
                db.executemany(
                    "DELETE FROM recording_journal WHERE profile_id=? AND staging=?",
                    ((self._profile, str(path)) for path in paths),
                )
        except OSError:
            # The filesystem outcome is final. Retry stale entries at the next startup.
            _log.warning("Could not prune the recording recovery journal", exc_info=True)

    def publish(self, reservation: Reservation) -> Path:
        """Publish only after the muxer has confirmed finalization and released the file."""
        if not self._owns(reservation):
            raise ValueError("Unknown recording reservation")
        if not _staged_size(reservation):
            raise OSError("Missing or empty recording")
        _publish_exclusive(reservation)
        self._forget([reservation.staging])
        return reservation.destination

    def interrupt(self, reservation: Reservation) -> Path | None:
        """Preserve unfinished bytes and release reservations for failed starts."""
        if not self._owns(reservation):
            return None
        if not _release_if_empty(reservation):
            return reservation.staging
        self._forget([reservation.staging])
        return None

    def interrupted(self) -> Path | None:
        """Return the oldest surviving recording without consuming the recovery notice."""
        with self._journal() as db:
            entries = db.execute(
                "SELECT staging, destination FROM recording_journal WHERE profile_id=? ORDER BY id",
                (self._profile,),
            ).fetchall()
        first = None
        stale: list[Path] = []
        for staging, destination in entries:
            reservation = Reservation(Path(staging), Path(destination))
            try:
                if _release_if_empty(reservation):
                    stale.append(reservation.staging)
                elif first is None:
                    first = reservation.staging
            except (ValueError, OSError):
                _log.warning("Could not inspect a pending recording", exc_info=True)
        if stale:
            self._forget(stale)
        return first
