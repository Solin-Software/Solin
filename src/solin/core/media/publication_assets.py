"""Immutable publication images shared by every profile of a database."""

from __future__ import annotations

import errno
import hashlib
import os
import re
import stat
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from threading import Lock, RLock
from types import TracebackType
from typing import Self
from weakref import WeakValueDictionary

from .catalog import MediaCatalog
from .deletion import DeletionReason, FileIdentity, MediaDeletionError, MediaInUseError, delete_file

_DIGEST = re.compile(r"[0-9a-f]{64}")
_IMAGES = frozenset(
    {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tiff", ".tif", ".avif", ".ico", ".svg"}
)
type _Paths = Collection[str | Path]


@dataclass(frozen=True, slots=True)
class CachedMediaItem:
    path: str
    filename: str
    display_title: str
    identity: FileIdentity | None = field(compare=False)
    size: int = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "size", self.identity.size if self.identity else 0)


@dataclass
class _RootState:
    lock: RLock = field(default_factory=RLock)
    pins: dict[object, set[str]] = field(default_factory=dict)


_ROOTS: WeakValueDictionary[Path, _RootState] = WeakValueDictionary()
# Never hold this lock during I/O. A receipt can retire a lease on the GUI thread.
_PINS = Lock()


def image_filename(name: str) -> str:
    path = PurePosixPath(name)
    if (
        path.is_absolute()
        or ".." in path.parts
        or any(c in name for c in ("\\", ":", "\0"))
        or path.suffix.lower() not in _IMAGES
    ):
        raise ValueError("Invalid publication image name")
    return path.name


def _regular(path: Path) -> os.stat_result:
    info = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or getattr(info, "st_reparse_tag", 0):
        raise OSError(errno.EPERM, "Unsafe publication file", str(path))
    return info


def _adopt_bytes(path: Path) -> bytes:
    if _regular(path).st_size > 32 * 1024**2:
        raise ValueError("Oversized publication image")
    return path.read_bytes()


def _write_once(path: Path, data: bytes) -> None:
    """Publish a fully flushed sibling without replacing another publisher's file."""
    with NamedTemporaryFile(dir=path.parent, delete_on_close=False) as output:
        output.write(data)
        output.flush()
        os.fsync(output.fileno())
        output.close()
        if os.name == "nt":
            os.rename(output.name, path)
        else:
            os.link(output.name, path)
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)


class PublicationAssetLease:
    """One preparation through commit or abandonment, safe to close on another thread."""

    def __init__(self, store: PublicationAssetStore) -> None:
        self._store = store
        self._token = object()
        self._state: _RootState | None = None
        self._closed = False

    def __enter__(self) -> Self:
        self._check_open()
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None:
        self.close()

    def _check_open(self) -> None:
        if self._closed:
            raise RuntimeError("Publication asset lease is closed")

    def _pin(self, identifiers: Collection[str]) -> None:
        state = self._store._state
        with _PINS:
            self._check_open()
            self._state = state
            state.pins.setdefault(self._token, set()).update(identifiers)

    def close(self) -> None:
        with _PINS:
            self._closed = True
            if self._state is not None:
                self._state.pins.pop(self._token, None)
                self._state = None

    def publish(
        self, filename: str, data: bytes, *, title: str = "", expected_sha256: str | None = None
    ) -> tuple[str, str]:
        self._check_open()
        with self._store._state.lock:
            result = self._store.publish(filename, data, title=title, expected_sha256=expected_sha256)
            self._pin((result[1],))
            return result

    def adopt(
        self, source: str | Path, *, expected_sha256: str, filename: str, title: str = ""
    ) -> tuple[str, str]:
        self._check_open()
        path = Path(source)
        return self.publish(filename, _adopt_bytes(path), title=title, expected_sha256=expected_sha256)

    def path_for(self, digest: str) -> str:
        self._check_open()
        with self._store._state.lock:
            path = self._store.path_for(digest)
            if path:
                self._pin((digest,))
            return path


