"""Bounded ZIP operations with one commit point per worker invocation."""

import hashlib
import io
import json
import math
import os
import shutil
import sqlite3
import stat
import zlib
from collections.abc import Callable, Iterator
from concurrent.futures import CancelledError
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import IO
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

MAX_ENTRIES = 10_000
MAX_MANIFEST = 16 * 1024**2
MAX_DATABASE = 64 * 1024**2
_MAX_EXPANDED = 64 * 1024**3
_CHUNK = 1024**2
type Cancel = Callable[[], bool]
type Progress = Callable[[str, int, int], None]


class TransferCancelled(CancelledError):
    """The worker stopped before publishing its result."""


@dataclass(frozen=True)
class Worker:
    should_cancel: Cancel | None
    progress: Progress | None

    def check(self) -> None:
        if self.should_cancel and self.should_cancel():
            raise TransferCancelled()

    def report(self, phase: str, done: int, total: int) -> None:
        if self.progress:
            self.progress(phase, done, total)
        self.check()

    def copy(self, src: IO[bytes], dst: IO[bytes] | None, size: int, phase: str = "media_bytes") -> str:
        self.report(phase, 0, size)
        digest = hashlib.sha256()
        done = 0
        while chunk := src.read(min(size - done + 1, _CHUNK)):
            done += len(chunk)
            if done > size:
                raise ValueError("Oversized asset")
            if dst:
                dst.write(chunk)
            digest.update(chunk)
            self.report(phase, done, size)
        if done != size:
            raise ValueError("Truncated asset")
        return digest.hexdigest()


class _ArchiveFile(io.BufferedReader):
    """Limit the central directory allocation before ZipFile builds its index."""

    def read(self, size: int | None = -1, /) -> bytes:
        if size is None or size < 0:
            size = os.fstat(self.fileno()).st_size - self.tell()
        if size > 4 * 1024**2 or size < 0:
            raise ValueError("Excessive ZIP index")
        return super().read(size)


def _validate_index(archive: ZipFile, worker: Worker) -> None:
    if not 0 < len(archive.infolist()) <= MAX_ENTRIES:
        raise ValueError("Invalid playlist entry count")
    seen = set()
    total = 0
    for info in archive.infolist():
        worker.check()
        name = info.orig_filename
        if (
            name != info.filename
            or ":" in name
            or "\\" in name
            or any(part in ("", ".", "..") for part in name.split("/"))
            or name.casefold() in seen
            or info.flag_bits & 1
            or stat.S_IFMT(info.external_attr >> 16) not in (0, stat.S_IFREG)
            or info.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
            or (info.compress_type == ZIP_STORED and info.compress_size != info.file_size)
        ):
            raise ValueError("Unsafe or ambiguous playlist entry")
        seen.add(name.casefold())
        total += info.file_size
        if total > _MAX_EXPANDED:
            raise ValueError("Playlist exceeds expansion limit")


def _space(directory: Path, size: int) -> None:
    if size + 64 * 1024**2 > shutil.disk_usage(directory).free:
        raise OSError("Insufficient space for playlist")


@dataclass
class Reader:
    archive: ZipFile
    staging: Path
    worker: Worker
    rollback: ExitStack

    def extract(self, info: ZipInfo, suffix: str, expected: str | None = None) -> Path:
        _space(self.staging, info.file_size)
        path = self.staging / (uuid4().hex + suffix)
        with self.archive.open(info) as src, path.open("xb") as dst:
            self.rollback.callback(path.unlink, missing_ok=True)
            actual = self.worker.copy(
                src, dst, info.file_size, "database" if suffix == ".db" else "media_bytes"
            )
        if expected is not None and actual != expected.lower():
            raise ValueError("Playlist checksum mismatch")
        return path

    def metadata(self, info: ZipInfo, limit: int) -> bytes:
        if info.file_size > limit:
            raise ValueError("Oversized playlist metadata")
        with self.archive.open(info) as src, io.BytesIO() as dst:
            self.worker.copy(src, dst, info.file_size, "metadata")
            return dst.getvalue()

    def manifest(self, info: ZipInfo) -> dict:
        value = json.loads(
            self.metadata(info, MAX_MANIFEST).decode("utf-8-sig"),
            object_pairs_hook=_unique,
            parse_constant=_finite,
            parse_float=_finite,
        )
        if not isinstance(value, dict):
            raise ValueError("Expected manifest object")
        return value


def _finite(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Invalid JSON number")
    return number


def _unique(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return result


@contextmanager
def reading(path: Path, staging: Path, worker: Worker) -> Iterator[Reader]:
    worker.check()
    with ExitStack() as rollback:
        try:
            with _ArchiveFile(io.FileIO(path, "rb")) as stream, ZipFile(stream) as archive:
                _validate_index(archive, worker)
                if staging.is_symlink() or staging.is_junction():
                    raise ValueError("Invalid staging directory")
                staging.mkdir(parents=True, exist_ok=True)
                # Retain the caller's spelling for lexical ownership checks (including Windows short paths).
                yield Reader(archive, staging, worker, rollback)
        except (BadZipFile, EOFError, NotImplementedError, zlib.error, RecursionError, sqlite3.Error) as exc:
            worker.check()
            raise ValueError("Invalid playlist archive") from exc
        worker.check()
        rollback.pop_all()


@dataclass
class Writer:
    archive: ZipFile
    output: Path
    worker: Worker
    total: int = 0

    def protect(self, source: Path) -> None:
        if source.resolve() == self.output or (
            self.output.exists() and source.exists() and source.samefile(self.output)
        ):
            raise ValueError("Destination would overwrite media")

    def stream(
        self, source: Path | bytes, name: str | None = None, *, expected: str | None = None
    ) -> tuple[int, str]:
        """Hash while copying, or hash alone for content deduplication."""
        self.worker.check()
        with ExitStack() as stack:
            if isinstance(source, bytes):
                size = len(source)
                src = io.BytesIO(source)
                before = None
            else:
                self.protect(source)
                before = source.stat()
                if not stat.S_ISREG(before.st_mode):
                    raise ValueError("Expected regular media file")
                src = stack.enter_context(source.open("rb"))
                size = before.st_size
            if self.total + size > _MAX_EXPANDED or len(self.archive.infolist()) >= MAX_ENTRIES:
                raise ValueError("Playlist exceeds size limit")
            dst = None
            if name is not None:
                self.total += size
                _space(self.output.parent, size)
                info = ZipInfo(name)
                info.file_size = size
                info.compress_type = self.archive.compression
                dst = stack.enter_context(self.archive.open(info, "w"))
            digest = self.worker.copy(src, dst, size, "archive" if name else "hash")
            if before is not None and isinstance(source, Path):
                after = source.stat()
                if not os.path.samestat(before, after) or before.st_mtime_ns != after.st_mtime_ns:
                    raise OSError("Media changed during export")
            if expected and digest != expected:
                raise OSError("Media changed during export")
            return size, digest

    def manifest(self, value: dict) -> None:
        payload = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        if len(payload) > MAX_MANIFEST:
            raise ValueError("Oversized playlist manifest")
        self.archive.writestr("manifest.json", payload)


@contextmanager
def writing(path: Path, worker: Worker, compression: int = ZIP_STORED) -> Iterator[Writer]:
    worker.check()
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, suffix=".part", delete_on_close=False) as stream:
        try:
            with ZipFile(stream, "w", compression) as archive:
                yield Writer(archive, path.resolve(), worker)
                _validate_index(archive, worker)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            worker.check()
            os.replace(stream.name, path)
        except sqlite3.Error as exc:
            raise ValueError("Could not create playlist database") from exc
