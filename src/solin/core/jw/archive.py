"""Stream JWPUBs into a shared cache and extract bounded, private working copies."""

import hashlib
import json
import logging
import os
import re
import sqlite3
import stat
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import CancelledError
from contextlib import contextmanager
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import BinaryIO
from zipfile import ZipFile

from .transport import open_resource

_MAX_RETAINED_BYTES = 512 * 1024**2
_MAX_EXPANDED = 2 * 1024**3
_MAX_MEMBERS = 100_000
_MAX_IMAGE = 32 * 1024**2
_CHUNK = 256 * 1024
_LOCKS = tuple(threading.Lock() for _ in range(32))
_CACHE_LOCK = threading.Lock()
_ACTIVE: dict[Path, Path] = {}  # Private staging directory -> compressed archive
_log = logging.getLogger(__name__)
type Cancelled = Callable[[], bool]
type _Identity = tuple[str, str, str]


def check(cancelled: Cancelled) -> None:
    if cancelled():
        raise CancelledError()


def _archive_name(identity: _Identity) -> str:
    return hashlib.sha256(repr(identity).encode()).hexdigest() + ".jwpub"


def _regular(path: Path) -> os.stat_result | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    return info if stat.S_ISREG(info.st_mode) and info.st_nlink == 1 else None


@contextmanager
def _lease(cached: Path) -> Iterator[Path]:
    # Serialize registration with pruning, never the transfer or the consumer's work.
    with _CACHE_LOCK:
        temporary = TemporaryDirectory(dir=cached.parent, prefix=".jwpub-", ignore_cleanup_errors=True)
        stage = Path(temporary.name)
        _ACTIVE[stage] = cached
    try:
        with temporary:
            yield stage
    finally:
        with _CACHE_LOCK:
            del _ACTIVE[stage]
            if cached not in _ACTIVE.values():
                try:
                    info = _regular(cached)
                    if info and info.st_size > _MAX_RETAINED_BYTES:
                        cached.unlink()
                except OSError as exc:
                    _log.warning("Could not release JWPUB %s: %s", cached, exc)


def _discard_scratch(stage: Path) -> None:
    if stage.is_symlink() or stage.is_junction() or not stage.is_dir():
        return
    for name in ("download", "contents", "publication.db"):
        (stage / name).unlink(missing_ok=True)
    stage.rmdir()


def prune_archives(
    directory: Path,
    preferred: set[_Identity],
    cancelled: Cancelled,
    *,
    max_bytes: int = _MAX_RETAINED_BYTES,
    max_age_seconds: int = 30 * 86400,
) -> None:
    """Expire idle archives, then evict LRU within ordinary and preferred groups."""
    if max_bytes < 0 or max_age_seconds < 0:
        raise ValueError("Cache limits must be nonnegative")
    if cancelled() or directory.is_symlink() or directory.is_junction() or not directory.is_dir():
        return
    directory = directory.resolve()
    keep = {_archive_name(identity) for identity in preferred}
    cutoff = time.time() - max_age_seconds
    with _CACHE_LOCK:
        leased = set(_ACTIVE.values())
        total = 0
        candidates = []
        for path in directory.iterdir():
            if cancelled():
                return
            try:
                if re.fullmatch(r"\.jwpub-[a-z0-9_]{8}", path.name) and path not in _ACTIVE:
                    _discard_scratch(path)
                if not re.fullmatch(r"[0-9a-f]{64}\.jwpub", path.name):
                    continue
                info = _regular(path)
                if info is None:
                    continue
                total += info.st_size
                if path not in leased:
                    candidates.append(
                        (info.st_mtime >= cutoff, path.name in keep, info.st_mtime_ns, path, info.st_size)
                    )
            except OSError as exc:
                _log.warning("Could not inspect JWPUB cache entry %s: %s", path, exc)
        for fresh, _, _, path, size in sorted(candidates):
            if cancelled() or (fresh and total <= max_bytes):
                break
            try:
                path.unlink()
            except OSError as exc:
                _log.warning("Could not remove JWPUB %s: %s", path, exc)
            else:
                total -= size


def _checksum(stream: BinaryIO, cancelled: Cancelled) -> str:
    digest = hashlib.md5(usedforsecurity=False)
    while chunk := stream.read(_CHUNK):
        check(cancelled)
        digest.update(chunk)
    return digest.hexdigest()