class PublicationAssetStore:
    """Only worker operations access the catalog and resolve the binary directory."""

    def __init__(self, database: Path) -> None:
        self.catalog = MediaCatalog(database)
        self._directory = self.catalog.images.absolute()

    @cached_property
    def root(self) -> Path:
        return self._directory.parent.resolve() / self._directory.name

    @cached_property
    def _state(self) -> _RootState:
        root = self.root
        with _PINS:
            return _ROOTS.setdefault(root, _RootState())

    def lease(self, paths: _Paths = ()) -> PublicationAssetLease:
        lease = PublicationAssetLease(self)
        if paths:
            with self._state.lock:
                lease._pin(self._pin_ids(paths))
        return lease

    def adopt(
        self, source: str | Path, *, expected_sha256: str, filename: str, title: str = ""
    ) -> tuple[str, str]:
        """Copy an existing image only after verifying its persisted identity."""
        path = Path(source)
        return self.publish(filename, _adopt_bytes(path), title=title, expected_sha256=expected_sha256)

    def publish(
        self, filename: str, data: bytes, *, title: str = "", expected_sha256: str | None = None
    ) -> tuple[str, str]:
        """The first publisher fixes the original filename, title and extension."""
        filename = image_filename(filename)
        if not isinstance(data, bytes) or not isinstance(title, str):
            raise TypeError("Expected image bytes and a text title")
        digest = hashlib.sha256(data).hexdigest()
        if not data or (expected_sha256 is not None and digest != expected_sha256):
            raise ValueError("Missing or mismatched publication image")
        with self._state.lock:
            self._check_root()
            self.root.mkdir(parents=True, exist_ok=True)
            entry = self.catalog.get("image", digest)
            if not entry:
                # A foreign file at the destination must never become eligible for collection.
                candidate = self.root / (digest + Path(filename).suffix.lower())
                if candidate.exists() or candidate.is_symlink():
                    self._verify(candidate, digest)
            if not entry or not entry.size:
                entry = self.catalog.register_images([(digest, filename, title.strip(), len(data))])[digest]
            target = self.root / entry.basename
            try:
                self._verify(target, digest)
            except FileNotFoundError:
                try:
                    _write_once(target, data)
                except FileExistsError:
                    self._verify(target, digest)
            return str(target), digest

    @staticmethod
    def _verify(path: Path, digest: str) -> None:
        _regular(path)
        with path.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != digest:
                raise FileExistsError(errno.EEXIST, "Conflicting publication image", str(path))

    def path_for(self, digest: str) -> str:
        """Look up verified bytes by SHA-256. Missing images and tombstones return an empty path."""
        if not _DIGEST.fullmatch(digest):
            raise ValueError("Invalid publication image digest")
        with self._state.lock:
            self._check_root()
            try:
                entry = self.catalog.get("image", digest)
                if not entry:
                    return ""
                path = self.root / entry.basename
                self._verify(path, digest)
            except FileNotFoundError:
                return ""
            return str(path)

    def _check_root(self) -> None:
        if self.root.is_symlink() or self.root.is_junction():
            raise ValueError("Unsafe publication asset directory")

    def asset_id(self, path: str | Path) -> str:
        candidate = Path(path)
        if (
            candidate.parent == self.root
            and candidate.suffix in _IMAGES
            and _DIGEST.fullmatch(candidate.stem)
        ):
            return candidate.stem
        return ""

    def owns(self, path: str | Path) -> bool:
        return bool(self.asset_id(path))

    def _pin_ids(self, paths: _Paths) -> set[str]:
        return {
            value
            for path in paths
            if (value := str(path) if _DIGEST.fullmatch(str(path)) else self.asset_id(path))
        }

    def _pinned(self) -> set[str]:
        state = self._state
        with _PINS:
            return set().union(*state.pins.values())

    def _items(self) -> list[CachedMediaItem]:
        self._check_root()
        items = []
        for entry in self.catalog.entries("image"):
            image = self.root / entry.basename
            try:
                identity = FileIdentity.from_stat(image, _regular(image))
            except FileNotFoundError:
                identity = None
            items.append(CachedMediaItem(str(image), entry.filename, entry.title or entry.filename, identity))
        return items

    def list_items(self) -> list[CachedMediaItem]:
        with self._state.lock:
            return sorted(
                (item for item in self._items() if item.size), key=lambda item: item.display_title.casefold()
            )

    def remove(self, path: str | Path, *, expected: FileIdentity | None = None) -> bool:
        digest = self.asset_id(path)
        with self._state.lock:
            if not digest or self.path_for(digest) != str(path):
                return False
            if digest in self._pinned():
                raise MediaDeletionError(Path(path), DeletionReason.PROTECTED, errno.EBUSY)
            delete_file(Path(path), expected=expected)
            return True

    def collect(self, references: Callable[[], _Paths], *, retain_images: bool = False) -> list[str]:
        """Pin before reading owners so a concurrent commit cannot fall between snapshots."""
        removed = []
        with self._state.lock:
            keep = self._pinned() | self._pin_ids(references())
            expired = []
            for item in self._items():
                path = Path(item.path)
                if path.stem in keep or (item.size and retain_images):
                    continue
                if item.size:
                    try:
                        delete_file(path, expected=item.identity)
                    except MediaInUseError:
                        continue
                    removed.append(item.path)
                expired.append(path.stem)
            self.catalog.forget("image", expired)
        return removed
