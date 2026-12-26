# pyright: strict
"""Worker-side exclusion between local media consumers and physical removal."""

import errno
import os
import stat
import sys
from collections.abc import Callable, Generator, Iterable
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from threading import Lock
from typing import Self
from unicodedata import normalize


class DeletionReason(StrEnum):
    IN_USE = "in_use"
    BUSY = "busy"
    MISSING = "missing"
    CHANGED = "changed"
    PROTECTED = "protected"
    PERMISSION_DENIED = "permission_denied"
    IO = "io"


class MediaDeletionError(OSError):
    def __init__(self, path: Path, reason: DeletionReason, code: int = errno.EIO):
        super().__init__(code, reason.value, str(path))
        self.path = path
        self.reason = reason


class MediaInUseError(MediaDeletionError):
    """Only IN_USE indicates a consumer. BUSY indicates an overlapping reservation."""

    def __init__(self, path: Path, *, deleting: bool):
        super().__init__(path, DeletionReason.BUSY if deleting else DeletionReason.IN_USE, errno.EBUSY)


@contextmanager
def _errors(path: Path) -> Generator[None]:
    try:
        yield
    except MediaDeletionError:
        raise
    except OSError as exc:
        if isinstance(exc, FileNotFoundError):
            reason = DeletionReason.MISSING
        elif isinstance(exc, PermissionError):
            reason = DeletionReason.PERMISSION_DENIED
        else:
            reason = DeletionReason.IO
        raise MediaDeletionError(path, reason, exc.errno or errno.EIO) from exc


@dataclass(frozen=True, slots=True)
class FileIdentity:
    """A worker snapshot for revalidating a confirmed regular file before unlink."""

    path: Path
    size: int
    modified: int
    inode: int
    device: int

    @classmethod
    def from_stat(cls, path: Path, info: os.stat_result) -> Self:
        if not stat.S_ISREG(info.st_mode):
            raise MediaDeletionError(path, DeletionReason.PROTECTED, errno.EPERM)
        return cls(path, info.st_size, info.st_mtime_ns, info.st_ino, info.st_dev)

    @classmethod
    def capture(cls, path: Path) -> Self:
        with _errors(path):
            return cls.from_stat(path, path.lstat())


def _key(path: Path) -> Path:
    if sys.platform == "darwin":
        return Path(normalize("NFC", str(path)).casefold())
    return path


@dataclass(frozen=True, slots=True)
class _Target:
    paths: frozenset[Path]
    file_id: tuple[int, int] | None

    @classmethod
    def resolve(cls, path: Path) -> Self:
        # Protect both a link's location and its destination, including parent aliases.
        with _errors(path):
            if "\0" in str(path):
                raise MediaDeletionError(path, DeletionReason.PROTECTED, errno.EINVAL)
            paths = frozenset((_key(Path(os.path.abspath(path))), _key(path.resolve())))
            try:
                info = path.stat()
            except FileNotFoundError:
                return cls(paths, None)
            return cls(paths, (info.st_dev, info.st_ino) if info.st_ino else None)

    def overlaps(self, other: Self) -> bool:
        if self.file_id and self.file_id == other.file_id:
            return True
        return any(a.is_relative_to(b) or b.is_relative_to(a) for a in self.paths for b in other.paths)


# The lock protects admission only. Resolution, file operations and callbacks can block.
_LOCK = Lock()
_USERS: dict[object, _Target] = {}
_DELETING: set[_Target] = set()


def _check_available(path: Path, target: _Target) -> None:
    if any(target.overlaps(other) for other in _DELETING):
        raise MediaInUseError(path, deleting=True)


class MediaLease:
    """Pin one local source until its consumer releases it, possibly on another thread."""

    def __init__(self) -> None:
        self._token = object()

    def pin(self, path: Path) -> None:
        target = _Target.resolve(path)
        with _LOCK:
            _check_available(path, target)
            _USERS[self._token] = target

    @property
    def pinned(self) -> bool:
        with _LOCK:
            return self._token in _USERS

    def release(self) -> None:
        with _LOCK:
            _USERS.pop(self._token, None)


@contextmanager
def deletion_guard(path: Path) -> Generator[None]:
    """Reserve a file or subtree through owner validation, archival and removal.

    Owners authorize the path and perform their own mutation inside the guard.
    Reservations are process-local, nonblocking and never nest on overlapping paths.
    """
    with reserve_deletions((path,)), _errors(path):
        yield


@contextmanager
def reserve_deletions(paths: Iterable[Path]) -> Generator[None]:
    """Admit a batch atomically before its owner starts a storage transaction."""
    targets = {path: _Target.resolve(path) for path in paths}
    with _LOCK:
        for path, target in targets.items():
            _check_available(path, target)
            if any(target.overlaps(user) for user in _USERS.values()):
                raise MediaInUseError(path, deleting=False)
        _DELETING.update(targets.values())
    try:
        yield
    finally:
        with _LOCK:
            _DELETING.difference_update(targets.values())


def delete_file(
    path: Path, *, expected: FileIdentity | None = None, authorize: Callable[[], bool] | None = None
) -> None:
    """Remove an owner-authorized regular file, optionally matching a prior selection."""
    with deletion_guard(path):
        if authorize is not None and not authorize():
            raise MediaDeletionError(path, DeletionReason.PROTECTED, errno.EPERM)
        current = expected.capture(path) if expected is not None else FileIdentity.capture(path)
        if expected is not None and current != expected:
            raise MediaDeletionError(path, DeletionReason.CHANGED)
        path.unlink()