def _download(url: str, target: Path, cancelled: Cancelled, progress: Callable[[int], None]) -> str:
    digest = hashlib.md5(usedforsecurity=False)
    check(cancelled)
    with open_resource(url) as response, target.open("xb") as output:
        size = response.headers.get("Content-Length")
        total = int(size) if size is not None else None
        if total is not None and total <= 0:
            raise ValueError("Invalid JWPUB size")
        done = 0
        last = 0
        while chunk := response.read(_CHUNK if total is None else min(_CHUNK, total - done + 1)):
            check(cancelled)
            done += len(chunk)
            if total is not None and done > total:
                raise ValueError("Oversized JWPUB")
            output.write(chunk)
            digest.update(chunk)
            if total and (percent := done * 100 // total) > last:
                last = percent
                progress(percent)
        if not done or (total is not None and total != done):
            raise ValueError("Incomplete JWPUB")
    return digest.hexdigest()


def _validate_name(name: str) -> None:
    for part in name.removesuffix("/").split("/"):
        if (
            not part
            or part.endswith((".", " "))
            or any(ord(char) < 32 or char in '\\:<>"|?*' for char in part)
            or re.fullmatch(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³])(?:\..*)?", part, re.I)
        ):
            raise ValueError("Invalid publication member")


@dataclass
class _Budget:
    members: int
    remaining: int

    def validate(self, archive: ZipFile, cancelled: Cancelled) -> None:
        self.members -= len(archive.infolist())
        if self.members < 0:
            raise ValueError("Too many JWPUB members")
        files: set[str] = set()
        directories: set[str] = set()
        explicit: set[str] = set()
        for member in archive.infolist():
            check(cancelled)
            _validate_name(member.orig_filename)
            mode = stat.S_IFMT(member.external_attr >> 16)
            directory = member.is_dir()
            if (
                member.orig_filename != member.filename
                or member.flag_bits & 1
                or member.external_attr & 0x400
                or mode not in {0, stat.S_IFDIR if directory else stat.S_IFREG}
                or (directory and member.file_size)
            ):
                raise ValueError("Unsupported JWPUB member")
            name = member.filename.removesuffix("/").casefold()
            parts = name.split("/")
            if len(parts) > 128:
                raise ValueError("Excessive JWPUB path depth")
            directories.update("/".join(parts[:i]) for i in range(1, len(parts)))
            if name in explicit or (not directory and name in directories):
                raise ValueError("Conflicting JWPUB members")
            explicit.add(name)
            (directories if directory else files).add(name)
            self.remaining -= member.file_size
            if self.remaining < 0:
                raise ValueError("JWPUB expansion exceeds budget")
        if files & directories:
            raise ValueError("JWPUB file conflicts with a directory")


def _copy(archive: ZipFile, member: str, target: Path, cancelled: Cancelled) -> None:
    with target.open("xb") as stream:
        _stream(archive, member, stream, cancelled)


def _stream(
    archive: ZipFile, member: str, stream: BinaryIO, cancelled: Cancelled, *, hash_content: bool = False
) -> str:
    digest = hashlib.sha256() if hash_content else None
    remaining = archive.getinfo(member).file_size
    with archive.open(member) as source:
        while chunk := source.read(min(_CHUNK, remaining + 1)):
            check(cancelled)
            remaining -= len(chunk)
            if remaining < 0:
                raise ValueError("Oversized JWPUB member")
            stream.write(chunk)
            if digest:
                digest.update(chunk)
    if remaining:
        raise ValueError("Incomplete JWPUB member")
    return digest.hexdigest() if digest else ""


@dataclass(frozen=True, slots=True)
class Archive:
    db: Path
    contents: ZipFile
    checksum: str
    cancelled: Cancelled

    def image(self, name: str) -> bytes | None:
        if not name:
            return None
        check(self.cancelled)
        _validate_name(name)
        if name not in self.contents.NameToInfo:
            return None
        member = self.contents.getinfo(name)
        if member.file_size > _MAX_IMAGE:
            raise ValueError("Oversized publication image")
        with BytesIO() as output:
            _stream(self.contents, name, output, self.cancelled)
            return output.getvalue()

    def extract(self, name: str, target: Path) -> str:
        with target.open("xb") as stream:
            return _stream(self.contents, name, stream, self.cancelled, hash_content=True)


def _unpack(path: Path | BinaryIO, stage: Path, cancelled: Cancelled, manifest: dict | None = None) -> Path:
    budget = _Budget(_MAX_MEMBERS, _MAX_EXPANDED)
    nested = stage / "contents"
    with ZipFile(path) as outer:
        budget.validate(outer, cancelled)
        if "contents" not in outer.NameToInfo:
            raise ValueError("Missing JWPUB contents")
        if manifest is not None and "manifest.json" in outer.NameToInfo:
            if outer.getinfo("manifest.json").file_size > 1024**2:
                raise ValueError("Oversized JWPUB manifest")
            with BytesIO() as output:
                _stream(outer, "manifest.json", output, cancelled)
                metadata = json.loads(output.getvalue())
            if not isinstance(metadata, dict) or not isinstance(metadata.get("publication", {}), dict):
                raise ValueError("Invalid JWPUB manifest")
            manifest.update(metadata.get("publication", {}))
        _copy(outer, "contents", nested, cancelled)
    db = stage / "publication.db"
    with ZipFile(nested) as inner:
        budget.validate(inner, cancelled)
        databases = [n for n in inner.namelist() if n.lower().endswith(".db")]
        requested = manifest.get("fileName") if manifest else None
        if requested in databases:
            databases = [requested]
        if len(databases) != 1:
            raise ValueError("Expected a single JWPUB database")
        _copy(inner, databases[0], db, cancelled)
    with db.open("rb") as stream:
        if stream.read(16) != b"SQLite format 3" + bytes(1):
            raise ValueError("Invalid JWPUB database")
    return db


@contextmanager
def local_archive(source: BinaryIO, cancelled: Cancelled) -> Iterator[tuple[Archive, dict]]:
    """Unpack a user-selected publication without reading or writing the shared cache."""
    check(cancelled)
    with TemporaryDirectory(prefix="solin-jwpub-") as directory:
        stage = Path(directory)
        manifest = {}
        db = _unpack(source, stage, cancelled, manifest)
        with ZipFile(stage / "contents") as contents:
            yield Archive(db, contents, "", cancelled), manifest


def _cached_database(cached: Path, stage: Path, expected: str, cancelled: Cancelled) -> Path | None:
    info = _regular(cached)
    if not info or not expected:
        return None
    # Verify and unpack the same handle even if another process replaces the path.
    with cached.open("rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())) or _checksum(stream, cancelled) != expected:
            return None
        return _unpack(stream, stage, cancelled)


@contextmanager
def open_archive(
    directory: Path,
    identity: _Identity,
    checksum: str,
    cancelled: Cancelled,
    *,
    url: str | None = None,
    progress: Callable[[int], None] = lambda _: None,
) -> Iterator[Archive]:
    """Open a verified cached revision. Only an explicit URL permits a download."""
    expected = checksum.lower()
    if expected and not re.fullmatch("[a-f0-9]{32}", expected):
        raise ValueError("Invalid JWPUB checksum")
    check(cancelled)
    directory.mkdir(parents=True, exist_ok=True)
    if directory.is_symlink() or directory.is_junction():
        raise ValueError("Invalid JWPUB cache directory")
    cached = directory.resolve() / _archive_name(identity)
    with _lease(cached) as stage:
        lock = _LOCKS[int(cached.name[:4], 16) % len(_LOCKS)]
        while not lock.acquire(timeout=0.1):
            check(cancelled)
        try:
            check(cancelled)
            actual = expected
            db = _cached_database(cached, stage, expected, cancelled)
            if db is None:
                if not url:
                    raise FileNotFoundError("No matching cached JWPUB revision")
                pending = stage / "download"
                actual = _download(url, pending, cancelled, progress)
                if expected and actual != expected:
                    raise ValueError("JWPUB checksum mismatch")
                db = _unpack(pending, stage, cancelled)
                check(cancelled)
                pending.replace(cached)
            try:
                if _regular(cached):
                    os.utime(cached, None)
            except OSError as exc:
                _log.warning("Could not refresh JWPUB %s: %s", cached, exc)
        finally:
            lock.release()
        check(cancelled)
        with ZipFile(stage / "contents") as contents:
            yield Archive(db, contents, actual, cancelled)


@contextmanager
def database(archive: Archive) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(archive.db.absolute().as_uri() + "?mode=ro&immutable=1", uri=True)
    try:
        conn.setconfig(sqlite3.SQLITE_DBCONFIG_TRUSTED_SCHEMA, False)
        conn.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)
        conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 32 * 1024**2)
        conn.row_factory = sqlite3.Row
        conn.set_progress_handler(archive.cancelled, 10000)
        yield conn
    except sqlite3.OperationalError:
        check(archive.cancelled)
        raise
    finally:
        conn.close()
